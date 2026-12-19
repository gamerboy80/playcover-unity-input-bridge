#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#include <mach-o/dyld.h>
#include <dlfcn.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "Scroll.h"
#include "InputState.h"
#include "NativeWheel.h"
#include "MousePresence.h"
#include "KeyMap.h"
#include "PointerLock.h"
#include "Profile.h"
#include "Host.h"
#include <UnityStartup.h>

static uintptr_t slide;
#if !GameLegacyBackend
static uintptr_t mouse, keyboard;
static size_t mouseStateBytes;
#endif
// The unity-input-system-v1 backend uses the 110-key, 14-byte Unity Key bitset.
static uint8_t keys[14];
static MouseState mouseState;
static NSTimer *timer;
static BOOL ready, forcedCapture;
static int lastLock = -1, lastVisible = -1;
static BOOL wasActive;
static double captureNotBefore;
static BOOL sawScroll, sawPreciseScroll;
static double scrollRemainderX, scrollRemainderY;
static CreateWheel createCGWheel;
static void (*setCGInteger)(void *, uint32_t, int64_t);
static CGPoint (*getCGLocation)(void *);
static void (*setCGLocation)(void *, CGPoint);
static BOOL sawNativeWheel;
static MousePresentCallback originalMousePresent;

static void bridgeInitializationFailed(const char *message) {
    note(message);
    [timer invalidate];
    startupFailed(@(message));
}

static bool bridgeMousePresent(void) {
    return ready || (originalMousePresent && originalMousePresent());
}

#if !GameLegacyBackend
#include "InputSystemStatics.h"
#endif

enum { BridgeCGWindowUnderPointer = 91, BridgeCGWindowUnderPointerTarget = 92 };

static id nativeWheelEvent(BridgeHostEvent *event, id window, float x, float y) {
    if (!event.hasPreciseScrollingDeltas) return bindNativeWheelToWindow(event, window);
    if (!createCGWheel || !setCGInteger || !getCGLocation || !setCGLocation || !event.CGEvent) return event;
    void *copy=createNativeWheel(createCGWheel, x, y);
    if (!copy) return event;
    setCGLocation(copy, getCGLocation(event.CGEvent));
    if (window) {
        setCGInteger(copy, BridgeCGWindowUnderPointer, [window windowNumber]);
        setCGInteger(copy, BridgeCGWindowUnderPointerTarget, [window windowNumber]);
    }
    id wheel=[(id)NSClassFromString(@"NSEvent") eventWithCGEvent:copy];
    CFRelease(copy);
    // CGEvent's window-under-pointer fields do not bind NSEvent.window.
    wheel=bindNativeWheelToWindow(wheel, window);
    if (wheel && !sawNativeWheel) { sawNativeWheel=YES; note("Trackpad threshold emitted a native wheel event"); }
    return wheel ?: event;
}

#if GameLegacyBackend || GameLegacySupplement
#include "LegacyBackend.h"
#endif
#if !GameLegacyBackend
static void queueState(uintptr_t device, uint32_t format, const void *state, size_t size) {
    if (!ready || !device) return;
    int deviceID = *(int *)(device + GameFieldDeviceID);
    if (deviceID <= 0 || deviceID > UINT16_MAX || size > MaxDeviceStateBytes) return;
    uint8_t bytes[sizeof(StateHeader) + MaxDeviceStateBytes] = {0};
    StateHeader header = { .type=0x53544154, .size=(uint16_t)(sizeof(StateHeader)+size),
        .device=(uint16_t)deviceID, .time=((double (*)(void))(slide+GameNativeTime))(), .format=format };
    memcpy(bytes, &header, sizeof(header));
    memcpy(bytes+sizeof(header), state, size);
    ((void (*)(void *))(slide+GameQueueInputEvent))(bytes);
}
#endif

static void sendKeyboard(void) {
#if !GameLegacyBackend
    queueState(keyboard, 0x4b455953, keys, sizeof(keys));
#endif
#if GameLegacyBackend || GameLegacySupplement
    legacySendKeyboard();
#endif
}

static void sendMouse(void) {
#if !GameLegacyBackend
    if (GameCameraInput!=0 && captured && (mouseState.dx!=0 || mouseState.dy!=0) &&
        ((int (*)(void))(slide+GameCursorLock))()==1) {
        uintptr_t camera=inputStatic(GameCameraManagerType,GameCameraStaticOffset);
        int width=((int (*)(void))(slide+GameScreenWidth))();
        int height=((int (*)(void))(slide+GameScreenHeight))();
        if (camera && width>0 && height>0) {
            ((void (*)(uintptr_t,float,float,void *))(slide+GameCameraInput))(
                camera,mouseState.dx/width,mouseState.dy/height,NULL);
            static BOOL reported;
            if (!reported) { reported=YES; note("Captured motion delivered to the active camera input method"); }
        }
    }
    static BOOL sawMotion;
    if (!sawMotion && (mouseState.dx!=0 || mouseState.dy!=0)) {
        sawMotion=YES; note("Native mouse motion forwarded to Unity");
    }
#endif
#if GameLegacyBackend || GameLegacySupplement
    legacySendMouse();
#endif
#if !GameLegacyBackend
    // FastMouse appends pressure/radius controls beyond the standard 30-byte state.
    uint8_t state[MaxDeviceStateBytes];
    size_t size=packMouseState(state, &mouseState, mouseStateBytes);
    if (size) {
        ((void (*)(uintptr_t))(slide+GameMouseMakeCurrent))(mouse);
        queueState(mouse, 0x4d4f5553, state, size);
    }
#endif
    mouseState.dx = mouseState.dy = mouseState.sx = mouseState.sy = 0;
}

static void releaseButtons(void) {
    if (mouseState.buttons) {
        mouseState.buttons=0;
        mouseState.clicks=0;
        sendMouse();
    }
}

#include "EventHandler.h"

static void initializeDevices(void) {
    if (!unityImageReady(&slide)) return;
    static BOOL pointerLockChecked;
    static Class appClass;
    if (!pointerLockChecked) {
        Class controller=NSClassFromString(@"IOSViewController");
        if (controller) {
            pointerLockChecked=YES;
            if (restoreNativePointerLock(controller)) note("Restored native pointer lock around the PlayTools override");
            else note("Native pointer lock: no recognized PlayTools override to restore");
        }
    }
    if (!appClass) appClass=NSClassFromString(@"NSApplication");
    id hostApp=[appClass sharedApplication];
    if (!gameWindow) gameWindow=findGameWindow(hostApp);
    if (!ready) {
#if !GameLegacyBackend
        if (!inputStatic(GameInputSystemType,GameFieldStaticInputManager) ||
            !inputStatic(GameKeyboardType,GameFieldStaticKeyboard)) return;
#endif
        Class eventClass=NSClassFromString(@"NSEvent");
        if (!eventClass) { bridgeInitializationFailed("AppKit event class unavailable"); return; }
#if GameLegacyBackend || GameLegacySupplement
        static BOOL legacyReady;
        if (!legacyReady) legacyReady=initializeLegacy();
        if (!legacyReady) return;
#endif
#if !GameLegacyBackend
        void *(*newString)(const char *,int)=(void *)(slide+GameNewString);
        uintptr_t (*addDevice)(void *,void *,void *)=(void *)(slide+GameAddDevice);
        mouse=addDevice(newString("Mouse",5),newString("Desktop Mouse",13),NULL);
        keyboard=addDevice(newString("Keyboard",8),newString("Desktop Keyboard",16),NULL);
        if (!mouse || !keyboard || !*(uintptr_t *)(mouse+GameFieldMousePosition) || !*(uintptr_t *)(mouse+GameFieldMouseDelta)) {
            bridgeInitializationFailed("Device creation failed validation; bridge disabled"); return;
        }
        uint32_t *mouseBlock=(uint32_t *)(mouse+GameFieldStateBlock);
        mouseStateBytes=(mouseBlock[3]+7u)/8u;
        if (mouseBlock[0]!=0x4d4f5553 || mouseStateBytes!=GameMouseStateBytes) {
            if (output) { fprintf(output,"Mouse layout: format=%08x bytes=%zu expected=%u\n",mouseBlock[0],mouseStateBytes,GameMouseStateBytes); fflush(output); }
            bridgeInitializationFailed("Unexpected Mouse state layout; bridge disabled"); return;
        }
#endif
        ready=YES;
        if (GameLegacyMousePresentSlot!=0) {
            MousePresentCallback *slot=(void *)(slide+GameLegacyMousePresentSlot);
            if (installMousePresence(slot, bridgeMousePresent, &originalMousePresent)) {
                note("Legacy mouse presence bridged to the validated Unity Mouse");
            }
        }
        monitor=monitorInput(eventClass, ^id(id e) { return handleEvent(e); }, ^{
            memset(nativeKeys, 0, sizeof(nativeKeys));
            releaseInput();
        });
        if (!monitor) { ready=NO; bridgeInitializationFailed("Event monitor unavailable"); return; }
#if !GameLegacyBackend
        ((void (*)(uintptr_t))(slide+GameMouseMakeCurrent))(mouse);
        if (GameEnableMouseProcessing) {
            ((void (*)(BOOL))(slide+GameEnableMouseProcessing))(YES);
            note("Game mouse processing initialized before login");
        }
#endif
        note("Native devices initialized; local keyboard/mouse events enabled. Option+M toggles capture; Escape releases manual capture.");
#if !GameLegacyBackend
        if (output) { fprintf(output,"mouseID=%d keyboardID=%d position=%p delta=%p\n",*(int *)(mouse+GameFieldDeviceID),*(int *)(keyboard+GameFieldDeviceID),(void *)*(uintptr_t *)(mouse+GameFieldMousePosition),(void *)*(uintptr_t *)(mouse+GameFieldMouseDelta)); fflush(output); }
#endif
    }
#if !GameLegacyBackend
    uintptr_t currentMouse=inputStatic(GameMouseType,GameFieldStaticMouse);
    if (!currentMouse || !*(uintptr_t *)(currentMouse+GameFieldMousePosition) || !*(uintptr_t *)(currentMouse+GameFieldMouseDelta)) {
        ((void (*)(uintptr_t))(slide+GameMouseMakeCurrent))(mouse);
    }
#endif
    BOOL active=[hostApp isActive] && [hostApp keyWindow]==gameWindow &&
        routeGameEvent(gameWindow,gameWindow) && !editingGameText();
    if (!active && (wasActive || captured || forcedCapture)) releaseInput();
    double now=NSProcessInfo.processInfo.systemUptime;
    if (active && !wasActive) {
        captureNotBefore=now+.15;
        setCapture(NO);
    }
    wasActive=active;
    if (active && now<captureNotBefore) {
        // Let Dock activation and the game's native focus handler finish first.
        if (associateCursor) associateCursor(1);
        return;
    }
    int lock=((int (*)(void))(slide+GameCursorLock))();
    int visible=((BOOL (*)(void))(slide+GameCursorVisible))();
    if (lock!=lastLock || visible!=lastVisible) {
        if (output) { fprintf(output,"Unity cursor lock=%d visible=%d\n",lock,visible); fflush(output); }
        lastLock=lock; lastVisible=visible;
    }
    setCapture(active && (forcedCapture || lock==1));
}

__attribute__((constructor)) static void start(void) {
    @autoreleasepool {
        if (!prepareBridge()) return;
    }
    dispatch_async(dispatch_get_main_queue(), ^{
        initializeHost(BridgeName);
        createCGWheel=(CreateWheel)dlsym(RTLD_DEFAULT,"CGEventCreateScrollWheelEvent");
        setCGInteger=(void (*)(void *,uint32_t,int64_t))dlsym(RTLD_DEFAULT,"CGEventSetIntegerValueField");
        getCGLocation=(CGPoint (*)(void *))dlsym(RTLD_DEFAULT,"CGEventGetLocation");
        setCGLocation=(void (*)(void *,CGPoint))dlsym(RTLD_DEFAULT,"CGEventSetLocation");
        timer=[NSTimer scheduledTimerWithTimeInterval:1.0/60.0 repeats:YES block:^(NSTimer *t) { (void)t; initializeDevices(); }];
    });
}
