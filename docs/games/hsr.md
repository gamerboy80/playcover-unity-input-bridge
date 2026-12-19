# Honkai: Star Rail

## 4.7.0

- **Profiles:** [`hsr`](../../profiles/com.HoYoverse.hkrpgoversea-4.7.0.json)
  (regular) and [`hsr-test`](../../profiles/archive/com.HoYoverse.hkrpgoversea-4.7.0-platform-pc-settings-test.json) (archived)
- **Original framework SHA-256:**
  `43fced3fe4baeac769ce981ec09d49bdb02555c9ca5a1746160cae7d3e67e114`
- **Backend / status:** legacy input backend and 120-unit gameplay scroll scale
  carried over from 4.6.0. The user reports that regular 4.7.0 is tested and
  working.

Key resolved addresses (see the [HSR contract](../signatures.md#hsr-contract)
for automatic detection):

| Symbol / site | Preferred VM address | Notes |
| --- | --- | --- |
| `AppUtils.get_IsPCLayout` | `0x111195c` | Found by managed name. |
| `UIUtils.get_IsPCMode` | `0x2543abc` | Forced in regular profile while keeping `get_IsMobilePlatform`. |
| `AppUtils.get_IsMobilePlatform` | `0x1110d44` | Cursor patches match branches testing its return. |
| PC enum patch (`hsr-test`) | `0x1111178` | Writes enum `3`; mobile check at `0x1110da0` tests `1` after the enum `2` branch. |
| `InControlInputModule.Process` call | `0xc9d1424` | Replaced `ProcessTouchEvents` call with `ProcessMouseEvent` wrapper (`0xc9d2ffc`). |
| UI / Unity scroll return PCs | `0xf1bcb78` / `0xf16d008` | Used for UI scroll normalization. |
| `GetMousePointerEventData` overloads | `0xf1bca0c` / `0xf1bc9a0` | `0xf1bca0c` holds the UI scroll call; `0xf1bc9a0` has no matching site. |

`get_UseCursorMode` branches directly to the existing cursor state read. Both
profiles apply the same menu input edits.

In the managed method table, `Input.GetKeyInt` maps to `0xf16cc9c` and the two
`Input.GetKey` overloads to `0xf16ce64` and `0xf16ce74`. Each wrapper loads a
callback and branches with `x0` intact; the first overload and `GetKeyInt`
share slot `0x1664cc68`, while the second loads a different slot. The same
check distinguishes the down and up overloads. `get_mousePosition_Injected` and
`get_mouseScrollDelta_Injected` pass the output pointer in `x0`; the
value-returning `get_mouseScrollDelta` wrapper contains the `BLR` used for UI
scroll normalization. Metadata accessor signatures match the string decoder's
key increment, 70-byte type stride, method-index arithmetic and indexed
pointer-table load independently of stack frames.

### Graphics panel patch

In 4.7.0, `GraphicsPanel._init_data_list` builds its rows in Luau:

- Outside the Unity editor, the non-PlayStation display-mode row selects
  `ResolutionQuality` for mobile and `PCResolution` otherwise.
- A separate `G.Utils.is_pc_mode()` branch inserts `RenderingPrecision`
  (numeric render scale). The regular profile forces `UIUtils.get_IsPCMode`
  while preserving `AppUtils.get_IsMobilePlatform`, so the panel would insert
  both mobile quality and numeric scale; VSync has its own guard requiring
  non-mobile PC or PlayStation. `hsr-test` changes the platform enum itself,
  which also alters the display-mode row.
- Both profiles skip numeric scale by replacing the conditional jump at word
  197 with an unconditional jump to word 219. `hsr-test` also NOPs the
  conditional at word 103 so its PC enum still gets the mobile
  resolution-quality row. Other rows keep their original conditions.

Apply and update read the active `LuaV` manifest named by the `SRMI` index in
each resource directory (module `0xfccc5f9b7b511fbe` in both 4.7.0 manifests)
to find its content-addressed pack, offset and length. The resolver verifies
the pack, decodes the Luau v4 function and import constants, and checks both
branch destinations, the named resolution alternatives, and the numeric row's
title and list insertion (the bundled panel strips debug names, so imports and
row construction supply the same checks).

For a new app build, native profile resolution resolves the bundled menu and
checks the current download if present; for a resource-only refresh, run
`update` (which finds the active pack even when older packs and manifests stay
cached). Install state records each edited pack's original and patched SHA-256
and exact word edits for restore. Unknown layouts, ambiguous matches and
mismatches stop staging. Appearance and persistence through the game's resource
check still need runtime verification.

## 4.6.0 (archived)

- **Profile:** [`com.HoYoverse.hkrpgoversea-4.6.0`](../../profiles/archive/com.HoYoverse.hkrpgoversea-4.6.0.json)
  (bundle `com.HoYoverse.hkrpgoversea`, executable `hkrpg`)
- **Validation:** physical checks confirmed keyboard movement, native mouse
  capture, mouse look, camera zoom, menu cursor visibility and normalized menu
  scrolling. Broader button coverage and other settings screens remain
  unverified.

### Analysis

- Original framework SHA-256:
  `29c5e8960e90bdd1f877f2b3e040deb965506325c922e826c80fee5840115dcd`
- Examined global metadata SHA-256:
  `6ea5b6f3e444fd530c2d76ae89cae81d75a3eb80bcb4ab69cfee8ced2570e3cf`
- Startup metadata SHA-256:
  `bc2ddd0ce7e9db6790a48e5d5e201094f31aef5c9d0070fae862e9431994b298`

Metadata uses an `MHY` header, body at `+0x208`, 70-byte type rows and 26-byte
method rows. Loader `0xea31894` and string decoder `0xea32848` recovered 139
image names and linked methods to native table `0x14b2c9f0`. ZZZ's Input System
assembly is absent; InControl's Unity keyboard/mouse providers use legacy input.

`AppUtils.IsPCLayout` (`0xf2bde8`) and `UIUtils.IsPCMode` (`0x226c378`) are
replaced with `mov w0,#1; ret` (exact bytes in the profile; text VM addresses
equal file offsets). OS/network identity predicates stay unchanged.

### Backend

`unity-legacy-v1` shares AppKit monitoring, capture/focus fixes, key mapping
and trackpad conversion with ZZZ;
[src/unity/LegacyBackend.h](../../src/unity/LegacyBackend.h) supplies
game-facing input. `InControl.UnityKeyboardProvider.GetKeyIsPressed` reads the
`GetKey` callback via `0xe89c364`. The bridge maps Unity `Key` indices to
legacy `UnityEngine.KeyCode` values and hooks `GetKey`, `GetKeyDown`, `GetKeyUp`,
`anyKey` and `anyKeyDown`, keeping originals as fallbacks.

Three scoped edits bypass only the mobile checks inside
`MouseInputController.ShowCursor` (`0x1b04180`), `HideCursor` (`0x1b04248`) and
`UseCursorMode` (`0x1b04520`), preserving PC cursor state, gamepad/forced-cursor
logic and global platform identity. Camera motion required case-insensitive
matching of `mouse x` and `mouse y` axis labels (confirmed in gameplay).

Mouse getters tail-call writable callback slots relative to VM `0x15a4f270`
(add dyld slide at runtime):

| Offset | Native signature / purpose |
| --- | --- |
| `+0xd40`, `+0xd68`, `+0xd50` | `BOOL(int)`; key held/down/up |
| `+0xdd8`, `+0xde0` | `BOOL(void)`; any key held/down |
| `+0xd78`, `+0xd80` | `float(IL2CppString *)`; GetAxis/GetAxisRaw |
| `+0xda0`, `+0xda8`, `+0xdb0` | `BOOL(int)`; mouse held/down/up |
| `+0xeb8` | `void(float[3])`; mouse position |
| `+0xec0` | `void(float[2])`; scroll |
| `+0xe20` | `BOOL(void)`; mouse present |

- **Frame timing & fallbacks:** `Time.frameCount` (`0xe8732f4`) defines frame
  boundaries; pending edges/deltas publish on the next frame's first poll and
  stay stable across repeated reads. Unknown axes and native buttons preserve
  original callbacks; position preserves the original until host input arrives.
  Mouse X/Y use a provisional `0.05` scale requiring calibration.
- **Scroll scale:** `MouseBindingSource`'s static constructor (`0xc1d1bf0`)
  initializes four scales at `0x15a58cc0 + 0x56b0` to `0.05`; its scroll
  binding applies that scale (`0xc1d1548` onward), reducing 1 unit per notch
  to `0.05`. The profile sets `bridge.scroll_units_per_step` to 120 for camera
  zoom.
- **Menu cursor:** scoped edits clear mobile early returns in `ForceShowCursor`
  (`0x1b03e8c`) and `ForceShowCursorBySDKUI` (`0x1b03fb4`). The host balances
  its AppKit hide claims before visibility refreshes and on release so repeated
  captured refreshes do not leave the pointer hidden in menus.
- **Menu pointer routing:** `InControlInputModule.Process` (`0xc1c32c0`) ends
  with `ProcessTouchEvents` guarded by its touch-enable byte (`+0x6f`) and never
  calls `ProcessMouseEvent`. The profile clears the guard (`0xc1c3398`) and
  redirects the `BL` at `0xc1c33a0` to `ProcessMouseEvent` (`0xc1c4e98`),
  preserving navigation and active-module selection. Locked cursors keep
  Unity's offscreen pointer behavior.
- **UI scroll normalization:** `PointerInputModule` expects notches; its
  virtual scroll call (`0xe8ed8ec`) returns to `UIScrollReturn` (`0xe8ed8f0`).
  Only when the immediate return PC matches `ScrollWrapperReturn` (`0xe89c508`)
  does the bridge check the parent PC, dividing UI reads by
  `scroll_units_per_step` while leaving gameplay reads in the same frame intact.
  Physical testing confirmed menu speed and zoom.

### PC platform and graphics menu

The 4.6.0 test profile maps the iOS/macOS branch to app platform enum `3` at
`0xf2b5a4` (`AppUtils.IsWindowsPlatform` recognizes `3`; `IsMobilePlatform`
accepts `1` and `2`). A prior run showed only Resolution and Graphics Quality;
it also applies the `InControlInputModule.Process` edits. The PC graphics menu
and mouse routing still need testing together. Requires explicit selection.
