#import <AppKit/AppKit.h>
#include <assert.h>
#include "../../src/unity/InputState.h"
#include "../../src/unity/KeyMap.h"
#include "../../src/host/Scroll.h"
#include "../../src/host/Capture.h"
#include "../../src/host/EventRouting.h"

// Fake host and backend boundaries; EventHandler.h is the production handler.
@interface BridgeHostEvent : NSObject
@property NSUInteger type, modifierFlags, phase, momentumPhase;
@property unsigned short keyCode;
@property BOOL isARepeat, hasPreciseScrollingDeltas;
@property NSInteger buttonNumber, clickCount;
@property double deltaX, deltaY, scrollingDeltaX, scrollingDeltaY;
@property CGPoint locationInWindow, mouseLocationOutsideOfEventStream, convertOffset;
@property CGRect bounds;
@property id window, contentView, firstResponder;
@end
@implementation BridgeHostEvent
- (CGPoint)convertPoint:(CGPoint)point fromView:(id)view {
    (void)view;
    return CGPointMake(point.x - self.convertOffset.x, point.y - self.convertOffset.y);
}
@end

static BOOL ready=YES, captured, forcedCapture, editing;
static bool discardFirstMotion;
static double ignoreMotionUntil, scrollRemainderX, scrollRemainderY;
static BOOL sawPreciseScroll, sawScroll;
static uintptr_t slide;
static uint8_t keys[14];
static MouseState mouseState;
static id gameWindow;
static unsigned keyboardWrites, mouseWrites, nativeDispatches;
static float deliveredScroll;
static int screenWidth(void) { return 800; }
static int screenHeight(void) { return 600; }
#define GameScreenWidth ((uintptr_t)screenWidth)
#define GameScreenHeight ((uintptr_t)screenHeight)
static void note(const char *s) { (void)s; }
static BOOL editingGameText(void) { return editing; }
static void setCapture(BOOL value) { captured=value; }
static void sendKeyboard(void) { keyboardWrites++; }
static void sendMouse(void) {
    mouseWrites++;
    deliveredScroll+=mouseState.sy;
    mouseState.dx=mouseState.dy=mouseState.sx=mouseState.sy=0;
}
static id nativeWheelEvent(BridgeHostEvent *event, id window, float x, float y) {
    if (!event.hasPreciseScrollingDeltas) return event;
    BridgeHostEvent *wheel=[BridgeHostEvent new];
    wheel.window=window; wheel.type=22;
    wheel.scrollingDeltaX=x/WheelUnitsPerStep;
    wheel.scrollingDeltaY=y/WheelUnitsPerStep;
    return wheel;
}
static void dispatchNativeWheelToWindow(id event, id window) {
    assert([event window]==window);
    assert(![event hasPreciseScrollingDeltas]);
    nativeDispatches++;
}
#include "../../src/unity/EventHandler.h"

int main(void) {
    @autoreleasepool {
        BridgeHostEvent *window=[BridgeHostEvent new], *view=[BridgeHostEvent new];
        view.bounds=CGRectMake(0,0,400,300);
        window.contentView=view;
        gameWindow=window;
        BridgeHostEvent *key=[BridgeHostEvent new];
        key.window=window; key.type=10; key.keyCode=13;
        ready=NO;
        assert(handleEvent(key)==key && keyboardWrites==0);
        ready=YES;
        assert(handleEvent(key)==nil && (keys[37/8]&(1u<<(37%8))));
        key.type=11;
        assert(handleEvent(key)==nil && keys[37/8]==0);
        key.type=10; handleEvent(key);
        editing=YES; captured=forcedCapture=YES; mouseState.buttons=1;
        assert(handleEvent(key)==key && keys[37/8]==0);
        assert(!captured && !forcedCapture && mouseState.buttons==0);
        for (NSUInteger type=10;type<=12;type++) {
            key.type=type;
            assert(handleEvent(key)==key && keys[37/8]==0);
        }
        key.type=10;
        editing=NO; handleEvent(key);
        assert(keys[37/8]&(1u<<(37%8)));
        window.firstResponder=[NSTextField new];
        assert(handleEvent(key)==key && keys[37/8]==0);
        window.firstResponder=nil; handleEvent(key);
        key.window=[BridgeHostEvent new];
        assert(handleEvent(key)==key && keys[37/8]==0);
        key.window=window; handleEvent(key);
        key.modifierFlags=1u<<20;
        assert(handleEvent(key)==key && keys[37/8]==0);
        key.keyCode=18;
        key.modifierFlags=(1u<<18)|(1u<<19);
        assert(handleEvent(key)==nil);
        key.modifierFlags=(1u<<18)|(1u<<20);
        assert(handleEvent(key)==key);
        key.modifierFlags=1u<<19; key.keyCode=46;
        assert(handleEvent(key)==nil && captured && forcedCapture);
        key.isARepeat=YES; handleEvent(key);
        assert(captured && forcedCapture);
        key.isARepeat=NO; key.modifierFlags=0; key.keyCode=53;
        handleEvent(key); assert(!captured && !forcedCapture);

        BridgeHostEvent *motion=[BridgeHostEvent new];
        motion.window=window; motion.type=5; motion.deltaX=20;
        captured=YES; discardFirstMotion=true;
        unsigned before=mouseWrites;
        assert(handleEvent(motion)==nil && mouseWrites==before);
        handleEvent(motion); assert(mouseWrites==before+1);
        releaseInput();

#if GameNativeMenuButtons
        BridgeHostEvent *button=[BridgeHostEvent new];
        button.window=window;
        before=mouseWrites;
        button.type=1;
        assert(handleEvent(button)==button);
        button.type=6;
        assert(handleEvent(button)==button);
        button.type=2;
        assert(handleEvent(button)==button && mouseWrites==before);
        captured=YES;
        button.type=1;
        assert(handleEvent(button)==nil && mouseState.buttons==1);
        button.type=2;
        assert(handleEvent(button)==nil && mouseState.buttons==0);
        captured=NO;
#endif

        BridgeHostEvent *scroll=[BridgeHostEvent new];
        scroll.window=window; scroll.type=22; scroll.hasPreciseScrollingDeltas=YES;
        before=mouseWrites;
        scroll.momentumPhase=1;
        scroll.scrollingDeltaY=64;
        scrollRemainderX=scrollRemainderY=10;
        assert(handleEvent(scroll)==nil && mouseWrites==before);
        assert(scrollRemainderX==0 && scrollRemainderY==0);
        scroll.momentumPhase=4;
        assert(handleEvent(scroll)==nil && mouseWrites==before);
        scroll.momentumPhase=8;
        assert(handleEvent(scroll)==nil && mouseWrites==before);
        scroll.momentumPhase=0; scroll.phase=8; scroll.scrollingDeltaY=7;
        assert(handleEvent(scroll)==nil && scrollRemainderY==0);
        scroll.phase=1; scroll.scrollingDeltaY=8;
        assert(handleEvent(scroll)==nil && mouseWrites==before);
        scroll.phase=2;
        assert(handleEvent(scroll)==nil && mouseWrites==before);
        assert(nativeDispatches==0 && deliveredScroll==0);
        dispatch_async(dispatch_get_main_queue(), ^{
            assert(mouseWrites==before+1 && deliveredScroll==120);
            assert(nativeDispatches==1);

            // Editing text must pass scroll, mouse clicks/motion and orphaned keyUp cleanly.
            unsigned mouseBefore=mouseWrites;
            float scrollBefore=deliveredScroll;
            unsigned dispatchesBefore=nativeDispatches;
            editing=YES; captured=forcedCapture=YES;
            mouseState.buttons=1; mouseState.clicks=1;
            scrollRemainderX=scrollRemainderY=6;
            scroll.phase=0; scroll.momentumPhase=1; scroll.scrollingDeltaY=32;
            assert(handleEvent(scroll)==scroll);
            assert(!captured && !forcedCapture && mouseState.buttons==0 && mouseState.clicks==0);
            assert(scrollRemainderX==0 && scrollRemainderY==0);
            assert(mouseWrites==mouseBefore+1);
            scroll.momentumPhase=0; scroll.scrollingDeltaY=8;
            assert(handleEvent(scroll)==scroll);
            scroll.hasPreciseScrollingDeltas=NO; scroll.scrollingDeltaY=2;
            assert(handleEvent(scroll)==scroll);
            assert(deliveredScroll==scrollBefore && nativeDispatches==dispatchesBefore);
            assert(mouseWrites==mouseBefore+1);

            BridgeHostEvent *drag=[BridgeHostEvent new];
            drag.window=window; drag.type=1;
            captured=YES;
            assert(handleEvent(drag)==drag && !captured && mouseWrites==mouseBefore+1);
            drag.type=5; drag.deltaX=12;
            assert(handleEvent(drag)==drag && mouseWrites==mouseBefore+1);
            drag.type=2;
            assert(handleEvent(drag)==drag && mouseWrites==mouseBefore+1);

            // Submitting or closing a text box on keyDown must not swallow its matching keyUp.
            unsigned kbBefore=keyboardWrites;
            key.modifierFlags=0; key.keyCode=13; key.type=10;
            assert(handleEvent(key)==key && keys[37/8]==0);
            editing=NO;
            key.isARepeat=YES;
            assert(handleEvent(key)==key && keys[37/8]==0 && keyboardWrites==kbBefore);
            key.isARepeat=NO;
            key.type=11;
            assert(handleEvent(key)==key && keys[37/8]==0 && keyboardWrites==kbBefore);
            // Releasing Command before releasing the modified key must also deliver keyUp.
            key.type=10; key.modifierFlags=1u<<20;
            assert(handleEvent(key)==key && keys[37/8]==0);
            key.type=11; key.modifierFlags=0;
            assert(handleEvent(key)==key && keys[37/8]==0 && keyboardWrites==kbBefore);
            // Normal gameplay resumes on the next keyDown.
            key.type=10;
            assert(handleEvent(key)==nil && (keys[37/8]&(1u<<(37%8))));
            key.type=11;
            assert(handleEvent(key)==nil && keys[37/8]==0);

            // Sub-view bounds origin and clickCount must be preserved across coordinate mapping and button transitions.
            view.bounds=CGRectMake(5,10,400,300);
            view.convertOffset=CGPointMake(10,20);
            BridgeHostEvent *move=[BridgeHostEvent new];
            move.window=window; move.type=5; move.locationInWindow=CGPointMake(215,180);
            assert(handleEvent(move)==move && mouseState.x==400 && mouseState.y==300);
            captured=YES;
            BridgeHostEvent *click=[BridgeHostEvent new];
            click.window=window; click.type=1; click.buttonNumber=0; click.clickCount=2;
            assert(handleEvent(click)==nil && mouseState.buttons==1 && mouseState.clicks==2);
            click.type=2; click.clickCount=1;
            assert(handleEvent(click)==nil && mouseState.buttons==0 && mouseState.clicks==0);
            captured=forcedCapture=NO;
            view.bounds=CGRectMake(0,0,400,300);
            view.convertOffset=CGPointZero;

            puts("Event handler checks passed");
            exit(0);
        });
    }
    dispatch_main();
}
