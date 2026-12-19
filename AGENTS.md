# Contributor and automation guide

This repository contains exact-build input bridges and patch profiles for
selected Unity and Unreal Engine games running under PlayCover. Changes to
native addresses, object layouts or instruction bytes require evidence from the
target game build.

Before changing address-dependent behavior, review [README.md](README.md),
the [porting guide](docs/porting.md), the selected profile and the relevant
game analysis notes.

## Profile requirements

A game profile is complete only when both requirements are met:

1. The game plays like its PC version with native desktop keyboard and mouse
   input, including gameplay, camera controls and clickable menus.
2. The game uses its desktop UI, including the HUD, menus and input prompts.

Verify both in-game with PlayCover keymapping disabled. Record gaps in the
profile and game notes, and keep new profiles test-only until both work.

## Repository layout

- `profiles/*.json`: latest reviewed build for each game (exact binary hashes,
  byte edits, native addresses, object fields and validation status).
- `profiles/archive/`: older versioned profiles and `*-test.json` variants kept
  for explicit selection and restoration. Update only when targeting that build
  or fixing compatibility.
- `patcher/`: Python package containing:
  - `cli.py`, `installer.py`, `recovery.py`: CLI, staging/install/restore, and
    backup/state checks.
  - `profiles.py`: schema validation and `Profile.h` generation.
  - `signatures/`: signature resolution (`scan.py`, `metadata.py`, `slots.py`,
    `functions.py`, `__init__.py`). Generated profiles and resolution evidence
    stay under `.local/profiles/`.
  - `backups.py`, `bridge_registry.py`, `macho.py`: compressed reverse diffs,
    baseline/signature install state and Mach-O load-command editing.
  - `luau.py`, `luau_resolver.py`: HSR Luau graphics panel edits.
  - `manager.py`, `unreal_paths.py`, `zzz_plugin.py`: Patch Manager inventory,
    Unreal path-prefix edit builder and ZZZ plugin contract/binding generator.
- `signatures/*.json`: metadata discovery and native signature templates for
  automatic version detection.
- `src/host/`: shared Catalyst/AppKit window routing, text focus, capture,
  scroll conversion, event monitoring and Mach-O image identity.
- `src/unity/`: installed Unity bridge startup, Input System device setup,
  legacy callbacks, key mapping, pointer lock and event dispatch.
- `src/unreal/`: iOS platform input polling, keyboard registration and
  game-thread event delivery. See [Silver Palace](docs/games/silver-palace.md).
- `plugins/zzz/`: standalone PlayCover plugin startup, resolver and in-memory
  patching. Its resolver mirrors the ZZZ subset of `patcher/signatures/`;
  update both together.
- `patch.py`, `build.sh`: thin CLI shim and bridge/plugin build script.
- `manager/`: macOS Patch Manager Swift app and build script.
- `patches/`: optional PlayTools source patch and upstream license, separate
  from game profiles.
- `tests/`: `tests/python/` unit tests (shared `fixtures.py`), `tests/native/`
  C/Obj-C checks and `tests/run.sh`.

## Profile and binary invariants

1. Create a new profile for each new game binary. Automatic resolution must
   recover and verify its methods and fields before recording the exact new
   framework hash. Never reuse addresses or fields solely because bytes or a
   prologue look similar. Missing or ambiguous matches must stop resolution.
2. Keep build-specific addresses, field offsets and byte edits in JSON profiles.
   Record function mapping, calling conventions and disassembly evidence in the
   relevant game analysis doc.
3. Treat file offsets, preferred VM addresses and object/static offsets as
   distinct values. Use Mach-O segment mappings; do not assume they are
   interchangeable.
4. Every patch must record exact expected and replacement bytes of equal length.
   Reject overlapping or unaligned edits. Preserve all unpatched executable
   sections, entitlements, existing PlayTools load commands and executable
   permissions.
5. Keep installer hash checks, backup isolation, installed-file checks, rollback
   and signature verification intact. Do not overwrite an independently changed
   app. Never remove `.local/` as routine cleanup. Record original and planned
   file hashes before app writes; interrupted recovery may accept either
   recorded version, but must reject unknown files.
6. Test-only profiles require explicit selection and must remain excluded from
   automatic app matching.
7. Record every executable and signature change in the bridge registry, and
   restore only to the registered baseline. Changes made outside a registered
   install must stop the installer.
8. Do not commit proprietary binaries, metadata or disassembly dumps, runtime
   account logs, installation backups, build output, personal paths or
   credentials. Retain the license notice for the optional PlayTools patch.
9. The root MIT license covers original project files. Honor separate
   third-party license notices; do not relicense the PlayTools patch.

## Build and validation

Run the relevant checks after implementation changes:

~~~sh
sh tests/run.sh
python3 patch.py build --profile <profile-id>
~~~

Builds use warnings as errors and verify the generated bridge layout. Native
window/view checks require WindowServer access and are skipped in headless
environments. Installer tests use synthetic app bundles and mocked signing; they
do not validate installation into a real game.

For a new profile, verify the original target binary hash and every expected
byte range, inspect the generated header and complete the staged runtime checks
in the [porting guide](docs/porting.md). Record hardware outcomes separately
from synthetic event results. Nonzero input state alone does not prove gameplay
behavior.

Close the target game before installation, update or restoration. Do not run
overlapping installer operations or leave disassembly jobs running. Keep
disassembly bounded to relevant address ranges.

## Game profiles

See the [supported builds table](README.md#supported-builds) for current
profiles and validation status. Build-specific evidence lives in
[ZZZ](docs/games/zzz.md), [HSR](docs/games/hsr.md),
[Endfield](docs/games/endfield.md) and
[Silver Palace](docs/games/silver-palace.md).
