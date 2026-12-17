# Honkai: Star Rail

## 4.7.0

`hsr` and `hsr-test` select 4.7.0. Both profiles were reconstructed from the
local framework (SHA-256
`43fced3fe4baeac769ce981ec09d49bdb02555c9ca5a1746160cae7d3e67e114`).
The legacy input backend and 120-unit gameplay scroll scale carry over from
4.6.0. Physical gameplay and settings verification are pending.

The resolver found `AppUtils.get_IsPCLayout` at `0x111195c` and
`UIUtils.get_IsPCMode` at `0x2543abc` by managed name. Each cursor patch
matches a branch that tests the return of `AppUtils.get_IsMobilePlatform`
at `0x1110d44`. `get_UseCursorMode` branches directly to the existing cursor
state read. `InControlInputModule.Process` calls `ProcessTouchEvents` at
`0xc9d1424`. The replacement calls the short `ProcessMouseEvent` wrapper at
`0xc9d2ffc`, which supplies its own argument and tail calls the other overload.
The UI and Unity scroll return PCs are `0xf1bcb78` and `0xf16d008`.

The test profile writes PC enum 3 at `0x1111178`. The native mobile
predicate comparison at `0x1110da0` tests against enum 1 after the enum 2
branch, so it excludes PC. Both profiles apply the same menu input edits.

The 4.7.0 graphics panel builds its rows in Luau. Outside the Unity editor,
the non-PlayStation display-mode row selects `ResolutionQuality` for mobile
and `PCResolution` otherwise. A separate branch calls `G.Utils.is_pc_mode()`
and inserts `RenderingPrecision` (numeric render scale) when true. The
regular profile forces the underlying `UIUtils.get_IsPCMode` getter while
preserving `AppUtils.get_IsMobilePlatform`, so the original panel inserts both the mobile
quality row and numeric scale. The latter branch does not call the PC layout
getter. VSync has its own guard requiring a non-mobile PC or PlayStation.
The test profile changes the platform enum itself, which also affects which
display-mode row the panel selects.

The 4.7.0 managed method table maps `Input.GetKeyInt` to `0xf16cc9c`
and the two `Input.GetKey` overloads to `0xf16ce64` and `0xf16ce74`.
Each wrapper loads a callback and branches to it with x0 intact. The first
overload and `GetKeyInt` both load slot `0x1664cc68`. The other overload
loads a different slot. The same check distinguishes the down and up overloads.
The position and scroll callbacks belong to `get_mousePosition_Injected` and
`get_mouseScrollDelta_Injected`, which pass the output pointer in x0. The
separate `get_mouseScrollDelta` value-returning wrapper contains the BLR used
for UI scroll normalization.

The overload at `0xf1bca0c` contains the UI scroll call. The overload at
`0xf1bc9a0` has no matching site. The metadata accessor signatures use
the string decoder's key increment, the 70-byte type stride, the method
index arithmetic and the indexed pointer-table load. These instructions
locate the tables independently of the functions' stack frames.

## 4.6.0

Profile: `com.HoYoverse.hkrpgoversea-4.6.0`; bundle:
`com.HoYoverse.hkrpgoversea`; executable: `hkrpg`.

This experimental profile uses the legacy Unity/InControl input backend.
Physical validation confirmed keyboard movement, native mouse capture, mouse
look, camera zoom, menu cursor visibility and normalized menu scrolling. Broader
button coverage and other settings screens remain unverified.

```sh
python3 patch.py install --profile hsr
python3 patch.py status --profile hsr
python3 patch.py update --profile hsr
python3 patch.py restore --profile hsr
```

Builds and backups are separate from ZZZ under the canonical profile ID.
Existing `.local/hsr/` backups are reused without moving them. `--app` can auto-select this exact build.
Disable PlayCover keymapping. The shared bridge now restores the recognized
PlayTools pointer-lock override at runtime; physical validation on vanilla
PlayCover is pending.

## Analysis

Original framework SHA-256:
`29c5e8960e90bdd1f877f2b3e040deb965506325c922e826c80fee5840115dcd`.
Examined global metadata SHA-256:
`6ea5b6f3e444fd530c2d76ae89cae81d75a3eb80bcb4ab69cfee8ced2570e3cf`.
Startup metadata SHA-256:
`bc2ddd0ce7e9db6790a48e5d5e201094f31aef5c9d0070fae862e9431994b298`.

This metadata has an MHY header, body at `+0x208`, 70-byte type rows and 26-byte
method rows. Loader `0xea31894` and string decoder `0xea32848` were traced to
recover names and associate methods with native table `0x14b2c9f0`. 139 image
names were recovered, including InControl; ZZZ's Unity Input System assembly
was absent. InControl's Unity keyboard/mouse providers use legacy input here.

Two predicates return true: `AppUtils.IsPCLayout` at `0xf2bde8` and
`UIUtils.IsPCMode` at `0x226c378`. The profile records exact original bytes and
the replacement `mov w0,#1; ret`. These text VM addresses equal file offsets.
OS/network identity predicates are not changed. Other builds require new analysis.

## Backend

`unity-legacy-v1` shares AppKit monitoring, capture/focus fixes, key mapping and
trackpad conversion with ZZZ. `src/LegacyBackend.h` supplies game-facing input.
The first attempt called `Input.SetKey(KeyCode,bool)` at `0xe89c394`, but
physical keyboard input failed. The revised backend hooks GetKey/GetKeyDown/
GetKeyUp and anyKey/anyKeyDown callbacks directly. Shared Unity Key indices map
to legacy UnityEngine.KeyCode values; held state persists and pending edges are
published once per Unity frame, with original callbacks preserved as fallback.
Disassembly of InControl.UnityKeyboardProvider.GetKeyIsPressed confirms it
reads the GetKey callback via `0xe89c364`. Runtime counters confirm repeated
keyboard, mouse, scroll and axis reads with all 12 hooks intact. This proves
the callback path is active, not that physical gameplay input works.

Three additional instruction edits bypass only the mobile checks within
MouseInputController.ShowCursor (`0x1b04180`), HideCursor (`0x1b04248`), and
UseCursorMode (`0x1b04520`). The original methods otherwise retain their normal
PC cursor state and gamepad/forced-cursor logic. Global platform identity stays
unchanged. Physical validation confirmed capture with these edits installed.
Camera motion required case-insensitive matching of the actual `mouse x` and
`mouse y` axis labels; subsequent gameplay checks confirmed mouse look.

Mouse getters tail-call writable callback slots relative to VM `0x15a4f270`:

| Offset | Native signature / purpose |
| --- | --- |
| `+0xd40`, `+0xd68`, `+0xd50` | `BOOL(int)`; key held/down/up |
| `+0xdd8`, `+0xde0` | `BOOL(void)`; any key held/down |
| `+0xd78`, `+0xd80` | `float(IL2CppString *)`; GetAxis/GetAxisRaw |
| `+0xda0`, `+0xda8`, `+0xdb0` | `BOOL(int)`; mouse held/down/up |
| `+0xeb8` | `void(float[3])`; mouse position |
| `+0xec0` | `void(float[2])`; scroll |
| `+0xe20` | `BOOL(void)`; mouse present |

Apply the dyld slide to VM addresses. `Time.frameCount` at `0xe8732f4` defines
frame boundaries. Pending edges/deltas are published on the next frame's first
poll and remain stable across repeated reads. Unknown axes and native buttons
preserve original callbacks; position preserves the original until host input
arrives. Mouse X/Y currently use a provisional 0.05 scale, requiring calibration.

Tests exercise key translation/releases, per-frame button/scroll state, callback
installation and native fallback. Both backends build with warnings as errors.
Initialization and synthetic tests do not establish physical gameplay success.

The bridge log records one-time setup events and failures only. No key
identities, text or pointer coordinates are logged.

HSR's MouseBindingSource static constructor (`0xc1d1bf0`) initializes four scales
at static storage `0x15a58cc0 + 0x56b0` to 0.05. Its scroll binding reads the
provider's scroll value and applies that scale (`0xc1d1548` onward). Returning
one unit per notch reduced a step to 0.05; the revised profile explicitly supplies
120 units per notch through `bridge.scroll_units_per_step`. Runtime counters
already confirmed nonzero legacy scroll reads, so this change targets the
binding's magnitude rather than host event delivery. Camera zoom worked with this
scale in physical testing. Menu scrolling works after the UI redirect below; its
initial rate was too fast and was normalized afterward.

Menu cursor paths also contain mobile early returns in ForceShowCursor
(`0x1b03e8c`) and ForceShowCursorBySDKUI (`0x1b03fb4`). Their scoped profile edits
allow the original menu cursor state and unlock calls to run. The host balances
its own AppKit hide claims before a visibility refresh and on release, preventing
repeated captured-cursor refreshes from leaving the pointer hidden in menus.

InControlInputModule.Process (`0xc1c32c0`) dispatches navigation/custom processors
and ends with only ProcessTouchEvents, guarded by its touch-enable byte at +0x6f.
No call to its existing ProcessMouseEvent appears in that method. The UI profile
redirects the BL at `0xc1c33a0` to ProcessMouseEvent (`0xc1c4e98`) and removes the
touch-only guard branch at `0xc1c3398`. Navigation and active-module selection are
preserved. ProcessMouseEvent uses PointerInputModule.GetMousePointerEventData,
which reads position and scroll through BaseInput's virtual getters and raycasts
the UI. Locked cursors retain Unity's offscreen pointer behavior. This is scoped
to menu input; global mobile platform identity remains unchanged.

Physical testing confirmed menu scrolling after the redirect. PointerInputModule
expects notches, while gameplay uses 120 wheel units.
`bridge.addresses.UIScrollReturn`
records the preferred return PC `0xe8ed8f0` after the UI's virtual scroll-getter
call at `0xe8ed8ec`. BaseInput.get_mouseScrollDelta tail-branches to Unity's wrapper, but the wrapper
itself calls the native callback with BLR and saves x29/x30. The initial correction
incorrectly checked the immediate return PC and did not normalize menu reads.
Runtime diagnostics verified that immediate PC is `0xe89c508`, now recorded as
`ScrollWrapperReturn`. Only when that exact wrapper is present does the callback
read its parent return PC to identify the UI callsite. The legacy callback
normalizes only that caller by `scroll_units_per_step`; gameplay retains its
confirmed zoom scale. Synthetic tests verify both callers can read the same
frame without consuming or rescaling each other's state. Runtime startup now logs that the UI caller was verified and normalization
is active. Physical testing on 2026-11-01 confirmed reasonable menu speed and
working camera zoom.

## PC platform and graphics menu

The 4.6.0 test profile maps the iOS/macOS branch to app platform enum `3`
at `0xf2b5a4`. `AppUtils.IsWindowsPlatform` recognizes enum `3`, and the
native `AppUtils.IsMobilePlatform` comparisons accept enums `1` and `2`.
A prior 4.6.0 run with this platform selection showed only Resolution and
Graphics Quality. The test profile also clears the touch-only guard and
redirects `InControlInputModule.Process` to its existing `ProcessMouseEvent`
path for pointer and scroll handling. The PC graphics menu and mouse routing
still need to be tested together. The profile requires explicit selection.

## Automatic signature resolution

The contract `signatures/com.HoYoverse.hkrpgoversea.json` resolves both regular
and PC/settings profiles from managed names (4.7.0 and later). It decodes
writable callback slots and verifies the return sites for UI scroll
normalization. Archived 4.6.0 keeps its exact profile.

Run `python3 patch.py resolve --profile hsr --app APP` to save an exact-build
profile without modifying the app. Use `hsr-test` for the experimental variant.
Resolution reproduces both sets of address and patch tables. New builds still
need physical validation.
See [automatic detection](../signatures.md) for limits and fixture checks.

## Graphics panel patch

Both 4.7.0 profiles skip the numeric scale row in
`GraphicsPanel._init_data_list`. At word 197, an unconditional jump to word
219 replaces the PC-mode conditional jump. The test profile also replaces the
conditional at word 103 with a NOP so its PC platform enum still gets the
mobile resolution-quality row. Other rows retain their original conditions.

Apply and update read the active LuaV manifest named by the SRMI index in
each resource directory. In both 4.7.0 manifests the graphics panel is module
`0xfccc5f9b7b511fbe`. The manifest supplies its content-addressed pack,
offset and length. The resolver verifies the pack, decodes the panel's Luau v4
function and import constants, and checks both branch destinations, the named
resolution alternatives, and the numeric row's title and list insertion. The
bundled panel has stripped debug names. Its imports and row construction
provide the same checks as the downloaded panel.

For a new app build, native profile resolution also resolves the bundled menu
and checks the current download when present. For a resource-only refresh, run
the normal patcher update. It discovers the active pack even when older packs
and manifests remain cached. Installation state records each edited pack's
original and patched SHA-256 and exact word edits so restore can reverse
surviving copies. Unknown layouts, ambiguous matches and content mismatches
stop staging. Appearance and persistence through the game's resource check
still need runtime verification.
