# Arknights: Endfield

## 1.7.2

- **Profile:** [`endfield`](../../profiles/com.gryphline.endfield.ios-1.7.2.json)
  (test only; select with `--profile endfield`)
- **Identity:** bundle `com.gryphline.endfield.ios`, executable `Endfield`
- **Original framework SHA-256:**
  `eb5c92fa5f638e63d37295d08a0583f32d6c29d50172574de786160edcea806c`
- **Status:** **left click doesn’t work** (user-reported; cause unknown).

The framework is a decrypted thin arm64 image where examined `__TEXT` patch
addresses equal file offsets (`__text` starts at `0x4000`). IL2CPP v29 metadata
uses 92-byte type rows, 32-byte method rows and 40-byte image records. Method
tokens resolve through per-assembly code-generation module tables; chained-fixup
pointers carry high encoding bits, so recovered targets use the low 36 bits
(checked against disassembly).

### Framework edits

Platform enums, graphics settings and renderer behavior stay unchanged.

| Name | File offset | Expected | Replacement |
| --- | --- | --- | --- |
| `initial-keyboard-input` | `0x189c490` | `68fe09d008a13191` | `00008052c0035fd6` |
| `provider-keyboard-support` | `0x189c514` | `000080d2fd7bc1a815000014` | `20008052fd7bc1a8c0035fd6` |
| `inlined-initial-keyboard-input` | `0x189d9e0` | `33008052` | `13008052` |

- `LocalDeviceInfoProvider.get_initialInputType` (`0x189c490`) returns keyboard
  enum `0` (`DeviceInfo.get_usingKeyboard` compares `inputType == 0`; touch is
  `1`, controller is `2`).
- `SupportsInputType` (`0x189c514`) returns true on the keyboard-only path
  instead of tail-calling `DeviceInfo.get_isPCorConsole`, keeping stack
  restoration, touch/controller handling and invalid-type rejection intact.
- `DeviceInfo.Init` (`0x189d9e0`) inlines the getter in its local-provider
  branch, so patching the getter alone leaves touch enum `1`. The edit loads
  `0` into `w19`.

### Input System class references and fields

Endfield stores statics in separate IL2CPP classes rather than ZZZ's flat
region. Each class's static-storage pointer sits at `+0xb8`. Unresolved
references carry odd metadata tokens and must not be dereferenced.

| Identity | Class-reference VM address | Verified member |
| --- | --- | --- |
| `InputSystem` | `0x14e551f0` | manager at `+0x8` (`AddDevice` `0xe55444c`, `get_metrics` `0xe557650`) |
| `Keyboard` | `0x14e56378` | current at `+0x0` (`Keyboard.get_current` `0xe565690`) |
| `Mouse` | `0x14e592a0` | current at `+0x0` (`Mouse.get_current` `0xe5676fc`, `MakeCurrent` `0xe5677ac`) |
| `CameraManager` | `0x14e50c50` | member at `+0x30` (`CameraUtils.get_cameraManager` `0x20916c0`) |

| Field | Offset |
| --- | --- |
| `DeviceID` | `InputDevice +0xe0` |
| `StateBlock` | `InputControl +0x10` |
| `MousePosition` | `Mouse +0x188` |
| `MouseDelta` | `Mouse +0x190` |
| `MouseScroll` | `Mouse +0x1b8` |

The camera adapter calls `CameraManager.OnInput` (`0x207d724`, native ABI
`void(manager, float x, float y, MethodInfo*)`), reading the manager from
`CameraManagerType` (`0x14e50c50`) → static storage `+0xb8` → member `+0x30`.
The callback dispatches to the active controller and keeps its suppression and
module checks.

### Native input ABI

- `il2cpp_string_new_len` thunk (`0xf46b824`) tail-branches to `0xf490768`
  (same thunk-table position as 1.6.3's `0x110f8c8c` → `0x1111d804`).
- `InputSystem.AddDevice`: `0xe55444c` (layout, name, variants strings).
- `Mouse.MakeCurrent`: `0xe5677ac` (mouse instance).
- Native input time / event queue: `0xe8e15f4` / `0xe8e1690`.
- `Screen.width` / `Screen.height`: `0xe851158` / `0xe85118c`.
- Cursor lock / visibility: `0xe804238` / `0xe8041c4`.
- Legacy frame counter: `0xe8206ec`.
- Non-throwing internal-call lookup: `0xf4aed5c` (called by the throwing lookup
  at `0xf48ed0c`). Missing legacy entries leave initialization pending without
  installing partial hooks.
- `EnableMouseProcessing`: disabled (`0x0`) until device timing is verified.

### Mouse payload layout

`MouseState` metadata lists `position`, `delta`, `scroll`, `buttons`,
`displayIndex` and `clickCount`; `MouseState.WithButton` updates `buttons` at
`+0x18` and copies the 32-byte base prefix from `+0x0`. `FastMouse` descriptors
in `Initialize_ctrlMouse*` place:

- `position` at `+0`/`+4`, `delta` at `+8`/`+12`, `scroll` at `+16`/`+20`;
- `buttons` bitfield at `+24` (bits 0–4), `displayIndex` at `+26`,
  `clickCount` at `+28`;
- `pressure` at `+32`, `radius` X/Y at `+40`/`+44`, `pointerId` at `+48`.

Total storage is 49 bytes (matching 1.6.3's live measurement), so the profile
sets `mouse_state_bytes: 49`. The bridge still rejects a different live `MOUS`
format or size; a live 1.7.2 check remains pending.

### Legacy callback wrappers

Unity `InputLegacyModule` wrappers cache their callback under VM page
`0x156a6000`, resolve via `0xf48ed0c`, and tail-branch to the cached pointer.
Position/scroll getters pass caller-owned float arrays; key/button getters take
integer codes; axes take managed UTF-16 strings.

| Callback | Wrapper address | Cached slot |
| --- | --- | --- |
| `LegacyMousePresent` | `0xe8dfcac` | `0x156a6af8` |
| `Key` | `0xe8df07c` | `0x156a6a20` |
| `KeyDown` | `0xe8df17c` | `0x156a6a40` |
| `KeyUp` | `0xe8df0fc` | `0x156a6a30` |
| `AnyKey` | `0xe8df87c` | `0x156a6ab0` |
| `AnyKeyDown` | `0xe8df8b0` | `0x156a6ab8` |
| `MousePosition` | `0xe8df970` | `0x156a6ba0` |
| `MouseScroll` | `0xe8dfa00` | `0x156a6ba8` |
| `MouseButton` | `0xe8df33c` | `0x156a6a78` |
| `MouseButtonDown` | `0xe8df37c` | `0x156a6a80` |
| `MouseButtonUp` | `0xe8df3bc` | `0x156a6a88` |
| `Axis` | `0xe8df1fc` | `0x156a6a50` |
| `AxisRaw` | `0xe8df23c` | `0x156a6a58` |

The [legacy supplement](../porting.md#legacy-supplement) mirrors captured
clicks to both Input System and legacy callbacks while keeping uncaptured
clicks and drags on the native UI.

Captured clicks also rely on legacy key getters:

- `Beyond.UI.BattleControllerInputController.CheckNormalAttackBtn` (`0xe47c9b8`)
  checks `KeyCode.Mouse0` (`0x143`) in the Input System keyboard map, then falls
  back to `UnityEngine.Input.GetKey` (`0xe8df5e4`) and `GetKeyUp` (`0xe8df664`).
- `Beyond.Input.InputManager.{GetKey,GetKeyDown,GetKeyUp}` (`0xbd6bd9c`,
  `0xbd6c230`, `0xbd6c3d8`) and `InputBindingInfo._IsSourceKeyHeld`
  (`0xbd61a08`) follow the same fallback pattern.
- Those `KeyCode` overloads share cached callbacks `0x156a6a20`, `0x156a6a40`
  and `0x156a6a30` with the integer getters. Previously, captured clicks reached
  the bridge without triggering gameplay actions. Physical confirmation on 1.7.2
  is still pending.

`UIScrollReturn` and `ScrollWrapperReturn` stay disabled (no verified Endfield
caller normalization). Wheel scale is provisionally 1 Unity unit per step.
`globalgamemanagers` maps `MouseAxis1`, `MouseAxis2` and `MouseAxis3` to mouse
X, mouse Y and wheel; the profile binds those verified names.

### Automatic detection

The [Endfield contract](../signatures.md#endfield-contract) documents metadata,
cached-callback, class-reference and patch-site checks. The same masked rules
were tested against archived 1.6.3, and full 1.7.2 reconstruction checks every
address, field, edit and hash (including changed offsets and moved slots).

### Required runtime validation

Static verification passed for 1.7.2. To isolate the reported left-click
failure, verify on this exact build:

- Launch with all three edits and confirm `DeviceInfo` input mode `0`.
- Input System Keyboard/Mouse creation, resolved class statics and live `MOUS`
  format with a 49-byte state block.
- WASD movement, capture/release, focus transitions, mouse look via
  `CameraManager.OnInput`, menu clicks, captured combat clicks and Rewired
  axis/button reads.
- Physical wheel and trackpad scrolling (momentum and provisional wheel scale).
- Broader mouse buttons, modifiers, extended gameplay and restore.

## Archived 1.6.3

[`com.gryphline.endfield.ios-1.6.3`](../../profiles/archive/com.gryphline.endfield.ios-1.6.3.json)
(`767616ee9093e7ce8a588f30ed4beef3929d4adb0fcfb8ca100e7b8a77d4cb13`) keeps its
earlier offsets and addresses. Its physical validation notes (including the
2026-11-03 camera forwarding result) apply only to 1.6.3, not 1.7.2.
