#pragma once
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include "Capture.h"
#include "EventRouting.h"
#include "EventTypes.h"
#include "TextInput.h"

// Catalyst hosts AppKit. Resolve its classes at runtime, as PlayCover's plugin does.
@interface BridgeHostEvent : NSObject
+ (id)addLocalMonitorForEventsMatchingMask:(NSUInteger)mask handler:(id (^)(id))handler;
@property(readonly) NSUInteger type;
@property(readonly) unsigned short keyCode;
@property(readonly) NSUInteger modifierFlags;
@property(readonly) BOOL isARepeat;
@property(readonly) NSInteger buttonNumber;
@property(readonly) NSInteger clickCount;
@property(readonly) double deltaX;
@property(readonly) double deltaY;
@property(readonly) double scrollingDeltaX;
@property(readonly) double scrollingDeltaY;
@property(readonly) BOOL hasPreciseScrollingDeltas;
@property(readonly) NSUInteger phase;
@property(readonly) NSUInteger momentumPhase;
@property(readonly) void *CGEvent;
+ (id)eventWithCGEvent:(void *)event;
@property(readonly) CGPoint locationInWindow;
@property(readonly) CGPoint mouseLocationOutsideOfEventStream;
@property(readonly) NSInteger windowNumber;
@property BOOL acceptsMouseMovedEvents;
@property(readonly) id window;
@property(readonly) id contentView;
@property(readonly) CGRect bounds;
@property(readonly) CGRect frame;
+ (NSArray *)screens;
- (CGPoint)convertPoint:(CGPoint)point fromView:(id)view;
- (CGPoint)convertPoint:(CGPoint)point toView:(id)view;
- (CGPoint)convertPointToScreen:(CGPoint)point;
@property(readonly) id keyWindow;
@property(readonly) id mainWindow;
@property(readonly, copy) NSArray *windows;
@property(readonly) BOOL isActive;
+ (id)sharedApplication;
+ (void)hide;
+ (void)unhide;
@end

static BOOL captured;
static double ignoreMotionUntil;
static void releaseButtons(void);
static id monitor;
static __weak id gameWindow;
static unsigned cursorHideClaims;
static int (*associateCursor)(int);
static int (*warpCursor)(CGPoint);
static unsigned int (*cursorVisible)(void);
static bool discardFirstMotion;
static FILE *output;

static void note(const char *message) {
    if (output) { fprintf(output, "%s\n", message); fflush(output); }
}

static void hideHostCursor(void) { [(id)NSClassFromString(@"NSCursor") hide]; }
static void unhideHostCursor(void) { [(id)NSClassFromString(@"NSCursor") unhide]; }

static void setCapture(BOOL value) {
    if (captured == value) {
        // AppKit can restore visibility after Dock activation finishes.
        if (captured && cursorVisible && cursorVisible())
            balanceCursorHide(&cursorHideClaims,true,true,hideHostCursor,unhideHostCursor);
        return;
    }
    if (value) {
        id app=[(id)NSClassFromString(@"NSApplication") sharedApplication];
        BridgeHostEvent *window=gameWindow;
        if ([app keyWindow]!=window) return;
        BridgeHostEvent *view=window.contentView;
        CGRect bounds=view.bounds;
        CGPoint cursor=[view convertPoint:window.mouseLocationOutsideOfEventStream fromView:nil];
        if (!window || !view || bounds.size.width<=0 || bounds.size.height<=0) return;
        window.acceptsMouseMovedEvents=YES;
        if (!cursorInsideContent(cursor,bounds)) {
            NSArray *screens=[(id)NSClassFromString(@"NSScreen") screens];
            BridgeHostEvent *primary=(id)screens.firstObject;
            CGPoint center=CGPointMake(CGRectGetMidX(bounds),CGRectGetMidY(bounds));
            CGPoint screen=[window convertPointToScreen:[view convertPoint:center toView:nil]];
            if (!primary || !warpCursor || warpCursor(captureScreenPoint(screen,CGRectGetMaxY(primary.frame)))!=0) {
                if (associateCursor) associateCursor(1);
                return;
            }
            note("Moved outside pointer into the game before capture");
        }
    }
    if (value && (!associateCursor || associateCursor(0) != 0)) {
        note("Pointer capture unavailable");
        return;
    }
    if (!value && associateCursor) associateCursor(1);
    captured = value;
    if (!captured) releaseButtons();
    if (value) {
        ignoreMotionUntil=NSProcessInfo.processInfo.systemUptime+.1;
        discardFirstMotion=YES;
    }
    balanceCursorHide(&cursorHideClaims,value,cursorVisible && cursorVisible(),hideHostCursor,unhideHostCursor);
    note(value ? "Pointer captured" : "Pointer released");
}

static BOOL editingGameText(void) {
    return editingUIKitScenes(UIApplication.sharedApplication.connectedScenes, gameWindow);
}

static id findGameWindow(id hostApp) {
    Class uinsWindow = NSClassFromString(@"UINSWindow");
    id candidate = [hostApp mainWindow] ?: [hostApp keyWindow];
    if (uinsWindow && candidate && [candidate isKindOfClass:uinsWindow]) return candidate;
    if (uinsWindow) {
        for (id window in [hostApp windows]) {
            if ([window isKindOfClass:uinsWindow]) return window;
        }
    }
    return candidate;
}

static void initializeHost(const char *name) {
    NSString *path=[NSHomeDirectory() stringByAppendingPathComponent:@"Documents/LogDir/NativeInputBridge.log"];
    [[NSFileManager defaultManager] createDirectoryAtPath:path.stringByDeletingLastPathComponent
        withIntermediateDirectories:YES attributes:nil error:nil];
    output=fopen(path.fileSystemRepresentation,"w");
    note(name);
    associateCursor=(int (*)(int))dlsym(RTLD_DEFAULT,"CGAssociateMouseAndMouseCursorPosition");
    warpCursor=(int (*)(CGPoint))dlsym(RTLD_DEFAULT,"CGWarpMouseCursorPosition");
    cursorVisible=(unsigned int (*)(void))dlsym(RTLD_DEFAULT,"CGCursorIsVisible");
}

static id monitorInput(Class eventClass, id (^handler)(id), void (^release)(void)) {
    NSUInteger mask=0;
    const unsigned types[]={EventLeftMouseDown,EventLeftMouseUp,EventRightMouseDown,EventRightMouseUp,
        EventMouseMoved,EventLeftMouseDragged,EventRightMouseDragged,EventKeyDown,EventKeyUp,
        EventFlagsChanged,EventScrollWheel,EventOtherMouseDown,EventOtherMouseUp,EventOtherMouseDragged};
    for (unsigned i=0;i<sizeof(types)/sizeof(types[0]);i++) mask|=(NSUInteger)1<<types[i];
    id token=[(id)eventClass addLocalMonitorForEventsMatchingMask:mask handler:handler];
    if (!token) return nil;
    for (NSString *name in @[@"NSApplicationDidResignActiveNotification", @"NSApplicationWillTerminateNotification"]) {
        [[NSNotificationCenter defaultCenter] addObserverForName:name object:nil queue:nil usingBlock:^(NSNotification *n) {
            (void)n; release();
        }];
    }
    return token;
}
