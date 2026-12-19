# Porting to another build or game

All engines share one AppKit host, selected via `bridge.backend` in the profile:

- **ZZZ:** `unity-input-system-v1` (contract below)
- **[HSR](games/hsr.md#backend):** `unity-legacy-v1`
- **[Endfield](games/endfield.md):** `unity-input-system-v1` plus
  `legacy_input: true` and per-class static storage
- **[Silver Palace](games/silver-palace.md):** `unreal-ios-v1`

See the README for [installation](../README.md#apply-a-profile) and
[recovery](../README.md#backups-and-recovery). Each profile supports one
installation at a time. For compatible Unity updates, try
[automatic detection](signatures.md) before mapping a build manually.

## Profile format

Copy an existing JSON to a **new** filename/ID in `profiles/` (such as
`game-1.2.3-build2.json`) with verified addresses. Keep superseded profiles and
`*-test.json` variants in `profiles/archive/` with their existing IDs for
restoration and reproducibility; skip archived test variants during routine
ports and keep their backups under `.local/`. `patcher/profiles.py` validates
profiles using only the Python standard library.

| Field | Meaning |
| --- | --- |
| `schema_version` | Currently `1`; incompatible format changes need a new version. |
| `id` | Filename stem starting with a letter or digit (`A-Za-z0-9._-`). |
| `game`, `version`, `bundle_id`, `executable` | Display name and exact Info.plist identity (`CFBundleShortVersionString`, `CFBundleIdentifier`, `CFBundleExecutable`). |
| `architecture` | Currently only thin arm64 Catalyst. |
| `framework_binary` | For Unity, bundle-relative `Frameworks/<name>.framework/<name>`. |
| `original_sha256` | Full original framework or main executable SHA-256 before patching. |
| `patches` | List of named fixed-length edits to that binary (empty list allowed if none needed). |
| `bridge` | Selected backend, image identity, addresses, fields and layout settings. |
| `validation` | Physical keyboard/mouse and trackpad results, plus analysis-note path. Record failures and untested behavior explicitly. |

Each byte edit needs `name`, `reason`, `file_offset`, `expected` and
`replacement` (hex offsets; hex byte pairs without spaces). The loader rejects
unequal lengths, overlaps and unaligned arm64 edits. Before signing, only the
explicit instruction ranges and the bridge load command may change—the
installer checks the full original hash first, then every expected byte range.

See the [ZZZ 3.4.0 profile](../profiles/com.HoYoverse.Nap-3.4.0.json) for an
example. A matching function prologue alone cannot identify a patch site.

## Unity Input System contract

`bridge.backend = "unity-input-system-v1"` names this repository's verified ABI
contract, not compatibility across arbitrary Input System 1.x releases.

- `image_suffix` must match the selected framework path.
- Functions and slots use preferred Mach-O VM addresses (the bridge adds the
  image slide at runtime).
- `CameraStaticOffset` is a member offset within class static storage (see
  [Endfield](games/endfield.md#input-system-class-references-and-fields)).
- Generated `Profile.h` exposes each address as `Game<Name>` and each field as
  `GameField<Name>`. Never edit it directly. The bridge checks bundle ID/version
  before initialization, while the installer's framework hash check guards
  exact binary identity. Do not copy the dylib manually to an unverified build.

| `addresses` name | Existing bridge call contract / purpose |
| --- | --- |
| `Statics` | Address of a pointer to this build's managed static-storage region. |
| `NewString` | `void *(const char *, int)`; UTF-8 with explicit byte length. |
| `AddDevice` | `uintptr_t(void *, void *, void *)`; layout/name/variants strings. |
| `MouseMakeCurrent` | `void(uintptr_t)`; make the bridge Mouse current. |
| `NativeTime` | `double(void)`; input event clock. |
| `QueueInputEvent` | `void(void *)`; pointer to the packed StateEvent. |
| `ScreenWidth`, `ScreenHeight` | `int(void)`; Unity pixel dimensions. |
| `CursorLock`, `CursorVisible` | `int(void)` / `BOOL(void)`; capture state. |
| `EnableMouseProcessing` | `void(BOOL)`; ZZZ-specific initialization after Mouse creation. Use `"0x0"` only when verified unnecessary. |

Optional addresses default to `0x0` (disabled). `LegacyMousePresentSlot` is the
preferred VM address of the pointer-aligned **writable native callback
pointer** behind legacy `Input.mousePresent`. After device validation, the
bridge replaces that pointer once, returns true while ready, and calls the
saved original callback otherwise—without patching the method's executable
bytes. Recover the slot from its `BOOL(void)` getter as in the
[ZZZ analysis](games/zzz.md#confirmed-mouse-presence-fix).

Verify native calling conventions, hidden `MethodInfo` parameters, static vs.
instance methods and arm64 struct return rules against the new binary; a
matching managed name is insufficient. If a method does not fit a contract,
update the backend explicitly rather than forcing an incompatible address into
this table.

`bridge.static_storage` defaults to `flat`. With `il2cpp-types`:

- Replace `Statics` with `InputSystemType`, `KeyboardType` and `MouseType`
  (addresses of resolved IL2CPP class pointers—never unresolved metadata
  tokens).
- Add `fields.StaticFields` for the class's static-storage pointer;
  `StaticInputManager`, `StaticKeyboard` and `StaticMouse` then index each
  class's own static storage (zero offsets are valid for current
  Keyboard/Mouse).
- Verify class pointers and storage against both getters and live memory. The
  bridge waits for the manager and current Keyboard before creating devices.

| `fields` name | Offset relative to |
| --- | --- |
| `StaticInputManager`, `StaticKeyboard`, `StaticMouse` | Dereferenced `Statics` region or each class's static storage. |
| `DeviceID` | `InputDevice` object; signed 32-bit ID. |
| `StateBlock` | `InputControl` object; four `uint32` words: format, byte offset, bit offset, size in bits. |
| `MousePosition`, `MouseDelta`, `MouseScroll` | `Mouse` object; control pointers. |

Backend payload assumptions (verify on each new game):

- 24-byte `StateEvent` header (20-byte base event + 4-byte format).
- `MOUS` state beginning with the standard packed 30-byte
  position/delta/scroll/buttons prefix. `mouse_state_bytes` is the exact live
  payload size (49 in ZZZ), zero-filled up to a 64-byte bound. The bridge
  rejects a different live size or format.
- `KEYS` with a 14-byte Unity Key bitset (key enum/table and modifier mapping
  belong to this backend). Larger/different payloads, different static storage
  or engines without this Input System require code changes.

### Legacy supplement

Set `bridge.legacy_input: true` when a game reads both Input System and legacy
input. Supply the legacy callback addresses, frame counter and
`scroll_units_per_step`. Wait for the registry before installing hooks or
creating devices. Both backends must receive the same motion and scroll values
before the bridge clears them; check for duplicate clicks, key actions and
scrolling.

- `legacy_buttons` (default `true`): also feeds `KeyCode.Mouse0`–`Mouse4`
  (323–327), `anyKey` and `anyKeyDown`. Disable only after verifying the
  original callbacks cover all button readers.
- `native_menu_buttons`: routes uncaptured clicks and drags through the native
  UI while preserving captured gameplay input.
- `legacy_axes`: adds case-insensitive aliases for `x`, `y` and `scroll`.
  Verify each role against the game's InputManager asset; canonical names keep
  working and labels must be unique across roles.

## Unreal iOS

`unreal-ios-v1` supports monolithic executables (automatic Unity metadata
detection does not cover Unreal). Use an explicit test profile for new ports:

- Omit `framework_binary`, hash the complete installed executable and record
  its Mach-O UUID.
- Verify the poll slot and target, interface vtable, handler, native event
  pairs, key manager ABI and raw motion fields against the new build.
- Trace the engine slot, viewport, world and player controller on the poll
  thread. Verify cursor flag, pawn and mouse capture modes at login, in
  gameplay and in menus.
- Identify game-specific selectors driving desktop layouts and keyboard prompts
  separately from event delivery. Check original device registration paths
  before suppressing duplicate input. An Enhanced Input module alone does not
  establish ABI compatibility or active bindings.
- See [Silver Palace](games/silver-palace.md) for mapping and validation notes.

For the optional `mac-absolute-file-paths` adapter:

- Reproduce the failed absolute open and verify the converter layout against
  the Silver Palace notes.
- Confirm the inline `FString` copy has an equivalent native helper, and verify
  the comparison and both branch targets.
- Record `enabled`, file offset, both byte strings, and the `ios_prefix`,
  `mac_prefix`, `copy_string` and `starts_with` VM addresses. Use
  `patcher/unreal_paths.py` to generate and verify the edit.
- Test reads and writes for both prefixes, on-demand resources and relative
  paths.

## Analysis and validation workflow

1. Start from an unmodified decrypted app. Record bundle identity, executable,
   architecture, target binary SHA-256 and Mach-O segment mapping. Keep
   originals local.
2. Trace the platform input path and any PC input selector. Record expected
   instructions and fixed-length replacements using bounded disassembly;
   matching an obfuscated name or prologue is not sufficient evidence.
3. Recover every backend method and field from metadata, cross references,
   method signatures and native disassembly together. Check VM/file mappings
   (e.g., ZZZ's late data differs by `0x10000`).
4. Determine device layouts and initialization timing. Check null Mouse
   controls before enabling game-specific mouse processing, and document any
   game-specific hook.
5. Add the profile JSON and analysis notes, run `sh tests/run.sh`, build, and
   inspect the generated `Profile.h` against the notes. Synthetic tests check
   config, conversion and rollback—not native method addresses.
6. On an explicitly selected closed app, install with its exact profile. Verify
   signatures, configuration loading and device setup before entering gameplay.
   Test physical keyboard releases, modifiers, F-keys, mouse buttons/look,
   native capture and focus loss with PlayCover keymapping off. Preserve
   unrelated PlayTools display/window fixes; test both vanilla PlayCover and
   already patched PlayTools (the bridge restores the recognized PlayTools
   pointer-lock override at runtime).
7. Test physical wheels and precise trackpads separately in menus and gameplay.
   Verify momentum stops on finger lift and that gesture end, cancellation and
   focus loss clear fractional steps. Record physical results separately from
   synthetic tests in `validation` and the analysis notes.
8. Exercise restore and retain the original backup. Commit authored profiles,
   source and notes only—never game binaries, metadata dumps or account logs.
