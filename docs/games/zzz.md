# Zenless Zone Zero

## 3.4.0

- **Profiles:** [`zzz`](../../profiles/com.HoYoverse.Nap-3.4.0.json) (regular)
  and [`zzz-test`](../../profiles/archive/com.HoYoverse.Nap-3.4.0-platform-pc-settings-test.json) (archived)
- **Build / SHA-256:** bundle version 3.4.0 (build 6), original framework
  `94d129d49660082439700af75325ec325074bafb90b945afb5b640e327fe36c2`
- **Status:** regular profile launched, initialized bridge devices, and is
  reported tested and working by the user.

| Function | Preferred VM address | Patch file offset | Behavior |
| --- | --- | --- | --- |
| Input selector | `0x10f7dcd0` | `0x10f7dcd0` | Return PC input-layout enum 2. |
| Settings category filter | `0x1089cdec` | `0x1089ce6c` | Retain keyboard binding category 8 on mobile settings paths. |

The input selector's helpers at `0x10f7dbc8` and `0x10f7dac0` both reference
the static pointer slot at `0x1cd505f8`, matching the device getters.

### PC graphics menu

`UIGeneralSettingsWidgetController.IFPPOFBCCHB` calls the settings lookup at
`0x1089ba14`, whose platform-specific row lookup uses
`FNHGJGNGLIG.PGGFEHFLHHF` at `0x1089af88`. The initializer at `0x1089ac2c`
maps WindowsPlayer (`2`) and WindowsEditor (`7`) to settings group `1`, and
iPhonePlayer (`8`) to group `2`. `AppUtils.ResetUnityPlatformValues`
independently uses `2` and `7` for its PC predicate.

The game hides a category when row lookup returns null or an empty list
(`0x1089b574`–`0x1089b584`). Forcing WindowsPlayer at `0x1089b080` hid the
Graphics tab on PlayCover; the iOS build needs a usable Windows row list before
that route can expose a PC menu. Both current profiles keep the original
platform lookup so the native Graphics tab stays visible.

### Input System mappings

| Field | 3.4.0 offset |
| --- | --- |
| `StaticInputManager` | `0x2c250` |
| `StaticKeyboard` | `0x2c6a0` |
| `StaticMouse` | `0x2c8a8` |
| `DeviceID` | `0x148` |
| `StateBlock` | `0x78` |
| `MousePosition` | `0x170` |
| `MouseDelta` | `0x158` |
| `MouseScroll` | `0x188` |

Field offsets come from verified native getters. The FastMouse setup uses a
49-byte mouse state matching `mouse_state_bytes`.

- In 3.3.1 and 3.4.0, `Mouse.get_current`, `Keyboard.get_current` and
  `InputSystem.AddDevice` each contain one `ADRP/ADD/LDR/ADD/LDR` chain (slot
  pointer, then member; the getters return that member in `x0`).
- In 3.3.0, the selector helpers and `AddDevice` build the byte index with
  `MOVZ/MOVK` and an unscaled register-offset `LDR`.
- `NativeInputSystem.IOCTL` (`0x13e25058`) loads its callback into `x4` and
  tail-calls it with `x0`–`x3` intact; its metadata token distinguishes the
  module's registration table from shifted tables that also look like valid
  callbacks.
- `NewString` (`0x13fd577c`) takes a UTF-8 pointer and byte length.
- The bridge enables the game's mouse processor via the boolean setter at
  `0xb2ded88` after creating the Mouse.

See the profile for the full address map and the
[porting guide](../porting.md#unity-input-system-contract) for calling
conventions.

## 3.3.1 (archived)

- **Profiles:** [`com.HoYoverse.Nap-3.3.1`](../../profiles/archive/com.HoYoverse.Nap-3.3.1.json)
  and [`platform-pc-settings-test`](../../profiles/archive/com.HoYoverse.Nap-3.3.1-platform-pc-settings-test.json)
- **Build / SHA-256:** bundle version 3.3.1 (build 4), original framework
  `657b2def5d3f7f687965bcc2764252ee579dc2701cf0a999ebea7da824c24d94`

The input selector moved to `0xbcc4f78`. Managed metadata identities, native
method registration and masked instruction checks establish the new addresses
(see [automatic detection](../signatures.md)). Mouse state remains 49 bytes and
keyboard state 14 bytes.

| Field | 3.3.1 offset |
| --- | --- |
| `StaticInputManager` | `0x2aea8` |
| `StaticKeyboard` | `0x2b2f0` |
| `StaticMouse` | `0x2b4f0` |
| `DeviceID` | `0x154` |
| `StateBlock` | `0x90` |
| `MousePosition` | `0x178` |
| `MouseDelta` | `0x168` |
| `MouseScroll` | `0x1b0` |

Both variants leave uncaptured down, drag and up events to the native UI
(fixing the purchase quantity slider snapping back) while routing captured
gameplay buttons through the bridge. Launch, world entry and device creation
were verified before the PC menu change; menu, trackpad and gameplay regression
checks remain pending.

### Embedded browser text input

WebKit's [content view](https://github.com/WebKit/WebKit/blob/main/Source/WebKit/UIProcess/ios/WKContentViewInteraction.h)
implements `UITextInput` (inheriting `UIKeyInput`), so the bridge checks that
protocol on the first responder to give empty web fields native input. Neither
`UnityView` nor `UnityRenderingView` adopts a text-input protocol in the
reviewed 3.3.1 metadata.

During editing, the bridge releases gameplay input, suspends capture and
forwards native events. [Focus checks](../../tests/native/text-input.m) and
[event tests](../../tests/native/event-handler.m) cover overlay windows, hidden
and disabled controls, matching key releases and resuming gameplay. The login
verification screen and reported black bar still need a physical retest.

### Keyboard binding settings

With the PC input layout active, the settings registry excluded category 8 for
mobile settings-platform values `2` and `3`, so binding ID 71 returned null and
left the prefab label `DTEXT`.

The fix patches `CHODNEDHGJE.ABNLJBEDBOM` (`0xcbf5dc0`): branch `0xcbf5e40`
changes from `81010054` to `0c000014`, retaining category 8 on both mobile
paths without altering the global or Unity-reported platform. Both 3.3.1
profiles include the fix, and `signatures/com.HoYoverse.Nap.json` resolves it
for newer builds.

The active configuration path (`0xd9a8cc0`) calls this filter before passing
category records to the registry. Live checks confirmed category 8 is retained
on values `2` and `3`. Before switching the test profile to PC graphics, the
bindings page rendered Interact, WASD and camera labels, and clicking entered
key-change monitoring. Opening, editing and saving bindings in the new
configuration still need verification.

## 3.3.0 (archived)

The [regular profile](../../profiles/archive/com.HoYoverse.Nap-3.3.0.json)
patches only the eight-byte PC selector. The
[test variant](../../profiles/archive/com.HoYoverse.Nap-3.3.0-platform-pc-settings-test.json)
also edits three `Foundation.AppUtils` methods (each with a boolean selector
whose false branch tail-calls Unity's original platform helper):

- `GetApplicationPlatform` returns enum `3` (inferred from HSR 4.6; ZZZ value
  and settings still need runtime verification).
- `IsMobilePlatform` returns false in `w0` before the existing epilogue (its
  cached flag is independent of the enum getter).
- `IsPCPlatform` returns true.

Overriding Unity's own platform stalled configuration loading:
`MouseInputEnhancement.InitAllState` threw at `0xb0a4ffc` after the null
position-control check at `0xb0a4aa8` because GameController saw a mouse while
Unity had no current Mouse. Disabling `get_EnabledOnPlatform` at `0xb0a6274`
also disabled scroll accumulation. Creating a Mouse with valid position and
delta controls before configuration loading and keeping mouse processing
enabled resolved it; physical checks confirmed capture, release, WASD release,
F1/F2 and mouse look on 3.3.0.

### Native bridge addresses

Preferred `UnityFramework` VM addresses relative to zero base (add dyld slide
at runtime; valid only for the exact hashed 3.3.0 binary):

| Address or offset | Purpose |
| --- | --- |
| `0x1c69e278` | Managed static-storage pointer |
| static `+0x2ae78` | `InputManager` |
| static `+0x2b2c0`, `+0x2b4c0` | Current `Keyboard` and `Mouse` |
| `0x133ade68` | `Mouse.MakeCurrent` |
| `0xb0a61d4` | Enable original mouse processing after device validation |
| `0x13a84cb0` | UTF-8 IL2CPP string creation with explicit length |
| `0x133fa120` | `InputSystem.AddDevice(layout, name, variants)` |
| device `+0x144` | Device ID |
| mouse `+0x178`, `+0x170` | Position and delta controls |
| `0x138d66b4`, `0x138d66f0` | Native input time and event queue |
| `0x1389069c`, `0x138906ac` | Screen width and height |
| `0x1380e1c8`, `0x1380e1a8` | Unity cursor lock and visibility |

The [event layout](../porting.md#unity-input-system-contract) places scroll
X/Y at offsets 16/20; Unity accumulates scroll until the next update, and the
bridge clears transient motion and scroll after delivery. Upstream references:
[Unity NativeInputEvent](https://github.com/Unity-Technologies/UnityCsReference/blob/master/Modules/Input/Private/Input.cs)
and [Unity Input System 1.3 MouseState / Mouse](https://github.com/Unity-Technologies/InputSystem/blob/1.3.0/Packages/com.unity.inputsystem/InputSystem/Devices/Mouse.cs).

### Scrolling

The 30-byte `MouseState` prefix alone yielded zero scroll in 3.3.0; sending
the full 49-byte FastMouse state and making that Mouse current lets the
enhancement component read the scroll controls.

For every 16 points of precise movement, the bridge creates a line-scroll
`CGEvent` at the source location without gesture metadata, consumes the
original gesture, runs the coarse event once through the ordinary wheel handler
on the main queue, and dispatches it to the hit-tested native view (falling
back to the active key window). Because `CGEvent` window-under-pointer fields
leave `NSEvent.window` unset, the bridge checks for private
`_eventRelativeToWindow:` at runtime and rebinds before dispatch (queueing can
drop the binding). The [WindowServer test](../../tests/native/native-wheel.m)
verifies delivery to an `NSView`.

### Confirmed mouse-presence fix

Physical gestures produced nonzero bridge scroll and
`MouseInputEnhancement.CurrentScrollDelta`, yet legacy `Input.mousePresent`
returned false. `StandaloneInputModule.Process` checks the `BaseInput` getter
before `ProcessMouseEvent` (call `0x13933864`, branch `0x13933868`), and
bypassing that branch alone failed because the game dispatches hotfixes before
the native body.

The getter at `0x138d4d8c` tail-calls the writable native function pointer at
preferred VM `0x1c693fe0 + 0x6f18 = 0x1c69aef8`. After validating its Mouse, the
bridge saves that pointer once and replaces it (returning true while ready and
delegating to the original otherwise), with no extra framework instruction
patch. Physical trackpad scrolling was confirmed on 3.3.0 on 2026-11-01; camera
zoom and other mouse hardware remain unverified.

## Capture after Dock activation

Disconnecting the cursor outside the window can freeze app-local mouse input:

- After activation, the bridge restores association for 150 ms while native
  focus handlers settle.
- It checks the cursor in content-view coordinates, leaving an inside cursor
  alone. For an outside cursor, it converts content center to screen
  coordinates, flips Y against the primary display's top edge, and calls
  `CGWarpMouseCursorPosition` before capture (missing geometry defers capture;
  failed warp restores association).
- It balances cursor hide calls if AppKit restores visibility, and discards the
  first motion sample plus all samples within 100 ms of capture to avoid
  camera jumps.

Geometry and timing have synthetic coverage; repeated physical Dock
reactivation still needs confirmation.
