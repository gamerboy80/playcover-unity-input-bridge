# Automatic version detection

[Profile selection](../README.md#apply-a-profile) uses an exact reviewed
profile when available. For new Unity versions, the resolver reads the game's
contract from [signatures/](../signatures/). The checks below describe ZZZ;
[Endfield](#endfield-contract) and [HSR](#hsr-contract) use different metadata
layouts and callback rules.

## Checks

1. Verify bundle ID, executable, thin ARM64 image, encryption status, Mach-O
   segments and function boundaries. When resolving an already patched build,
   read its verified original backup.
2. Locate the metadata string pool via the `mscorlib` name sequence. Infer type
   and method strides and columns from token sequences, `<Module>`/`Locale`
   type records and `.ctor`/`GetText` method records. Read each name through
   the candidate record's string index so names can move in the pool. Check
   module namespaces across assemblies to reject columns from adjacent rows;
   the parameter count uses a single byte, independent of the tag byte in 3.4.0.
3. Resolve methods by namespace, class, name and parameter count. Locate the
   native module registration (checking references to every copy of a repeated
   DLL name). Verify candidate pointer tables with independent registration
   anchors and ensure all required tokens reach executable function entries.
   Accept only one set of addresses.
4. Mask relocation operands in ARM64 signatures while preserving opcodes and
   register relationships. Independent C++ functions require a unique match in
   executable code. Validate required callback ABIs and instructions after
   resolving managed identities; failures report that the method was found but
   its implementation changed.
5. Decode field offsets from named getters and static-storage references,
   checking instruction forms, register chains, alignment and bounds. Mouse,
   Keyboard and InputSystem must independently resolve the same static-storage
   pointer across page address, slot load displacement and member load. Device
   getters must load into the return register. Keep VM addresses, file offsets
   and zero-filled writable data distinct.
6. Locate each byte edit inside its verified function, validate its opcode mask
   and record actual original bytes. For redirected branches, calculate the
   destination from the verified target instructions.
7. Save the resolved profile, framework SHA-256, metadata SHA-256, contract ID,
   method addresses and extraction evidence before installation. Standard
   backup, signing, independent-file-change and restore checks still apply.

The regular and experimental ZZZ profiles share one contract; only the selected
variant's patch functions are required.

Local profile IDs encode version, variant and a contract digest
(`-auto-<digest>` or `-platform-pc-settings-auto-<digest>-test`) so contract
revisions do not overwrite earlier profiles. Test aliases use generated
profiles from the current contract; older generated profiles stay available by
full ID and for restoring active installs. Generated profiles stay untracked.

## Contract rules

- **Managed rules** specify metadata identity and may omit an entry pattern.
  `registration_anchor` establishes the native module table and token indexing;
  `search: true` lets the anchor instructions move within the function.
- **`verify`** checks a required instruction sequence after method lookup.
  Existing contracts with entry `pattern` and `mask` remain supported.
- **`abi: callback`** decodes the callback slot (ADRP + optional displacement
  or MOVZ/MOVK byte index), checks writable storage, and verifies the wrapper
  branches to the loaded register while preserving every incoming argument.
  Scratch registers and slot addresses may vary. Registration anchors can use
  the same check; ZZZ uses four-argument `NativeInputSystem.IOCTL` to anchor
  the time and event callbacks.
- **ZZZ native selectors:** `InputSelector` and `SettingsCategoryFilter` are
  located via masked sequences within Mach-O function boundaries. The
  selector's initial call and first tail branch must reach the same helper,
  and the other tail branch a distinct helper. Both helpers must match the
  static-storage load/dereference sequence and reference the same static
  storage as the device getters. The category filter must also contain the
  verified category-8 edit.
- **Error collection:** failures are collected per stage (including field
  extractions and patch sites). Missing rules for any template address or field
  also stop resolution. Managed rules without a bridge address may stay as
  registration evidence (e.g., ZZZ's `MouseInputEnhancement` getters anchor the
  `Logic.dll` table providing `EnableMouseProcessing`).

## Endfield contract

[signatures/com.gryphline.endfield.ios.json](../signatures/com.gryphline.endfield.ios.json)
targets standard IL2CPP v29 metadata:

- Requires magic `0xfab11baf`, version 29 and table strides (type 92, method
  32, image 40). Type and image ranges must be contiguous and cover every
  method and type. Methods attach to an image via its owned type ranges (image
  method-start fields are unreliable in this format). Declaring types and
  per-image method tokens are checked before name lookup.
- Code-generation module tables use verified bias `-1`; each candidate table
  must satisfy all managed identities and registration anchors in that module.
- Managed Input System getters use masked field-load verification and `verify`
  prologues.
- Legacy wrappers use the `cached-callback` ABI decoder, simulating both
  cache-hit and resolver paths: unique writable slot, guard on the loaded slot,
  one resolver call with a mapped literal argument, store back to the slot,
  preserved argument registers, restored stack and callee-saved registers, and
  a common tail branch. Extraction returns the cache slot and cross-checks the
  resolved helper.
- Native `ResolveICall`, `NewString` implementation and callback resolver
  patterns mask relocation and branch operands; the `NewString` thunk is the
  unique single-instruction branch to the verified implementation.
- `typed-static` tracks register provenance across class-reference slot, class
  static-storage load and member load, clearing provenance on unknown or
  clobbering instructions. Equality rules require InputSystem, Keyboard, Mouse
  and CameraManager to agree on the shared static-storage offset.
- Field getters recover object offsets. The three framework patches are located
  inside their managed functions with masked relocation, field-offset and
  branch operands and record actual expected bytes. The keyboard-support patch
  pattern includes the preceding call/branch sequence to pick the earlier
  return site unambiguously.

## HSR contract

[signatures/com.HoYoverse.hkrpgoversea.json](../signatures/com.HoYoverse.hkrpgoversea.json)
(`"metadata": "hsr"`) covers HSR 4.7.0 and later candidates. Archived 4.6.0
keeps its exact profile and is not resolved.

- Locates metadata accessors from instructions inside each function, follows
  their table references, decodes class/method names from MHY records, and
  follows the native method index to executable entries (rejecting missing or
  ambiguous matches).
- Decodes callback slots from verified ADRP/ADD/LDR register chains into
  writable data. Finds input wrappers by name regardless of code order.
- One-argument wrappers must preserve `x0`. For each overloaded key getter,
  exactly one public wrapper must share the slot of its independently named
  integer getter.
- Each profile resolves its own patch methods and call targets; cursor and menu
  rules check the original call's actual destination.
- Distinguishes `GetMousePointerEventData` overloads by the verified scroll
  call site inside the function. UI scroll return PCs must follow `BLR`.
- Encodes the mouse-processing call and cursor-mode branch from their resolved
  destinations. The legacy ABI and scroll scale match the reviewed backend
  contract; see [graphics panel checks](games/hsr.md#graphics-panel-patch) for
  Luau packs.

## Limits

Changes to metadata encoding, instruction patterns or the input ABI can require
a contract update. Keyboard state, extended Mouse payload size and calling
conventions remain backend assumptions. The bridge checks the live Mouse format
and size at startup. Generated profiles record `runtime_validated: false`.

## Validation

Run `sh tests/run.sh` for synthetic checks. Optional local fixtures compare
resolved addresses, fields, edits and framework hashes against reviewed builds.
Keep all game files out of Git.

| Fixture | Environment variables |
| --- | --- |
| ZZZ 3.3.1 | `ZZZ_ORIGINAL_FRAMEWORK` and `ZZZ_METADATA` |
| ZZZ 3.4.0 | `ZZZ_34_APP` and, for a patched app, `ZZZ_34_ORIGINAL_FRAMEWORK` |
| ZZZ selector, helpers and manager without metadata | `ZZZ_FRAMEWORKS` with colon-separated original 3.3.0, 3.3.1 or 3.4.0 framework paths |
| HSR 4.7.0 | `HSR_47_APP` and, for a patched app, `HSR_47_ORIGINAL_FRAMEWORK` |
| Endfield 1.7.2 | `ENDFIELD_ORIGINAL_FRAMEWORK` and `ENDFIELD_METADATA` |
| Endfield 1.6.3 native rules, wrappers, anchors and patch masks | `ENDFIELD_163_FRAMEWORK` |

The latest fixtures simulate compiler changes and moved fields or callback
slots. ZZZ 3.4.0 also checks the plugin's native resolver against the reviewed
profile, relocates a patch site and tests rejection of changed selector code.
HSR 4.7.0 exercises Luau pack relocation, cache rotation and restoration.
