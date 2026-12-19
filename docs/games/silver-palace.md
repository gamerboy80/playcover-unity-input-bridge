# Silver Palace 1001.0.1 (build 1)

The [test profile](../../profiles/com.elementagames.silverpalace.apple-1001.0.1.json)
targets the arm64 Catalyst executable `SilverPalaceClient` in
`com.elementagames.silverpalace.apple`. It pins the full PlayCover executable
SHA-256 and the Mach-O UUID. Another signing or PlayTools installation may
produce a different hash even for the same marketing version.

Disable PlayCover keymapping and close the game before applying the profile.

~~~sh
python3 patch.py apply --profile silver-palace
python3 patch.py status --profile silver-palace
python3 patch.py restore --profile silver-palace
~~~

Run restore with the game closed, before changing plugins or updating.
The bridge follows Unreal's capture request during gameplay. Login and
menus keep native clicks. **Option+M** toggles capture manually and
**Escape** releases it while sending Escape to the game. The next game
capture transition clears the override. Focus loss releases held controls.

## Downloaded files

The profile enables `mac-absolute-file-paths`. Set that edit's `enabled`
to `false` and run `python3 patch.py update --profile silver-palace`
with the game closed to restore the original path handling alone.

Unreal's iOS filename converter at `0x1010761e0` takes an FString pointer
in x1 and returns the converted string through x8. After the on-demand
resource check, it compares the beginning of the path with `/var/`.
On this Mac the game supplies absolute paths under `/Users/`. Without
the edit, the same verified pack opens by relative path but fails by
absolute path with ENOENT, causing repeated downloads.

At file offset `0x107621c` the adapter replaces the inline FString copy
with a call to the matching copy helper at `0x101a80934`. It takes the
destination in x0 (sp+0x60) and the source in x1. Both implementations
allocate through `0x100f696e0`, copy twice the character count in bytes
and clear capacity for an empty string. The helper frees enough instruction
space for a bounded comparison at `0x100f862a4` with the first seven UTF-16
characters at `0x10af13ca2` (`/Users/`). A match transfers the local copy
to the result at `0x10107629c`. A miss resumes at `0x101076258`, preserving
the on-demand resource check, the five-character `/var/` comparison
against `0x10a8ba856` and the relative path fallback.

The read and write paths call this converter at `0x101078a24` and
`0x101078dd4` before opening the file. Metadata, deletion and rename
also use it, including calls at `0x101076874`, `0x101076f30` and
`0x1010775d8`. It does not intercept system-wide I/O or change the
background network service.

On a signed copy, read and write conversions preserved `/var/`, `/Users/`
and on-demand resource paths. Neither `/UsersExtra/` nor `/variable/`
matched. Both relative and absolute opens succeeded for the same pack. The game populated its previously empty verification cache
with 1,596 entries. A disposable file opened through the native write
and read paths returned the same bytes at its absolute Documents path.

## Desktop UI

The game forces Touch on iOS even when keyboard events reach Unreal.
The reflected `EHardwareDevicePrimaryType` table at `0x10bcf8080` assigns
1 to KeyboardAndMouse, 2 to Gamepad and 3 to Touch. The input hub stores
`CurrentDevicePrimaryType` at +0x29 (descriptor at `0x10c4781d8`).
Three edits change the iOS choice from 3 to 1. Explicit temporary device
overrides remain intact.

| Input hub method | Preferred VM address | File offset | Register |
| --- | --- | --- | --- |
| OnInitialize | `0x1073226f4` | `0x73227dc` | w20 |
| OnInputDeviceChanged | `0x107322c50` | `0x7322cd8` | w20 |
| ClearForcedCurrentDevicePrimaryType | `0x107327900` | `0x732799c` | w21 |

The widget update at `0x106c3db4c` calls the device getter at `0x1072fba14`
and shifts 1 left by that value. It stores the result at +0x308 and calls
`WBPSetInputDevice` through `0x1063d8880`. The resulting UI mask is 2 for
KeyboardMouse and 8 for Touch (`EUIInputDevice` at `0x10c145248`).

The layout selector is separate. `USPCommonUserWidget.WBPSetPlatform`
maps to `0x105fa5154` in the function table at `0x10c37af90`. The edit
at file offset `0x5fa51b8` consumes the Blueprint argument normally but
passes PC (w1 = 1) to virtual slot +0x530. Its implementation at
`0x106b3f534` stores w1 at +0x375. The platform enum at `0x10c37b308`
lists PC, Gamepad and Mobile as 1, 2 and 3. These edits leave platform
checks for other subsystems alone.

### Platform-specific scripts

The UnLua loader at `0x104cfde20` reads `ClientVersion.TargetType` from
`BaseVersion.ini`. At `0x104cfdfd4` the iOS path selects `MOBILE/`. The
loader tries a platform-specific compiled script before the shared path
(`0x104cfe270` and `0x104cfe358`). The base scripts ship in
`cookeddata/silverpalace/content/paks/pakchunk0_scriptrelease-iosclient.pak`.
Updates also ship in `Documents/SilverPalace/PersistentDownloadDir/Paks`.

The mounted iOS content provided no matching `PC/` files for 1,762 observed
mobile script requests. Selecting PC in the loader on a temporary copy
stalled before Lua initialization. Keep the iOS loader selection intact.
The HUD layout manager reads `C_HUDSystemGroup.Sheet_Mobile`, and the
loaded table registry contained `C_HUD_BigWorld_Mobile` without a matching
`C_HUD_BigWorld`. A PC script overlay would need matching data tables
and compatible widgets as well as a matching script revision.

## Automatic capture

Only the game thread reads Unreal objects. At `0x103fbc7bc` the engine
loads GEngine from `0x10d57b620` in zero-initialized `__DATA`, then loads
GameViewport at +0xab0. The viewport's World is at +0x70 (descriptors
`0x10b91b738` and `0x10bb9f2a0`). The input hub's cursor refresh at
`0x107327534` calls `0x104838b28` with World in x0 to resolve the first
player controller. Its Pawn is at +0x2d0 (descriptor `0x10bb46a88`).

The controller setter at `0x104458718` and reflected flag setter at
`0x104454778` identify bit 0 at +0x544 as `bShowMouseCursor`. The input
hub's `SetViewportCaptureMouseMode` at `0x1073307f4` calls `0x103fb3fe0`
to write the mode at viewport +0x3aa. The enum at `0x10b91e2d8` identifies
modes 1 and 2 as permanent capture. The bridge requires one of these
modes, a possessed pawn and a hidden cursor. It sends only the resulting
boolean to AppKit. Missing objects, visible cursors and temporary capture
modes leave the pointer free.

## Input path

This build includes Enhanced Input, Silver Palace input state groups, a
keyboard/mouse UI device type and game-specific mapping contexts. Their
presence alone does not establish which contexts mobile gameplay activates.
The bridge enters below action mapping, at the iOS platform layer. Unreal
and the game decide how to bind the resulting keys.

Addresses below are preferred VM addresses. In the inspected Mach-O, `__TEXT`
starts at `0x100000000` with file offset zero and `__DATA_CONST` starts at
`0x10b580000` with file offset `0xb580000`. The dylib adds the main image slide.

- The application constructor sets the vtable at `0x10b64cea8`, allocates
  0x2c0 bytes, calls `FIOSInputInterface` at `0x10148fd08` and stores the
  interface at application +0x98. The interface constructor identifies itself
  by name and installs vtable `0x10b64d150`.
- Objective-C metadata identifies `-[IOSViewController prefersPointerLocked]`
  at `0x101494b64`. Both paths through the optional log call end at
  `0x101494b98` with `mov w0, #1` followed by `ret`. PlayTools only suppresses
  this request when keymapping is enabled. At file offset `0x1494b98` the
  profile changes the return value to zero so UIKit leaves the cursor free
  at login. The AppKit bridge handles capture independently.
- The keyboard and mouse registration block attaches both existing devices
  and connection observers. The edit at file offset `0x148feb8` branches from
  VM `0x10148feb8` to `0x10148ffe4`. This skips both paths to avoid duplicate
  GameController events. It retains the shared block descriptor setup and
  subsequent controller observer. The profile records both instruction words.
- The application vtable slot at `0x10b64cec8` points to
  `PollGameDeviceState(void *app, float delta)` at `0x10148d890`. The bridge
  verifies the loaded pointer before replacing the slot in process. The
  original poll loads the interface at +0x98 and calls `0x10148db44`.
  The hook checks the interface vtable and message handler at +8, drains
  AppKit transitions on the polling thread, then calls the original poll.
- The OS keyboard block at `0x101490768` and button blocks beginning at
  `0x10149051c` enqueue two 32-bit words. The queue drain at `0x101490a18`
  calls `0x101490ad8` with the interface in x0 and event pointer in x1.
  The jump table maps down/up pairs 10/11 to key events, 1/2 to left,
  3/4 to right, 25/26 to middle and 50/70 and 51/71 to side buttons.
  The key cases pass the second word as both key and character code.
- The mouse block at `0x1014904fc` adds X and subtracts Y. AppKit's
  downward-positive Y already matches the stored direction. The scroll
  block at `0x101490754` adds the vertical axis. With +0x2bc set,
  `0x10148dd34` converts floats +0x2b0/+0x2b4 to integer raw motion, calls
  handler slot +0x80, sends float +0x2b8 to +0x68 and clears all three.

## Key registration

The engine's key handlers at `0x101662038` and `0x101663084` get the manager
at `0x1014729b0` and call `0x101473afc`. Lookup tries the virtual key map
first, then the character map at +0x50. Initialization at `0x101474018`
calls `0x10145a0a8` for printable characters and registers virtual keys
1000, 1001 and 1002 for Enter, Backspace and Escape. The bridge uses
physical US key positions, plus private virtual codes for Tab, modifiers,
navigation and F1–F12. Command shortcuts stay with macOS.

The additional keys follow the initializer at `0x101474168` and
`0x1014744ec`. The name constructor at `0x101185be8` takes destination,
UTF-16 name and mode 1. `0x1014730a8` resolves a 24-byte FKey consisting of
the 8-byte name and two shared-pointer words. `0x101478298` receives the map,
a pair of pointers to the uint32 code and FKey, and a null optional output.
It copies the key and retains its shared reference. The bridge keeps its
resolved keys for the process lifetime.

## Verification

A signed temporary copy launched, reached the game-thread poll and registered
30 additional keys. A diagnostic build passed synthetic W and Shift down/up,
middle-button down/up and relative motion through the event handler. The
dispatcher returned, capture engaged and released, and the background window
rejected input. Install, update and restore on a copy preserved entitlements
and recovered the exact original executable hash and valid signature.

The startup viewport requested mode 2 with no pawn and initially hid the
controller cursor. With the profile applied, UIKit reported no pointer
lock, the macOS cursor stayed visible and synthetic left down/up passed
through to the native window. Simulating the gameplay and menu requests
engaged and released capture. Option+M and Escape also passed this check.

**Half functional**. The user confirmed WASD movement, mouse capture and camera rotation.
The input hub and common widget edits alone left the touch joystick visible
and the tutorial still requested joystick input. Verify the desktop HUD,
tutorial prompts, combat bindings, menu release and scrolling in gameplay
before promoting the profile.
