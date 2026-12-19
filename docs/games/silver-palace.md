# Silver Palace

## 1001.0.1 (build 1)

- **Profile:** [`silver-palace`](../../profiles/com.elementagames.silverpalace.apple-1001.0.1.json)
  (test only; pins the full signed executable SHA-256 and Mach-O UUID)
- **Identity:** bundle `com.elementagames.silverpalace.apple`, arm64 Catalyst
  executable `SilverPalaceClient`
- **Status:** **half functional** — WASD, mouse capture and camera rotation
  work; touch joystick and mobile tutorial prompts remain.

Another signing or PlayTools install may produce a different hash even for the
same marketing version. Disable PlayCover keymapping and close the game before
running these commands (and before changing plugins or updating):

~~~sh
python3 patch.py apply --profile silver-palace
python3 patch.py status --profile silver-palace
python3 patch.py restore --profile silver-palace
~~~

The bridge follows Unreal's capture request during gameplay while leaving login
and menus on native clicks. **Option+M** toggles capture manually; **Escape**
releases it and sends Escape to the game (cleared by the next game capture
transition). Focus loss releases held controls.

### Downloaded files

`mac-absolute-file-paths` is enabled by default. Set its `enabled` flag to
`false` and run `python3 patch.py update --profile silver-palace` with the game
closed to restore original path handling alone.

Unreal's iOS filename converter (`0x1010761e0`) takes an `FString` pointer in
`x1` and returns the converted string through `x8`. After the on-demand
resource check, it only checks `/var/`; on this Mac the game passes `/Users/`
paths, so absolute opens fail with `ENOENT` while relative opens of the same
pack succeed (causing repeated downloads).

- At file offset `0x107621c`, the edit replaces the inline `FString` copy with
  a call to helper `0x101a80934` (`x0 = sp+0x60`, `x1 = source`). Both allocate
  via `0x100f696e0`, copy `2 × length` bytes, and clear capacity on empty
  strings.
- The freed space runs a bounded comparison (`0x100f862a4`) against the
  seven-character UTF-16 literal `/Users/` (`0x10af13ca2`). A match transfers
  the local copy to the result (`0x10107629c`); a miss resumes at `0x101076258`
  for the on-demand check, five-character `/var/` literal (`0x10a8ba856`), and
  relative fallback.
- Callers include reads (`0x101078a24`), writes (`0x101078dd4`), metadata,
  deletion and rename (`0x101076874`, `0x101076f30`, `0x1010775d8`). System-wide
  I/O and the background network service are untouched.
- On a signed copy, `/var/`, `/Users/` and on-demand paths were preserved,
  `/UsersExtra/` and `/variable/` did not match, both relative and absolute
  opens succeeded, the verification cache populated with 1,596 entries, and a
  disposable write/read round-tripped at its absolute `Documents` path.

### Desktop UI

The game forces Touch on iOS even when keyboard events reach Unreal. The
reflected `EHardwareDevicePrimaryType` table (`0x10bcf8080`) maps `1` =
KeyboardAndMouse, `2` = Gamepad and `3` = Touch; the input hub stores
`CurrentDevicePrimaryType` at `+0x29` (descriptor `0x10c4781d8`). Three edits
change the iOS default from `3` to `1` while keeping explicit overrides intact:

| Input hub method | Preferred VM address | File offset | Register |
| --- | --- | --- | --- |
| `OnInitialize` | `0x1073226f4` | `0x73227dc` | `w20` |
| `OnInputDeviceChanged` | `0x107322c50` | `0x7322cd8` | `w20` |
| `ClearForcedCurrentDevicePrimaryType` | `0x107327900` | `0x732799c` | `w21` |

The widget update (`0x106c3db4c`) calls getter `0x1072fba14`, stores
`1 << value` at `+0x308`, and calls `WBPSetInputDevice` via `0x1063d8880`
(UI mask `2` = KeyboardMouse, `8` = Touch; `EUIInputDevice` at `0x10c145248`).

Separately, `USPCommonUserWidget.WBPSetPlatform` (`0x105fa5154`, table
`0x10c37af90`) is edited at file offset `0x5fa51b8` to pass PC (`w1 = 1`) to
virtual slot `+0x530` (implementation `0x106b3f534`, writes `+0x375`) while
consuming the Blueprint argument normally. The platform enum (`0x10c37b308`)
lists PC = `1`, Gamepad = `2`, Mobile = `3`. Other subsystem platform checks
are untouched.

#### Platform-specific scripts

The UnLua loader (`0x104cfde20`) reads `ClientVersion.TargetType` from
`BaseVersion.ini` and selects `MOBILE/` at `0x104cfdfd4`, trying
platform-specific compiled scripts before shared ones (`0x104cfe270`,
`0x104cfe358`). Base scripts ship in
`cookeddata/silverpalace/content/paks/pakchunk0_scriptrelease-iosclient.pak`;
updates ship in `Documents/SilverPalace/PersistentDownloadDir/Paks`.

Mounted iOS content had no `PC/` files for 1,762 observed mobile script
requests, and forcing PC in the loader stalled before Lua init. Keep iOS loader
selection intact: the HUD manager reads `C_HUDSystemGroup.Sheet_Mobile`, and
the table registry held `C_HUD_BigWorld_Mobile` without `C_HUD_BigWorld`. A PC
script overlay would need matching data tables, widgets and script revision.

### Automatic capture

Only the game thread reads Unreal objects:

- At `0x103fbc7bc`, the engine loads `GEngine` from zero-initialized `__DATA`
  (`0x10d57b620`) → `GameViewport` (`+0xab0`) → `World` (`+0x70`, descriptors
  `0x10b91b738`, `0x10bb9f2a0`).
- Cursor refresh (`0x107327534`) calls `0x104838b28` with `World` in `x0` to
  get the first player controller; `Pawn` is at `+0x2d0` (descriptor
  `0x10bb46a88`).
- Setters `0x104458718` and `0x104454778` identify bit 0 at `+0x544` as
  `bShowMouseCursor`. `SetViewportCaptureMouseMode` (`0x1073307f4`) calls
  `0x103fb3fe0` to write the mode at viewport `+0x3aa` (enum `0x10b91e2d8`:
  modes `1` and `2` are permanent capture).
- The bridge requires permanent capture, a possessed pawn and a hidden cursor,
  sending only the boolean to AppKit.

### Input path

Enhanced Input, Silver Palace input state groups and mapping contexts exist in
the binary, but their presence does not show which contexts mobile gameplay
activates. The bridge enters below action mapping at the iOS platform layer.

In the inspected Mach-O, `__TEXT` starts at `0x100000000` (file offset `0`)
and `__DATA_CONST` starts at `0x10b580000` (file offset `0xb580000`); the dylib
adds the main image slide.

- **Interface setup:** the constructor sets vtable `0x10b64cea8`, allocates
  `0x2c0` bytes, calls `FIOSInputInterface` (`0x10148fd08`) and stores it at
  application `+0x98` (interface vtable `0x10b64d150`).
- **Pointer lock:** `-[IOSViewController prefersPointerLocked]` (`0x101494b64`)
  ends at `0x101494b98` with `mov w0, #1; ret`, which PlayTools only suppresses
  when keymapping is enabled. File offset `0x1494b98` changes it to return `0`
  so UIKit leaves the login cursor free.
- **Duplicate devices:** file offset `0x148feb8` branches from VM `0x10148feb8`
  to `0x10148ffe4` to skip keyboard/mouse device and observer registration
  (avoiding duplicate GameController events) while keeping the shared block
  descriptor and controller observer. Both instruction words are recorded.
- **Polling hook:** application vtable slot `0x10b64cec8` points to
  `PollGameDeviceState(void *app, float delta)` (`0x10148d890`), which loads
  the interface at `+0x98` and calls `0x10148db44`. The bridge verifies the
  pointer before replacing it in process, checks interface vtable and message
  handler (`+8`), drains AppKit transitions on the poll thread, and calls the
  original poll.
- **Event queue:** OS keyboard (`0x101490768`) and button (`0x10149051c`)
  blocks enqueue two 32-bit words; drain (`0x101490a18`) calls `0x101490ad8`
  (`x0` = interface, `x1` = event pointer). Down/up pairs: `10/11` keys (second
  word is both key and char code), `1/2` left, `3/4` right, `25/26` middle,
  `50/70` and `51/71` side buttons.
- **Motion / scroll:** mouse block (`0x1014904fc`) adds X and subtracts Y
  (matching AppKit's downward-positive Y); scroll block (`0x101490754`) adds
  vertical axis. With `+0x2bc` set, `0x10148dd34` converts floats
  `+0x2b0`/`+0x2b4` to integer raw motion, calls handler slot `+0x80`, sends
  float `+0x2b8` to `+0x68`, and clears all three.

### Key registration

Key handlers `0x101662038` and `0x101663084` fetch the manager (`0x1014729b0`)
and call `0x101473afc` (virtual key map first, then char map at `+0x50`). Init
(`0x101474018`) registers printable chars via `0x10145a0a8` and virtual keys
`1000` (Enter), `1001` (Backspace) and `1002` (Escape). The bridge uses
physical US key positions plus private virtual codes for Tab, modifiers,
navigation and F1–F12; Command shortcuts stay with macOS.

Extra keys follow the initializer at `0x101474168` and `0x1014744ec`:

- `0x101185be8`: name constructor (destination, UTF-16 name, mode `1`).
- `0x1014730a8`: resolves a 24-byte `FKey` (8-byte name + two shared-pointer
  words).
- `0x101478298`: inserts `(map, {uint32 code*, FKey*}, NULL)`, copying the key
  and retaining its shared reference for process lifetime.

### Verification

- **Synthetic / copy checks:** a signed temporary copy reached the poll hook
  and registered 30 extra keys. Synthetic W/Shift, middle-button, relative
  motion, left-click, focus rejection, capture/release, Option+M, Escape, and
  install/update/restore (preserving entitlements and exact original hash) all
  passed. The startup viewport requested mode `2` with no pawn and a hidden
  controller cursor; with the profile applied, UIKit reported no pointer lock
  and the macOS cursor stayed visible.
- **Physical gameplay:** user confirmed WASD movement, mouse capture and camera
  rotation. The input hub and common widget edits alone left the touch joystick
  visible and the tutorial requesting joystick input. Desktop HUD, tutorial
  prompts, combat bindings, menu release and scrolling still need gameplay
  verification before promoting the profile.
