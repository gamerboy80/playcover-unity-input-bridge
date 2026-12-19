# Porting to another build or game

The engines share one AppKit host. The profile selects the game-facing
backend with `bridge.backend`. ZZZ uses the Input System contract below.
[HSR](games/hsr.md#backend) uses `unity-legacy-v1`. [Endfield](games/endfield.md)
combines both and uses per-class static storage.

See the README for [installation](../README.md#apply-a-profile) and
[recovery](../README.md#backups-and-recovery). Each profile supports one
installation at a time. For compatible updates, try [automatic detection](signatures.md)
before mapping a build manually.

## Unreal iOS

The `unreal-ios-v1` backend supports a monolithic executable. Omit
`framework_binary`, hash the complete installed executable and record its
UUID. Verify the poll slot and target, interface vtable, handler, native
event pairs, key manager ABI and raw motion fields against the new build.
Trace the engine slot, viewport, world and player controller on the poll
thread. Verify the cursor flag, pawn and mouse capture modes at login, in
gameplay and in menus. Identify which game-specific selectors drive the
desktop layout and keyboard prompts separately from event delivery.
See [Silver Palace](games/silver-palace.md) for the mapping and validation
steps. Check the original device registration paths before suppressing
duplicate input. An Enhanced Input module alone cannot establish ABI
compatibility or active game bindings. Use an explicit test profile for
new ports. Automatic Unity metadata detection does not cover Unreal.

For the optional `mac-absolute-file-paths` adapter, reproduce the failed
absolute open and verify the converter layout against the Silver Palace
notes. Confirm the inline FString copy has an equivalent native helper,
and verify the comparison and both branch targets. Record `enabled`,
the edit's file offset, both byte strings and the `ios_prefix`, `mac_prefix`,
`copy_string` and `starts_with` VM addresses. Use `src/unreal/paths.py`
to generate and verify the edit. Test reads and writes for both prefixes,
on-demand resources and relative paths.

## Profile format

Copy the existing JSON to a **new** filename/ID in `profiles/`, such as
`game-1.2.3-build2.json`. Use verified addresses. Keep superseded profiles and
`*-test.json` variants in `profiles/archive/` with their existing IDs for
restoration and reproducibility. Skip archived test variants during routine
ports. Keep their backups under `.local/`.
`profiles.py` validates the data using the Python standard library.

| Field | Meaning |
| --- | --- |
| `schema_version` | Currently `1`; incompatible format changes need a new version. |
| `id` | Filename stem starting with a letter or digit. ASCII letters, digits, dots, underscores and hyphens are allowed. |
| `game`, `version`, `bundle_id`, `executable` | Display name and exact Info.plist identity (`CFBundleShortVersionString`, `CFBundleIdentifier`, `CFBundleExecutable`). |
| `architecture` | Currently only thin arm64 Catalyst is supported. |
| `framework_binary` | For Unity, bundle-relative `Frameworks/<name>.framework/<name>`. |
| `original_sha256` | Full original framework or main executable hash before patching. |
| `patches` | List of named fixed-length edits to that binary. An empty list is allowed if no byte edits are needed. |
| `bridge` | The selected backend, its image identity, addresses, fields and layout settings. |
| `validation` | Physical keyboard/mouse and trackpad results, plus analysis-note location. Record failures and untested behavior explicitly. |

Each byte edit has `name`, `reason`, `file_offset`, `expected`, and `replacement`.
Offsets are hexadecimal strings; bytes are hexadecimal pairs without spaces.
The loader rejects unequal lengths, overlaps and unaligned arm64 edits. The
installer first verifies the whole original hash, then every expected byte range.
Before signing, only the explicit instruction ranges and the bridge load command may change.

See the [ZZZ profile](../profiles/com.HoYoverse.Nap-3.4.0.json) for an example.
A matching function prologue alone cannot identify a patch site.

## Unity Input System contract

`bridge.backend = "unity-input-system-v1"` names this repository's verified ABI
contract; it is not a claim that every Input System 1.x release is interchangeable.
`image_suffix` must match the selected framework path. Use preferred Mach-O VM
addresses for functions and slots. The bridge adds the image slide at runtime.
`CameraStaticOffset` is a member offset within the class static storage, as
shown in [Endfield](games/endfield.md#input-system-class-references-and-fields).

The generated `Profile.h` exposes each address as `Game<Name>` and each field as
`GameField<Name>`. Never edit that generated file. Its constants are compiled
into the bridge for exactly one profile. The bridge checks bundle ID/version
before initialization; the installer's framework hash check is the stronger
binary-identity guard. Do not copy the dylib manually to an unverified build.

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
| `EnableMouseProcessing` | `void(BOOL)`; ZZZ-specific initialization after Mouse creation. Use `"0x0"` only when verified unnecessary for a port. |

Optional addresses default to `0x0` (disabled). `LegacyMousePresentSlot` is the
preferred VM address of the **writable native callback pointer** behind legacy
`Input.mousePresent`; it must be pointer-aligned. The bridge replaces that pointer
once after device validation, returns true while ready, and calls the saved
original callback otherwise. It does not patch the method's executable bytes.
Recover the slot from its `BOOL(void)` getter as in the
[ZZZ analysis](games/zzz.md#confirmed-mouse-presence-fix).

These are the casts used by the existing code. Verify native calling conventions,
hidden MethodInfo parameters, static versus instance methods, and arm64 struct
return rules against the new binary; a matching managed method name is insufficient.
If a game's method does not fit a contract, implement the required backend change
explicitly rather than putting an incompatible address in this table.

`bridge.static_storage` defaults to `flat`. With `il2cpp-types`, replace the
`Statics` address with `InputSystemType`, `KeyboardType` and `MouseType`: addresses
of resolved IL2CPP class pointers. Add `fields.StaticFields` for the class's
static-storage pointer; `StaticInputManager`, `StaticKeyboard` and `StaticMouse`
then index their respective static-storage objects. Zero offsets for the current
Keyboard/Mouse are valid in this layout. Verify class pointers and storage
against both getters and live memory; never use unresolved metadata tokens as
class pointers. The bridge waits for the manager and current Keyboard before
creating devices.

| `fields` name | Offset relative to |
| --- | --- |
| `StaticInputManager`, `StaticKeyboard`, `StaticMouse` | The dereferenced `Statics` region or each class’s static storage. |
| `DeviceID` | InputDevice object; signed 32-bit ID. |
| `StateBlock` | InputControl object; four uint32 words: format, byte offset, bit offset, size in bits. |
| `MousePosition`, `MouseDelta`, `MouseScroll` | Mouse object; control pointers. |

The shared backend assumes a 24-byte StateEvent header (20-byte base event plus
four-byte format), `MOUS` state beginning with the standard packed 30-byte
position/delta/scroll/buttons prefix, and `KEYS` with a 14-byte Unity Key bitset.
The key enum/table and modifier mapping are part of this backend. Verify these
on a new game too. `mouse_state_bytes` is the exact live payload size (49 in the
examined ZZZ build); extension bytes are zero-filled, up to a 64-byte bound. The
bridge rejects a different live size/format. Larger or different payload layouts,
different static storage, or an engine without this Input System require code.

### Legacy supplement

Set `bridge.legacy_input` to `true` when the game reads both APIs. Supply the
legacy callback addresses, frame counter and `scroll_units_per_step`. Wait
for the registry before installing hooks or creating devices. Both backends
must receive the same motion and scroll values before the bridge clears them.
Check for duplicate clicks, key actions and scrolling.

- `legacy_buttons` defaults to true. Injected buttons also feed the key
  getters for `KeyCode.Mouse0` through `Mouse4` (323–327), `anyKey` and
  `anyKeyDown`. Disable injection only after verifying that the original
  callbacks cover all button readers.
- `native_menu_buttons` routes uncaptured clicks and drags through the native
  UI while preserving captured gameplay input.
- `legacy_axes` adds case-insensitive aliases for `x`, `y` and `scroll`.
  Verify each role against the game's InputManager asset. Canonical names
  still work and labels must be unique across roles.

## Analysis and validation workflow

1. Start from an unmodified decrypted app. Record its bundle identity, executable,
   architecture, target binary SHA-256 and Mach-O segment mapping. Keep originals local.
2. Trace the platform input path and any PC input selector. Verify its behavior.
   Record expected instructions and fixed-length replacement. Use bounded
   disassembly; matching an obfuscated name or prologue is not sufficient evidence.
3. Recover every backend method and field in the table. Use metadata, cross
   references, method signatures and native disassembly together. Pay attention to
   VM/file mapping: this ZZZ framework's late data differs by `0x10000`.
4. Determine device layouts and initialization timing. Check null Mouse controls
   before enabling game-specific mouse processing. Document any game-specific hook.
5. Add the JSON and analysis notes; run the tests and build. Inspect the generated
   header against the analysis notes. Synthetic tests validate config, conversion and
   rollback; they cannot prove native method addresses are correct.
6. On an explicitly selected closed app, install with its exact profile. Verify
   signatures, configuration loading and device setup before entering gameplay.
   Check physical keyboard releases, modifiers, F-keys, mouse buttons/look, native
   capture and focus loss with PlayCover keymapping off. Preserve unrelated PlayTools
   display/window fixes. The bridge restores the recognized PlayTools pointer-lock
   override at runtime; check vanilla PlayCover as well as already patched PlayTools.
7. Test physical wheels and precise trackpads separately, in menus and gameplay.
   Check that momentum stops on finger lift and that gesture end, cancellation
   and focus loss clear fractional steps. Record physical results separately
   from synthetic tests in `validation` and the analysis notes.
8. Exercise restore and retain the original backup. Commit authored profiles,
   source and notes only; never game binaries, metadata dumps or account logs.
