// Shared event handling; included after the host and backend callbacks.
#pragma once

// AppKit NSEventType values; AppKit is resolved at runtime in the host.
enum {
    EventLeftMouseDown = 1, EventLeftMouseUp = 2, EventRightMouseDown = 3, EventRightMouseUp = 4,
    EventMouseMoved = 5, EventLeftMouseDragged = 6, EventRightMouseDragged = 7,
    EventKeyDown = 10, EventKeyUp = 11, EventFlagsChanged = 12, EventScrollWheel = 22,
    EventOtherMouseDown = 25, EventOtherMouseUp = 26, EventOtherMouseDragged = 27,
};

static uint8_t nativeKeys[32];

static void setNativeKey(unsigned code, BOOL down) {
    if (code < sizeof(nativeKeys) * 8) setStateBit(nativeKeys, code, down);
}

static BOOL isNativeKey(unsigned code) {
    return code < sizeof(nativeKeys) * 8 && (nativeKeys[code / 8] & (1u << (code % 8))) != 0;
}

static void releaseInput(void) {
    BOOL hadKeys = NO;
    for (size_t i = 0; i < sizeof(keys); i++) {
        if (keys[i]) { hadKeys = YES; break; }
    }
    BOOL hadMouse = mouseState.buttons != 0 || mouseState.clicks != 0 ||
        mouseState.dx != 0 || mouseState.dy != 0 || mouseState.sx != 0 || mouseState.sy != 0;
    memset(keys, 0, sizeof(keys));
    mouseState.buttons = 0;
    mouseState.clicks = 0;
    mouseState.dx = mouseState.dy = mouseState.sx = mouseState.sy = 0;
    scrollRemainderX = scrollRemainderY = 0;
    if (hadKeys) sendKeyboard();
    if (hadMouse) sendMouse();
    forcedCapture = NO;
    setCapture(NO);
}

static id forwardNativeEvent(ZZZHostEvent *event, NSUInteger type) {
    releaseInput();
    if (type == EventKeyDown) setNativeKey(event.keyCode, YES);
    else if (type == EventKeyUp) setNativeKey(event.keyCode, NO);
    return event;
}

static void updateModifiers(NSUInteger flags) {
    const unsigned values[] = {51,52,55,56,53,54,57,58,72};
    const BOOL states[] = {(flags&2)!=0,(flags&4)!=0,(flags&1)!=0,(flags&0x2000)!=0,
        (flags&0x20)!=0,(flags&0x40)!=0,(flags&8)!=0,(flags&0x10)!=0,(flags&0x10000)!=0};
    for (unsigned i=0;i<sizeof(values)/sizeof(values[0]);i++) setStateBit(keys, values[i], states[i]);
}

static BOOL isButtonDown(NSUInteger type) {
    return type==EventLeftMouseDown || type==EventRightMouseDown || type==EventOtherMouseDown;
}

static id handleEvent(ZZZHostEvent *event) {
    if (!ready) return event;
    NSUInteger type=event.type, flags=event.modifierFlags;
    BOOL motion=type==EventMouseMoved || type==EventLeftMouseDragged ||
        type==EventRightMouseDragged || type==EventOtherMouseDragged;
    BOOL button=isButtonDown(type) || type==EventLeftMouseUp || type==EventRightMouseUp || type==EventOtherMouseUp;
    BOOL scroll=type==EventScrollWheel;
    id window=event.window;
    if (!window && (scroll || (captured && (motion || button)))) {
        id app=[(id)NSClassFromString(@"NSApplication") sharedApplication];
        if ([app isActive]) window=[app keyWindow];
    }
    if (!window) return event;
    if (!routeGameEvent(window,gameWindow) || editingGameText()) return forwardNativeEvent(event, type);
    if (scroll && event.hasPreciseScrollingDeltas && !sawPreciseScroll) {
        sawPreciseScroll=YES; note("Precise trackpad scroll event received");
    }
    if (scroll && event.momentumPhase!=0) {
        scrollRemainderX=scrollRemainderY=0;
        return nil;
    }
    id wheelEvent=nil;
    if (type==EventKeyDown || type==EventKeyUp || type==EventFlagsChanged) {
        unsigned code=event.keyCode, key=unityKey(code);
        // Keep macOS Command shortcuts available; clear held game keys first.
        if (flags & (1u<<20)) return forwardNativeEvent(event, type);
        // A held key belongs to its original native responder through repeats and keyUp.
        if (isNativeKey(code)) {
            if (type==EventKeyUp) { setNativeKey(code, NO); return event; }
            if (type==EventKeyDown && event.isARepeat) return event;
        }
        if (type==EventKeyDown) setNativeKey(code, NO);
        // Option+M toggles manual capture; Escape releases it.
        if (type==EventKeyDown && code==46 && (flags&(1u<<19))) {
            if (!event.isARepeat) { forcedCapture=!forcedCapture; setCapture(forcedCapture); }
            return nil;
        }
        if (type==EventKeyDown && code==53 && forcedCapture) { forcedCapture=NO; setCapture(NO); }
        updateModifiers(flags);
        if (type!=EventFlagsChanged && key) setStateBit(keys, key, type==EventKeyDown);
        sendKeyboard();
        return key ? nil : event;
    }
#if GameNativeMenuButtons
    // Let the native UI own the complete down/drag/up sequence in menus.
    if (!captured && (button || (motion && type!=EventMouseMoved))) return event;
#endif
    ZZZHostEvent *view=[window contentView];
    CGRect bounds=view.bounds;
    int width=((int (*)(void))(slide+GameScreenWidth))();
    int height=((int (*)(void))(slide+GameScreenHeight))();
    if (bounds.size.width<=0 || bounds.size.height<=0 || width<=0 || height<=0) return event;
    float scaleX=width/bounds.size.width, scaleY=height/bounds.size.height;
    // Precise gesture events can carry a stale location; use the actual window cursor.
    CGPoint point=scroll ? [window mouseLocationOutsideOfEventStream] : event.locationInWindow;
    if ([view respondsToSelector:@selector(convertPoint:fromView:)]) {
        point=[view convertPoint:point fromView:nil];
    }
    mouseState.x=captured ? width*.5f : (float)((point.x-bounds.origin.x)*scaleX);
    mouseState.y=captured ? height*.5f : (float)((point.y-bounds.origin.y)*scaleY);
    if (motion) {
        // Focus/cursor repositioning can be included in the first relative delta.
        if (captured && !captureMotionReady(&discardFirstMotion,
                NSProcessInfo.processInfo.systemUptime,ignoreMotionUntil)) return nil;
        mouseState.dx=(float)event.deltaX*scaleX;
        mouseState.dy=-(float)event.deltaY*scaleY;
    } else if (scroll) {
        BOOL precise=event.hasPreciseScrollingDeltas;
        if (precise && (event.phase & (1u | 16u))) {
            scrollRemainderX=scrollRemainderY=0;
        }
        mouseState.sx=unityScroll(&scrollRemainderX, event.scrollingDeltaX, precise);
        mouseState.sy=unityScroll(&scrollRemainderY, event.scrollingDeltaY, precise);
        if (precise && (event.phase & (8u | 16u))) {
            scrollRemainderX=scrollRemainderY=0;
        }
        if (mouseState.sx==0 && mouseState.sy==0) return nil;
        wheelEvent=nativeWheelEvent(event, window, mouseState.sx, mouseState.sy);
        if (precise && wheelEvent && ![wheelEvent hasPreciseScrollingDeltas]) {
            dispatch_async(dispatch_get_main_queue(), ^{
                id forwarded=handleEvent(wheelEvent);
                if (forwarded) dispatchNativeWheelToWindow(forwarded, window);
            });
            mouseState.sx=mouseState.sy=0;
            return nil;
        }
        if (!sawScroll) {
            sawScroll=YES; note("Nonzero local scroll event received");
        }
    } else {
        NSInteger buttonNumber=event.buttonNumber;
        if (buttonNumber>=0 && buttonNumber<5) {
            BOOL down=isButtonDown(type);
            mouseState.buttons=(uint16_t)((mouseState.buttons&~(1u<<buttonNumber)) | (down<<buttonNumber));
            if (down) {
                NSInteger clicks=[event respondsToSelector:@selector(clickCount)] ? [event clickCount] : 1;
                mouseState.clicks=(uint16_t)(clicks>0 ? (clicks>UINT16_MAX ? UINT16_MAX : clicks) : 1);
                static BOOL reportedCapturedButton;
                if (captured && !reportedCapturedButton) {
                    reportedCapturedButton=YES;
                    note("Captured mouse button forwarded to Unity");
                }
            } else {
                mouseState.clicks=0;
            }
        }
    }
    sendMouse();
    if (scroll) return wheelEvent;
    return captured ? nil : event;
}

