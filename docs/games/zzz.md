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

### Input System mappings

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
map and the [porting guide](../porting.md#unity-input-system-contract) for the
bridge calling conventions.

The original hash, all patch bytes and both bridge layouts have been checked.
The regular profile launched and initialized the bridge devices. The user
reports that the regular 3.4.0 profile is tested and working.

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

Both variants leave uncaptured down, drag and up events to the native UI.
This fixed the purchase quantity slider snapping back. Captured gameplay buttons
still use the bridge. Launch, world entry and device creation were verified before
the PC menu change. The menu, trackpad and gameplay regression checks remain pending.

### Embedded browser text input

WebKit's [content view](https://github.com/WebKit/WebKit/blob/main/Source/WebKit/UIProcess/ios/WKContentViewInteraction.h)
implements `UITextInput`, which inherits `UIKeyInput`. The bridge checks that
protocol on the first responder so empty web fields get native input too.
Neither `UnityView` nor `UnityRenderingView` adopts a text-input protocol in
the reviewed 3.3.1 metadata.

During editing, the bridge releases gameplay input, suspends capture and
forwards native events. [Focus checks](../../tests/text-input.m) and
[event tests](../../tests/event-handler.m) cover overlay windows, hidden and
disabled controls, matching key releases and resuming gameplay. The login
verification screen and reported black bar still need a physical retest.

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

## ZZZ 3.3.0

The [regular profile](../../profiles/archive/com.HoYoverse.Nap-3.3.0.json)
patches only the eight-byte PC selector. The archived
[test variant](../../profiles/archive/com.HoYoverse.Nap-3.3.0-platform-pc-settings-test.json)
also changes three `Foundation.AppUtils` methods. IL2CPP metadata and disassembly
identify a boolean selector in each. The false branch tail-calls Unity's original
platform helper. On the true branch the test variant makes these changes.

- `GetApplicationPlatform` returns enum 3, inferred from HSR 4.6. The ZZZ
  value and resulting settings still need runtime verification.
- `IsMobilePlatform` returns false in w0 before the existing epilogue. Its
  cached flag is independent of the enum getter.
- `IsPCPlatform` returns true.

Overriding Unity's own platform stalled configuration loading.
`MouseInputEnhancement.InitAllState` threw at `0xb0a4ffc` after the null
position-control check at `0xb0a4aa8`. GameController saw a mouse while Unity
had no current Mouse. Disabling `get_EnabledOnPlatform` at `0xb0a6274` also
disabled scroll accumulation. The bridge creates a Mouse with valid position
and delta controls before loading configuration and keeps mouse processing
enabled. Physical checks confirmed capture, release, WASD release, F1/F2
and mouse look on this build.

### Native bridge addresses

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

The [event layout](../porting.md#unity-input-system-contract) places scroll X/Y
at offsets 16/20. Unity accumulates scroll until the next update. The bridge
clears transient motion and scroll after delivery to the enabled backends.

References for the public event layouts and accumulation behavior:

- [Unity NativeInputEvent](https://github.com/Unity-Technologies/UnityCsReference/blob/master/Modules/Input/Private/Input.cs)
- [Unity Input System 1.3 MouseState and Mouse](https://github.com/Unity-Technologies/InputSystem/blob/1.3.0/Packages/com.unity.inputsystem/InputSystem/Devices/Mouse.cs)

### Scrolling

The 30-byte MouseState prefix alone produced zero scroll in 3.3.0. Sending
the full 49-byte FastMouse state and making that Mouse current lets the
enhancement component read the correct scroll controls.

For each 16 points of precise movement, the bridge creates a line-scroll
CGEvent at the source location without gesture metadata. It consumes the
original gesture, runs the coarse event once through the ordinary wheel
handler on the main queue and dispatches it to the hit-tested native view.
The active key window is the fallback for events without a window.

CGEvent window-under-pointer fields leave `NSEvent.window` unset. The bridge
checks for the private `_eventRelativeToWindow:` selector at runtime and
rebinds before dispatch because queueing can lose the binding. The
[WindowServer test](../../tests/native-wheel.m) verifies delivery to an NSView.
Physical trackpad scrolling also required the legacy callback below.

### Confirmed mouse-presence fix

Physical gestures produced nonzero bridge scroll and
`MouseInputEnhancement.CurrentScrollDelta`, yet legacy `Input.mousePresent`
returned false. `StandaloneInputModule.Process` checks the BaseInput getter
before calling `ProcessMouseEvent` (call at `0x13933864`, conditional branch
at `0x13933868`). Bypassing that branch alone failed. The game also dispatches
hotfixes before the native body.

The getter at `0x138d4d8c` tail-calls the native function pointer at preferred VM
`0x1c693fe0 + 0x6f18 = 0x1c69aef8`. The bridge now saves that callback and replaces
it in writable data after validating its Mouse. It returns true while ready and
otherwise delegates to the original. Installation is idempotent to avoid saving
the bridge as its own fallback. No additional framework instruction patch is used.

Physical trackpad scrolling was confirmed on 3.3.0 on 2026-11-01. Camera
zoom and other mouse hardware remain unverified.

## Capture after Dock activation

Disconnecting the cursor outside the window can freeze app-local mouse input.
After activation the bridge restores association for 150 ms while native
focus handlers settle. It checks the cursor in content-view coordinates,
leaving an inside cursor alone. For an outside cursor it converts the content
center to screen coordinates, flips Y against the primary display's top edge
and calls `CGWarpMouseCursorPosition` before capture. Missing geometry defers
capture and a failed warp restores association.

The bridge balances cursor hide calls if AppKit restores visibility. It
discards the first motion sample and all samples within 100 ms of capture
to avoid camera jumps. Geometry and timing have synthetic coverage.
Repeated physical Dock reactivation still needs confirmation.
