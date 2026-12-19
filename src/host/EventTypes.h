#pragma once
// AppKit NSEventType values; AppKit is resolved at runtime in the host.
enum {
    EventLeftMouseDown = 1, EventLeftMouseUp = 2, EventRightMouseDown = 3, EventRightMouseUp = 4,
    EventMouseMoved = 5, EventLeftMouseDragged = 6, EventRightMouseDragged = 7,
    EventKeyDown = 10, EventKeyUp = 11, EventFlagsChanged = 12, EventScrollWheel = 22,
    EventOtherMouseDown = 25, EventOtherMouseUp = 26, EventOtherMouseDragged = 27,
};
