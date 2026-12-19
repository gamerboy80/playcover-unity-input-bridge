#import "Host.h"
#include "ImageUUID.h"
#include "Scroll.h"
#include "Profile.h"
#include "Input.h"
#include <mach-o/dyld.h>
#include <mach/mach.h>
#include <stdatomic.h>

static uintptr_t slide;
static atomic_bool polling, gameCapture;
static bool lastRequest, desiredCapture;
static double remainderY;

// Read Unreal objects only on the polling thread. Never retain them across frames.
static bool viewportCapture(void) {
    uintptr_t engine=*(uintptr_t *)(slide+GameEngineSlot);
    if (!engine) return false;
    uintptr_t view=*(uintptr_t *)(engine+GameFieldGameViewport);
    if (!view) return false;
    uintptr_t world=*(uintptr_t *)(view+GameFieldWorld);
    if (!world) return false;
    uintptr_t controller=((uintptr_t (*)(uintptr_t))(slide+GameFirstPlayerController))(world);
    if (!controller) return false;
    return wantsCapture(*(uintptr_t *)(controller+GameFieldPawn)!=0,
                        *(uint8_t *)(controller+GameFieldCursorFlags)&1,
                        *(uint8_t *)(view+GameFieldMouseCaptureMode));
}

static unsigned registerKeys(void) {
    typedef struct { uint64_t name; void *details, *owner; } Key;
    typedef struct { unsigned *code; Key *key; } Pair;
    // Keep resolved FKey shared references alive for the lifetime of the game.
    static Key keys[KeyCount];
    void *manager=((void *(*)(void))(slide+GameGetKeyManager))();
    if (!manager) return 0;
    unsigned registered=0;
    for (unsigned i=0;i<KeyCount;i++) {
        if (!specialKeys[i]) continue;
        Key *key=&keys[i];
        ((void (*)(uint64_t *,const uint16_t *,int))(slide+GameMakeName))(&key->name,specialKeys[i],1);
        ((void (*)(Key *))(slide+GameResolveKey))(key);
        if (!key->details) continue;
        unsigned code=SpecialBase+i;
        Pair pair={&code,key};
        ((int (*)(void *,Pair *,void *))(slide+GameInsertKey))(manager,&pair,NULL);
        registered++;
    }
    return registered;
}

static void pollDevices(uintptr_t app,float delta) {
    uintptr_t input=*(uintptr_t *)(app+GameFieldInputInterface);
    bool ready=input && *(uintptr_t *)input==slide+GameInputVTable &&
               *(uintptr_t *)(input+GameFieldMessageHandler);
    atomic_store(&gameCapture,ready && viewportCapture());
    if (ready) {
        if (!atomic_load(&polling)) {
            unsigned count=registerKeys();
            atomic_store(&polling,true);
            dispatch_async(dispatch_get_main_queue(), ^{
                NSString *message=[NSString stringWithFormat:@"Unreal device poll active, %u additional keys registered",count];
                note(message.UTF8String);
                NSLog(@"NativeInputBridge: %@",message);
            });
        }
        InputFrame frame=takeInput();
        for (unsigned i=0;i<frame.count;i++)
            ((void (*)(uintptr_t,InputEvent *))(slide+GameDispatchEvent))(input,&frame.events[i]);
        // The original poll consumes and clears the accumulators on this thread.
        *(uint8_t *)(input+GameFieldMouseConnected)=1;
        *(float *)(input+GameFieldMouseX)=frame.x;
        *(float *)(input+GameFieldMouseY)=frame.y;
        *(float *)(input+GameFieldWheel)=frame.wheel;
    }
    ((void (*)(uintptr_t,float))(slide+GamePollGameDeviceState))(app,delta);
}

static BOOL installPoll(void) {
    slide=_dyld_get_image_vmaddr_slide(0);
    uintptr_t *slot=(uintptr_t *)(slide+GamePollSlot);
    if (*slot!=slide+GamePollGameDeviceState) return NO;
    vm_address_t page=trunc_page((vm_address_t)slot);
    if (vm_protect(mach_task_self(),page,vm_page_size,FALSE,
                   VM_PROT_READ|VM_PROT_WRITE|VM_PROT_COPY)!=KERN_SUCCESS) return NO;
    *slot=(uintptr_t)pollDevices;
    if (vm_protect(mach_task_self(),page,vm_page_size,FALSE,VM_PROT_READ)!=KERN_SUCCESS)
        NSLog(@"NativeInputBridge: unable to restore read-only input table");
    return YES;
}

static void releaseInput(void) {
    for (unsigned i=0;i<KeyCount;i++) transition(i,false);
    releaseButtons();
    remainderY=0;
    lastRequest=desiredCapture=false;
    setCapture(NO);
}

// Manual overrides expire at the next game transition or focus loss.
static void syncCapture(void) {
    bool request=atomic_load(&gameCapture);
    if (request!=lastRequest) lastRequest=desiredCapture=request;
    setCapture(desiredCapture);
}

static BOOL activeWindow(void) {
    id app=[(id)NSClassFromString(@"NSApplication") sharedApplication];
    if (!gameWindow) gameWindow=findGameWindow(app);
    return [app isActive] && routeGameEvent([app keyWindow],gameWindow) && !editingGameText();
}

static id handleEvent(BridgeHostEvent *event) {
    if (!atomic_load(&polling)) return event;
    if (!activeWindow() || (event.window && event.window!=gameWindow) || (event.modifierFlags&(1u<<20))) {
        releaseInput();
        return event;
    }
    syncCapture();
    NSUInteger type=event.type;
    if (type==EventFlagsChanged) {
        const unsigned codes[]={56,60,58,61,59,62,57};
        const unsigned masks[]={2,4,0x20,0x40,1,0x2000,0x10000};
        for (unsigned i=0;i<sizeof(codes)/sizeof(*codes);i++)
            transition(codes[i],(event.modifierFlags&masks[i])!=0);
        return event;
    }
    if (type==EventKeyDown || type==EventKeyUp) {
        unsigned code=event.keyCode;
        BOOL down=type==EventKeyDown;
        if (down && code==46 && (event.modifierFlags&(1u<<19))) {
            if (!event.isARepeat) {
                desiredCapture=!captured;
                setCapture(desiredCapture);
            }
            return nil;
        }
        if (!unrealKey(code)) return event;
        if (down && code==53) {
            desiredCapture=false;
            setCapture(NO);
        }
        if (!down || !event.isARepeat) transition(code,down);
        return nil;
    }
    if (!captured) return event;
    if (type==EventScrollWheel) {
        if (event.momentumPhase || (event.phase & (1u|16u))) remainderY=0;
        if (!event.momentumPhase)
            accumulate(0,0,wheelUnits(&remainderY,event.scrollingDeltaY,event.hasPreciseScrollingDeltas)/WheelUnitsPerStep);
        if (event.phase & (8u|16u)) remainderY=0;
    } else if (type==EventMouseMoved || type==EventLeftMouseDragged ||
               type==EventRightMouseDragged || type==EventOtherMouseDragged) {
        if (captureMotionReady(&discardFirstMotion,NSProcessInfo.processInfo.systemUptime,ignoreMotionUntil))
            accumulate(event.deltaX,event.deltaY,0);
    } else if (event.buttonNumber>=0 && event.buttonNumber<ButtonCount) {
        transition(KeyCount+event.buttonNumber,type==EventLeftMouseDown || type==EventRightMouseDown ||
                   type==EventOtherMouseDown);
    }
    return nil;
}

__attribute__((constructor)) static void start(void) {
    @autoreleasepool {
        NSBundle *bundle=NSBundle.mainBundle;
        if (![bundle.bundleIdentifier isEqualToString:@GameBundleID] ||
            ![[bundle objectForInfoDictionaryKey:@"CFBundleShortVersionString"] isEqualToString:@GameVersion] ||
            ![bundle.executableURL.lastPathComponent isEqualToString:@GameExecutable] ||
            ![imageUUID(_dyld_get_image_header(0)).UUIDString isEqualToString:@GameUUID]) return;
        if (!installPoll()) {
            NSLog(@"NativeInputBridge: Unreal input poll unavailable");
            return;
        }
    }
    dispatch_async(dispatch_get_main_queue(), ^{
        initializeHost(GameProfileID " Unreal input bridge");
        monitor=monitorInput(NSClassFromString(@"NSEvent"),^id(id e){ return handleEvent(e); },^{ releaseInput(); });
        if (!monitor) { note("Event monitor unavailable"); return; }
        [NSTimer scheduledTimerWithTimeInterval:1.0/30 repeats:YES block:^(NSTimer *t){
            (void)t;
            if (!activeWindow()) releaseInput();
            else syncCapture();
        }];
    });
}
