# Zenless Zone Zero

## ZZZ 3.4.0

Both profiles target bundle version 3.4.0 (build 6) with original framework
SHA-256 `94d129d49660082439700af75325ec325074bafb90b945afb5b640e327fe36c2`.

| Function | Preferred VM address | Patch file offset | Behavior |
| --- | --- | --- | --- |
| Input selector | `0x10f7dcd0` | `0x10f7dcd0` | Return PC input-layout enum 2. |
| Settings category filter | `0x1089cdec` | `0x1089ce6c` | Retain keyboard binding category 8 on mobile settings paths. |

The input selector's helpers at `0x10f7dbc8` and `0x10f7dac0` both reference
the static pointer slot at `0x1cd505f8`, which also matches the device getters.

### PC graphics menu

`UIGeneralSettingsWidgetController.IFPPOFBCCHB` calls the settings lookup at
`0x1089ba14`, whose platform-specific row lookup uses
`FNHGJGNGLIG.PGGFEHFLHHF` at `0x1089af88`. The registry initializer at
`0x1089ac2c` maps WindowsPlayer (2) and WindowsEditor (7) to settings group
1, and iPhonePlayer (8) to group 2. `AppUtils.ResetUnityPlatformValues`
independently uses values 2 and 7 for its PC predicate.

The game hides a setting category when the row lookup returns null or an
empty list (`0x1089b574`–`0x1089b584`). Forcing WindowsPlayer at
`0x1089b080` hid the Graphics tab on PlayCover. The iOS build needs a usable
Windows row list before that route can expose a PC menu. Both current profiles
use the original platform lookup to keep the native Graphics tab available.

| Field | 3.4.0 offset |
| --- | --- |
| StaticInputManager | `0x2c250` |
| StaticKeyboard | `0x2c6a0` |
| StaticMouse | `0x2c8a8` |
| DeviceID | `0x148` |
| StateBlock | `0x78` |
| MousePosition | `0x170` |
| MouseDelta | `0x158` |
| MouseScroll | `0x188` |

The field offsets come from verified native getters. The FastMouse setup
uses a 49-byte mouse state, matching `mouse_state_bytes` in both profiles.
`Mouse.get_current`, `Keyboard.get_current` and `InputSystem.AddDevice`
each contain one ADRP/ADD/LDR/ADD/LDR chain for the device statics in
3.3.1 and 3.4.0. The first load reads the shared pointer slot and the
second reads the member. The two getters return that member in x0.
In 3.3.0, the selector helpers and `AddDevice` build the byte index with
MOVZ/MOVK and use an unscaled register-offset LDR. Both forms lead to the
reviewed static pointer and manager field in their respective binaries.
`NativeInputSystem.IOCTL` at `0x13e25058` in 3.4.0 loads its callback into
x4 and tail-calls it with x0–x3 intact. Its independently resolved metadata
token distinguishes the module's registration table from shifted tables
that also appear to contain valid zero- and one-argument callbacks.
`NewString` at `0x13fd577c` receives a UTF-8 pointer and byte length.
The bridge enables the game's mouse processor through the boolean setter at
`0xb2ded88` after creating the Mouse. See the profiles for the full address
map and the [porting guide](../porting.md#shared-backend-contract) for the
bridge calling conventions.

The original hash, all patch bytes and both bridge layouts have been checked.
The regular profile launched and initialized the bridge devices. Gameplay input
and in-game keybindings still require validation.

## ZZZ 3.3.1

The regular and experimental PC/settings profiles target bundle version 3.3.1
(build 4), with original framework SHA-256
`657b2def5d3f7f687965bcc2764252ee579dc2701cf0a999ebea7da824c24d94`.
Historical 3.3.0 profiles remain available for restoration.

The input selector moved to `0xbcc4f78`. Managed metadata identities, native
method registration and masked instruction checks establish the new addresses;
field offsets are extracted from verified getters. See the profiles for the
complete address tables and [automatic detection](../signatures.md) for the
resolver contract. Mouse state remains 49 bytes and keyboard state 14 bytes.

| Field | 3.3.1 offset |
| --- | --- |
| StaticInputManager | `0x2aea8` |
| StaticKeyboard | `0x2b2f0` |
| StaticMouse | `0x2b4f0` |
| DeviceID | `0x154` |
| StateBlock | `0x90` |
| MousePosition | `0x178` |
| MouseDelta | `0x168` |
| MouseScroll | `0x1b0` |

Both variants use native menu buttons. Uncaptured menu down/drag/up events have
one native route; captured gameplay buttons still use the bridge. This resolved
the reported purchase quantity slider snapping back. Live launch, world entry and Mouse/Keyboard creation were checked before the
PC graphics menu change. The PC menu, physical trackpad and broader gameplay
regression checks remain pending.

### Embedded browser text input

The bridge's UIKit focus check previously recognized only `UITextField` and
`UITextView`. A focused WebKit input therefore fell through to the gameplay
handler, which consumed mapped key events before UIKit could deliver text.
WebKit's [content view](https://github.com/WebKit/WebKit/blob/main/Source/WebKit/UIProcess/ios/WKContentViewInteraction.h)
implements `UITextInput`, inheriting `UIKeyInput`, rather than either text-view
class. The bridge now recognizes any first responder adopting `UIKeyInput`,
including empty fields. The same check suspends pointer capture while editing;
the event handler releases held game input and forwards native key events.

A Catalyst regression test reproduces the old miss with a nested custom text
responder and checks empty fields, focus loss, ordinary game views and standard
text controls. Event-handler tests cover key down/up/modifier forwarding and
resuming gameplay. Follow-up checks also pass scroll, mouse clicks and drags
through while editing UIKit text, preserve matching `keyUp` delivery when
closing a text box or releasing Command, ignore read-only text views/labels,
disabled controls and hidden/inactive scenes, inspect visible non-key overlay
windows and non-view `UIResponder`s, and recognize non-Catalyst AppKit
`NSTextInputClient`/`NSTextInput` responders. Static Objective-C metadata in the
reviewed 3.3.1 framework shows neither `UnityView` nor its `UnityRenderingView`
superclass adopts a text-input protocol. No game addresses or byte patches
change. The reported login verification screen and bottom black bar still need a
physical retest; the tests do not establish the bar's origin or live login
behavior.

### Keyboard binding settings

The PC input layout showed keyboard rows, but the settings registry excluded
category 8 for mobile settings-platform values 2 and 3. Registry lookup for
binding ID 71 therefore returned null and left the prefab label `DTEXT`.

The fix changes the category filter `CHODNEDHGJE.ABNLJBEDBOM` at `0xcbf5dc0`:
branch `0xcbf5e40` changes from `81010054` to `0c000014`. This retains category 8
on the two mobile paths and continues the existing remaining filters. It changes
neither the global platform nor Unity's reported platform. Both 3.3.1 profiles
include the correction, with metadata/signature resolution for future builds.

The active new configuration path (`0xd9a8cc0`) calls this filter before passing
category records to the registry. Live checks confirmed category 8 is retained
on values 2 and 3. Before switching the test profile to PC graphics, the
bindings page rendered Interact, WASD and camera labels, and clicking a binding
entered key-change monitoring. Opening, editing and saving bindings in the new
configuration still need verification.

Earlier attempts to register version-zero records and bypass initializer hotfixes
did not help and were removed. A direct call of the compiled initializer left
its count at 132, which led upstream to the category exclusion.

## Archived app-level platform experiment

`com.HoYoverse.Nap-3.3.0-platform-pc-settings-test` is an explicit test profile.
It replaces the earlier Unity RuntimePlatform experiment, which stalled config
loading. The new profile leaves Unity's reported platform and the existing
stable ZZZ profile unchanged; it changes only app-level platform queries.

IL2CPP metadata maps the affected functions to
`Foundation.AppUtils.GetApplicationPlatform`,
`Foundation.AppUtils.IsMobilePlatform`, and
`Foundation.AppUtils.IsPCPlatform`. Their disassembly has a boolean selector:
the zero/Unity branch tail-calls the Unity platform helpers, while the
app-platform branch reads app-specific state. The test changes one return
instruction in each app branch:

- `GetApplicationPlatform(true)` returns PC enum `3`. This enum value is
  inferred from HSR 4.6 during the experiment. The ZZZ 3.4.0 settings registry
  uses its own mapping described above.
- `IsMobilePlatform(true)` returns false on its app-platform branch. The
  original instruction reads a cached mobile flag independently of the platform
  enum getter. The patch sets w0 to zero before the existing epilogue.
- `IsPCPlatform(true)` returns true, enabling app-level PC behavior.
- Unity platform queries (`false` selector) remain untouched. The existing ZZZ
  PC input selector and Input System bridge are retained.

The HSR test needed edits to its legacy `InControlInputModule.Process` path.
ZZZ uses the Input System bridge already tested for keyboard, mouse and physical
trackpad input.

Build and install this experiment explicitly, after restoring any current ZZZ
profile:

~~~sh
python3 patch.py build --profile com.HoYoverse.Nap-3.3.0-platform-pc-settings-test
python3 patch.py install --profile com.HoYoverse.Nap-3.3.0-platform-pc-settings-test
~~~

Restoring this test profile returns the app to the original unpatched files.
The stable profile's retained backup remains separate. The PC enum and visual
settings behavior in this ZZZ-specific profile still require runtime validation.

The earlier Unity getter override stalled configuration loading. Three local
launch logs reported `NullReferenceException` from
`Foundation.MouseInputEnhancement.InitAllState`. The throw at `0xb0a4ffc`
follows a null position-control check at `0xb0a4aa8`. Restoring original files
restored loading. This is evidence of a local startup failure; the examined logs
did not establish server detection or rejection.

An earlier workaround made `MouseInputEnhancement.get_EnabledOnPlatform` at
`0xb0a6274` return false. That restored loading, but also disabled the game's
scroll accumulation. The final implementation creates a complete Mouse before
configuration loading and keeps the original enhancement component enabled.
Its startup log confirms initialization without the original exception. In the
stable profile, only the eight-byte PC selector remains patched in UnityFramework.

A temporary read-only probe found that GameController reported a keyboard and
mouse, while Unity had a current keyboard and no current mouse during its 120
samples. The probe was removed after diagnosis. A separately linked native bridge
then created Mouse and Keyboard layouts through this build's InputSystem and
fed StateEvents from app-local AppKit monitors. Runtime validation found non-null
mouse position/delta controls. Capture/release and the combined physical keyboard,
WASD-release, F1/F2 and mouse-look test succeeded.

## Native bridge addresses

All are preferred UnityFramework VM addresses, relative to its zero preferred
base; the bridge adds the loaded image's slide. They are valid only for the exact
hash enforced by the installer.

| Address or offset | Purpose |
| --- | --- |
| `0x1c69e278` | Managed static-storage pointer |
| static `+0x2ae78` | InputManager |
| static `+0x2b2c0`, `+0x2b4c0` | Current Keyboard and Mouse |
| `0x133ade68` | Mouse.MakeCurrent |
| `0xb0a61d4` | Enable original mouse processing after device validation |
| `0x13a84cb0` | UTF-8 IL2CPP string creation with explicit length |
| `0x133fa120` | InputSystem.AddDevice(layout, name, variants) |
| device `+0x144` | Device ID |
| mouse `+0x178`, `+0x170` | Position and delta controls |
| `0x138d66b4`, `0x138d66f0` | Native input time and event queue |
| `0x1389069c`, `0x138906ac` | Screen width and height |
| `0x1380e1c8`, `0x1380e1a8` | Unity cursor lock and visibility |

The event header uses a 20-byte NativeInputEvent plus a four-byte state format.
The standard MouseState prefix is 30 bytes, with scroll X/Y at offsets 16/20.
This build's FastMouse appends controls to a 49-byte device state. The bridge
validates the live MOUS format and state size, zero-pads the event to that size,
and rejects unexpected layouts. Keyboard state is a
14-byte bitset. The native source has layout assertions and a verified key table.
Unity accumulates mouse scroll events and resets scroll during the next update.
The bridge clears its transient values after each queue operation.

References for the public event layouts and accumulation behavior:

- [Unity NativeInputEvent](https://github.com/Unity-Technologies/UnityCsReference/blob/master/Modules/Input/Private/Input.cs)
- [Unity Input System 1.3 MouseState and Mouse](https://github.com/Unity-Technologies/InputSystem/blob/1.3.0/Packages/com.unity.inputsystem/InputSystem/Devices/Mouse.cs)

The repository contains authored patch code and notes. Proprietary game files,
metadata dumps, disassembly, personal paths, and runtime account logs are excluded.

## Scrolling

Raw 30-byte events did not produce a nonzero scroll control in the examined
runtime test. Matching the live 49-byte Mouse state did. The bridge also makes
its Mouse current before queueing events, so the original mouse enhancement
component compares scroll controls from the correct device. Native scroll
processing is preserved rather than bypassed with a game-action patch.
Both axes accumulate precise trackpad deltas until 16 points produce a standard
120-unit wheel event. A fresh native line-scroll CGEvent becomes a non-continuous
AppKit wheel event, preserving the source location and targeting the game window.
Trackpad gesture metadata is not copied. It is scheduled on the main queue
after the gesture callback, processed once through the ordinary wheel handler,
and delivered to the hit-tested native view's scrollWheel handler; the original
precise event is consumed, avoiding recursive conversion or duplicate delivery.
Fractions carry forward; gesture start/cancel and focus loss clear the
remainders. A scroll event without a window can use the active
application's key window. The original mouse component is enabled after the
bridge validates its Mouse, rather than waiting for game-asset loading, so the
login/settings screen has the same mouse processing.

Injected wheel events verified graphics-list scrolling, but that result did not
establish physical trackpad support. Physical trackpad behavior was confirmed
after the mouse-presence callback fix described below. Status logging reports the
first local/precise scroll event and first nonzero Unity scroll state without
recording scroll values or keystrokes. Unused legacy and direct-reader
experiments were removed.

AppKit's public CGEvent window-under-pointer fields do not bind `NSEvent.window`.
A native runtime test found window number 0 on a fresh wheel event.
`_eventRelativeToWindow:` binds it to the target NSWindow, but queue/dequeue can
discard that binding. The ordinary wheel handler therefore reapplies the binding
after dequeueing, before returning the event for UI dispatch. A WindowServer-backed
test verifies this routing sequence with an invisible test window. The private
selector is checked at runtime; its availability is an OS compatibility constraint.

Production dispatch retains the bound NSEvent in a main-queue callback rather
than relying on implicit monitor re-entry through NSApplication.postEvent. The
callback processes its coarse event once, binds it to the game window, hit-tests
the window's content view and invokes the native target's scrollWheel handler.
The WindowServer-backed regression test verifies that the real target NSView
receives the correct coarse deltas through this same helper.

Physical trackpad input remained unresponsive through commit `61cce82`, despite
passing event-conversion and native-view dispatch checks. This showed that those
checks alone did not establish the trackpad-to-game path.

## Confirmed mouse-presence fix

A bounded diagnostic on physical gestures recorded hundreds of precise AppKit
events, thresholded wheel events, nonzero bridge Mouse scroll, and nonzero
`MouseInputEnhancement.CurrentScrollDelta`. The processor was enabled and the
bridge Mouse was current. GameController had one mouse but no registered wheel
or axis callbacks; forwarding to an existing callback was therefore not applicable.

Legacy `Input.mousePresent` still returned false. Native disassembly showed
`StandaloneInputModule.Process` checking its BaseInput mouse-present getter before
calling `ProcessMouseEvent` (`0x13933864` call, `0x13933868` conditional branch).
Consequently the UI did not consume the already accumulated scroll. A trial NOP
of that branch was insufficient and was removed; this game also has hotfix dispatch
before the native body. Do not retain that unsuccessful instruction patch.

The getter at `0x138d4d8c` tail-calls the native function pointer at preferred VM
`0x1c693fe0 + 0x6f18 = 0x1c69aef8`. The bridge now saves that callback and replaces
it in writable data after validating its Mouse. It returns true while ready and
otherwise delegates to the original. Installation is idempotent to avoid saving
the bridge as its own fallback. No additional framework instruction patch is used.

The resulting runtime reported `legacyMousePresent=1`, with the callback called
throughout UI updates. Physical gestures produced matched nonzero control and
processed-scroll samples. Physical trackpad scrolling was confirmed on
2026-11-01. Camera zoom and other mouse hardware have not been independently
tested. Diagnostics are bounded to 30 aggregate lines, at most one per second,
without input coordinates.

## Capture after Dock activation

Dock activation with the cursor outside the game window exposed a frozen-pointer
case; switching with the cursor inside worked. The bridge previously
disconnected mouse/cursor association immediately when Unity requested capture.
An outside cursor could then remain fixed outside the window, preventing
app-local mouse events from reaching the game.

On capture entry, the bridge now checks the cursor in content-view coordinates.
If outside, it converts the content center through window and screen coordinates,
flips the AppKit Y coordinate against the primary display's top edge, and uses
CGWarpMouseCursorPosition before disconnecting association. This API does not
generate a synthetic movement event. An inside cursor is left alone. Missing
window/geometry defers capture; a failed warp restores association instead of
locking outside. Geometry tests cover Dock positions, edges, empty content and
displays above/left of the primary. Physical Dock reactivation awaits confirmation.

Initial Dock capture worked, while subsequent physical checks exposed intermittent
cursor visibility/capture failures and a first-motion camera jump. Capture now
waits 150 ms after activation while restoring association, allowing native focus
handlers to settle before recapturing. During capture, a visible Quartz cursor is
hidden again without incrementing the hide count on every frame. The first
movement sample and samples in the first 100 ms of capture are discarded so
cursor repositioning cannot become a camera delta. Tests cover delayed first
movement and settled samples. Physical validation of this follow-up remains
pending.
