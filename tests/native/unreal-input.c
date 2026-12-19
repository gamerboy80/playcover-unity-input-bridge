#include "../../src/unreal/Input.h"
#include <assert.h>

int main(void) {
    assert(!wantsCapture(false,false,2)); // startup
    assert(wantsCapture(true,false,1));
    assert(wantsCapture(true,false,2));
    assert(!wantsCapture(true,true,2)); // menu with a possessed pawn
    assert(!wantsCapture(true,false,0));
    assert(!wantsCapture(true,false,3));
    assert(!wantsCapture(true,false,4));
    assert(unrealKey(13)=='W' && unrealKey(0)=='A' && unrealKey(1)=='S' && unrealKey(2)=='D');
    assert(unrealKey(49)==' ' && unrealKey(53)==1002 && unrealKey(56)==SpecialBase+56);
    assert(!unrealKey(128));
    transition(13,true);
    transition(13,true);
    transition(13,false);
    accumulate(2,4,0);
    accumulate(-1,-5,2);
    InputFrame f=takeInput();
    assert(f.count==2 && f.events[0].type==10 && f.events[1].type==11);
    assert(f.events[0].key=='W' && f.events[1].key=='W');
    assert(f.x==1 && f.y==-1 && f.wheel==2);
    assert(!takeInput().count);

    const unsigned types[]={1,3,25,50,51,2,4,26,70,71};
    for (unsigned i=0;i<ButtonCount;i++) transition(KeyCount+i,true);
    accumulate(3,5,-1);
    releaseButtons();
    f=takeInput();
    assert(f.count==10 && !f.x && !f.y && !f.wheel);
    for (unsigned i=0;i<f.count;i++) assert(f.events[i].type==types[i]);

    // A delayed game thread must still receive the final key up.
    transition(56,true);
    for (int i=0;i<500;i++) {
        transition(13,true);
        transition(13,false);
    }
    transition(56,false);
    f=takeInput();
    assert(f.count<=sizeof(f.events)/sizeof(*f.events));
    assert(f.events[f.count-1].type==11 && f.events[f.count-1].key==SpecialBase+56);
    assert(!held[13] && !held[56]);
}
