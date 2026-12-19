#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <os/lock.h>

// The launch viewport can request permanent capture before a pawn exists.
static bool wantsCapture(bool hasPawn, bool showCursor, uint8_t mode) {
    return hasPawn && !showCursor && (mode==1 || mode==2);
}

// FIOSInputInterface dispatches pairs of 32-bit event type and key code.
typedef struct { uint32_t type, key; } InputEvent;
enum { KeyCount=128, ButtonCount=5, SpecialBase=0x1000 };
static const uint16_t *const specialKeys[KeyCount]={
    [48]=u"Tab", [56]=u"LeftShift", [60]=u"RightShift", [57]=u"CapsLock",
    [58]=u"LeftAlt", [61]=u"RightAlt", [59]=u"LeftControl", [62]=u"RightControl",
    [122]=u"F1", [120]=u"F2", [99]=u"F3", [118]=u"F4", [96]=u"F5", [97]=u"F6",
    [98]=u"F7", [100]=u"F8", [101]=u"F9", [109]=u"F10", [103]=u"F11", [111]=u"F12",
    [114]=u"Insert", [115]=u"Home", [116]=u"PageUp", [117]=u"Delete",
    [119]=u"End", [121]=u"PageDown", [123]=u"Left", [124]=u"Right", [125]=u"Down", [126]=u"Up"
};

static unsigned unrealKey(unsigned code) {
    static const uint16_t keys[KeyCount]={
        'A','S','D','F','H','G','Z','X','C','V',0,'B','Q','W','E','R',
        'Y','T','1','2','3','4','6','5','=','9','7','-','8','0',']','O',
        'U','[','I','P',1000,'L','J','\'','K',';','\\',',','/','N','M','.',
        [49]=' ',[50]='`',[51]=1001,[53]=1002
    };
    if (code>=KeyCount) return 0;
    return specialKeys[code] ? SpecialBase+code : keys[code];
}

typedef struct {
    InputEvent events[2*(KeyCount+ButtonCount)];
    unsigned count;
    float x, y, wheel;
} InputFrame;

static os_unfair_lock inputLock=OS_UNFAIR_LOCK_INIT;
static InputFrame pending;
static bool held[KeyCount+ButtonCount]; // AppKit thread only

static void transition(unsigned index, bool down) {
    static const unsigned buttons[ButtonCount]={1,3,25,50,51};
    static const unsigned releases[ButtonCount]={2,4,26,70,71};
    if (index>=sizeof(held)/sizeof(*held) || down==held[index]) return;
    InputEvent event;
    if (index<KeyCount) {
        unsigned key=unrealKey(index);
        if (!key) return;
        event=(InputEvent){down ? 10 : 11,key};
    } else {
        event=(InputEvent){(down ? buttons : releases)[index-KeyCount],0};
    }
    os_unfair_lock_lock(&inputLock);
    // Reserve one release per possible held control even if polling stalls.
    if (!down || pending.count<KeyCount+ButtonCount) {
        pending.events[pending.count++]=event;
        held[index]=down;
    }
    os_unfair_lock_unlock(&inputLock);
}

static void accumulate(float x,float y,float wheel) {
    os_unfair_lock_lock(&inputLock);
    pending.x+=x;
    pending.y+=y;
    pending.wheel+=wheel;
    os_unfair_lock_unlock(&inputLock);
}

static void releaseButtons(void) {
    for (unsigned i=0;i<ButtonCount;i++) transition(KeyCount+i,false);
    os_unfair_lock_lock(&inputLock);
    pending.x=pending.y=pending.wheel=0;
    os_unfair_lock_unlock(&inputLock);
}

static InputFrame takeInput(void) {
    os_unfair_lock_lock(&inputLock);
    InputFrame result=pending;
    pending.count=0;
    pending.x=pending.y=pending.wheel=0;
    os_unfair_lock_unlock(&inputLock);
    return result;
}
