# Arknights: Endfield 1.7.2

**Left click doesn’t work** according to user testing. The cause is unknown.

Select the [test profile](../../profiles/com.gryphline.endfield.ios-1.7.2.json)
explicitly with `--profile endfield`. The executable is `Endfield` in bundle
`com.gryphline.endfield.ios`.

Framework SHA-256:
`eb5c92fa5f638e63d37295d08a0583f32d6c29d50172574de786160edcea806c`.
The framework is a decrypted thin arm64 image. In this build the examined
`__TEXT` patch addresses equal their file offsets; `__text` starts at `0x4000`.
IL2CPP metadata reports version 29; examined type rows are 92 bytes, method rows
32 bytes and image records 40 bytes. Method tokens resolve through per-assembly
code-generation module tables. Chained-fixup pointers in those tables carry high
encoding bits; recovered targets use the low 36 bits and were checked against
disassembly.

## Framework edits

The profile includes three scoped framework edits. Platform enums, graphics
settings and renderer behavior retain their original values.

| Name | File offset | Expected | Replacement |
| --- | --- | --- | --- |
| `initial-keyboard-input` | `0x189c490` | `68fe09d008a13191` | `00008052c0035fd6` |
| `provider-keyboard-support` | `0x189c514` | `000080d2fd7bc1a815000014` | `20008052fd7bc1a8c0035fd6` |
| `inlined-initial-keyboard-input` | `0x189d9e0` | `33008052` | `13008052` |

- `LocalDeviceInfoProvider.get_initialInputType` at `0x189c490` returns keyboard
  enum `0`. `DeviceInfo.get_usingKeyboard` independently compares its inputType
  field to zero; touch is `1` and controller is `2`.
- The keyboard-only path of `SupportsInputType` at `0x189c514` returns true
  instead of tail-calling `DeviceInfo.get_isPCorConsole`. Its stack restoration,
  touch/controller handling and invalid-type rejection remain intact.
- `DeviceInfo.Init` inlines the initial-input getter in its local-provider branch
  at `0x189d9e0`, so patching the getter alone leaves touch enum `1`. The patch
  loads keyboard enum `0` into `w19`.

## Input System class references and fields

Endfield keeps statics in separate IL2CPP classes, unlike ZZZ's shared
static-storage region. The class static-storage pointer is at `+0xb8`.
Unresolved references carry odd metadata tokens and must not be dereferenced.

| Identity | Class-reference VM address | Verified member |
| --- | --- | --- |
| InputSystem | `0x14e551f0` | manager at `+0x8` (`AddDevice` `0xe55444c`, `get_metrics` `0xe557650`) |
| Keyboard | `0x14e56378` | current at `+0x0` (`Keyboard.get_current` `0xe565690`) |
| Mouse | `0x14e592a0` | current at `+0x0` (`Mouse.get_current` `0xe5676fc`, `MakeCurrent` `0xe5677ac`) |
| CameraManager | `0x14e50c50` | member at `+0x30` (`CameraUtils.get_cameraManager` `0x20916c0`) |

Recovered object fields:

| Field | Offset |
| --- | --- |
| `DeviceID` | InputDevice `+0xe0` |
| `StateBlock` | InputControl `+0x10` |
| `MousePosition` | Mouse `+0x188` |
| `MouseDelta` | Mouse `+0x190` |
| `MouseScroll` | Mouse `+0x1b8` |

The camera adapter calls `CameraManager.OnInput` at `0x207d724`, whose verified
Native ABI is `void(manager, float x, float y, MethodInfo*)`. The manager is
obtained from `CameraManagerType` at `0x14e50c50`, static storage `+0xb8`, member
`+0x30`. The callback dispatches to the active controller and retains its input
suppression and module checks.

## Native input ABI

Addresses were recovered from 1.7.2 metadata method tables and checked against
native disassembly:

- `il2cpp_string_new_len` thunk at `0xf46b824` tail-branches to implementation
  `0xf490768` (the same thunk-table position as 1.6.3's `0x110f8c8c` to
  `0x1111d804`). It creates managed UTF-8 strings with a length argument.
- `InputSystem.AddDevice` at `0xe55444c`: layout, name and variants strings.
- `Mouse.MakeCurrent` at `0xe5677ac`: mouse instance.
- Native input time and event queue at `0xe8e15f4` and `0xe8e1690`.
- `Screen.width` and `Screen.height` wrappers at `0xe851158` and `0xe85118c`.
- Cursor lock and visibility wrappers at `0xe804238` and `0xe8041c4`.
- Legacy frame counter at `0xe8206ec`.
- Non-throwing internal-call registry lookup at `0xf4aed5c` (called by the
  throwing lookup at `0xf48ed0c`). The bridge uses the non-throwing lookup for
  unused legacy callbacks; missing entries leave initialization pending without
  installing partial hooks.
- `EnableMouseProcessing` remains disabled (`0x0`) until its device timing is
  verified on this build.

## Mouse payload layout

The 1.7.2 `MouseState` metadata fields are `position`, `delta`, `scroll`,
`buttons`, `displayIndex` and `clickCount`. Disassembly of
`MouseState.WithButton` updates `buttons` at `+0x18` and copies the 32-byte
base prefix from `+0x0`. The `FastMouse` control-layout descriptors in its
`Initialize_ctrlMouse*` methods place:

- position at `+0`/`+4`, delta at `+8`/`+12`, scroll at `+16`/`+20`;
- buttons bitfield at `+24` (bits 0-4), displayIndex at `+26`, clickCount at
  `+28`;
- pressure at `+32`, radius X/Y at `+40`/`+44`, and pointerId at `+48`.

That requires 49 bytes of state storage, matching the prior live 1.6.3
measurement. The 1.7.2 profile therefore sets `mouse_state_bytes: 49`. The
bridge still rejects a different live `MOUS` format or size at runtime, and a
live 1.7.2 check remains pending.

## Legacy callback wrappers

Unity InputLegacyModule exposes ordinary internal-call wrappers. Each caches its
callback in writable memory under VM page `0x156a6000`, resolves the full
internal-call name through `0xf48ed0c`, then tail-branches to the cached callback.
Position and scroll injected getters pass caller-owned float arrays. Key and
button getters accept integer codes; axes accept managed UTF-16 strings. Every
slot below was recovered by decoding the `adrp`/`ldr` slot access in its wrapper
and checked against the profile.

| Callback | Wrapper address | Cached slot |
| --- | --- | --- |
| LegacyMousePresent | `0xe8dfcac` | `0x156a6af8` |
| Key | `0xe8df07c` | `0x156a6a20` |
| KeyDown | `0xe8df17c` | `0x156a6a40` |
| KeyUp | `0xe8df0fc` | `0x156a6a30` |
| AnyKey | `0xe8df87c` | `0x156a6ab0` |
| AnyKeyDown | `0xe8df8b0` | `0x156a6ab8` |
| MousePosition | `0xe8df970` | `0x156a6ba0` |
| MouseScroll | `0xe8dfa00` | `0x156a6ba8` |
| MouseButton | `0xe8df33c` | `0x156a6a78` |
| MouseButtonDown | `0xe8df37c` | `0x156a6a80` |
| MouseButtonUp | `0xe8df3bc` | `0x156a6a88` |
| Axis | `0xe8df1fc` | `0x156a6a50` |
| AxisRaw | `0xe8df23c` | `0x156a6a58` |

The [legacy supplement](../porting.md#legacy-supplement) mirrors captured
clicks to the Input System and legacy callbacks. Uncaptured clicks and drags
stay with the native UI.

The captured click path also depends on legacy key getters. On this build,
`Beyond.UI.BattleControllerInputController.CheckNormalAttackBtn` at
`0xe47c9b8` checks `KeyCode.Mouse0` (`0x143`): it first looks up the code in the
Input System keyboard map, then falls back to `UnityEngine.Input.GetKey` at
`0xe8df5e4` (and `GetKeyUp` at `0xe8df664` on release). The same fallback shape
appears in `Beyond.Input.InputManager.GetKey`, `GetKeyDown` and `GetKeyUp`
(`0xbd6bd9c`, `0xbd6c230`, `0xbd6c3d8`) and
`InputBindingInfo._IsSourceKeyHeld` (`0xbd61a08`): when the keyboard map has no
entry, including mouse button KeyCodes, they call legacy
`Input.GetKey`/`GetKeyDown`/`GetKeyUp`. Those KeyCode overloads share the cached
callbacks (`0x156a6a20`, `0x156a6a40`, `0x156a6a30`) with the integer
getters. Captured clicks reached the bridge without triggering gameplay
actions before the key mapping was added. Physical confirmation on 1.7.2
remains pending.

UI-specific scroll return addresses (`UIScrollReturn`, `ScrollWrapperReturn`)
remain disabled because no Endfield caller normalization has been verified on
this build. Wheel scale is provisionally one Unity unit per step.

The installed 1.7.2 `globalgamemanagers` InputManager asset independently maps
`MouseAxis1`, `MouseAxis2` and `MouseAxis3` to mouse X, mouse Y and wheel, and
all three labels and their descriptions are present in the asset. The profile
maps those verified names to the bridge's X, Y and scroll roles.

## Automatic detection

The [Endfield contract](../signatures.md#endfield-contract) describes the
metadata, cached callbacks, class references and patch-site checks.

The same masked native, wrapper and patch rules were checked against the
archived 1.6.3 framework, while the 1.7.2 full reconstruction compares every
bridge address, field, byte edit and hash. Changed field offsets and moved cached
slots are recovered by the resolver in tests.

## Required runtime validation

Static verification passed for 1.7.2. To isolate the reported failure, repeat
these checks on this exact build.

- launch with the three framework edits and confirm DeviceInfo input mode `0`;
- verify Input System Keyboard and Mouse device creation, resolved class statics
  and live `MOUS` format with a 49-byte state block;
- verify WASD movement, pointer capture/release, focus transitions, mouse look
  through `CameraManager.OnInput`, menu clicks, captured combat clicks and
  Rewired axis/button reads;
- verify physical wheel and trackpad scrolling, including momentum handling and
  the provisional wheel scale;
- verify broader mouse buttons, modifiers, extended gameplay and restoration.

## Archival note

The reviewed 1.6.3 profile (`767616ee9093e7ce8a588f30ed4beef3929d4adb0fcfb8ca100e7b8a77d4cb13`)
is retained in `profiles/archive/` with its earlier patch offsets and addresses.
Its physical validation notes, including the 2026-11-03 camera forwarding result,
apply only to that archived build and are not evidence for 1.7.2.
