# Automatic version detection

[Profile selection](../README.md#apply-a-profile) uses an exact reviewed
profile when available. For new versions, the resolver reads the game's
contract from [signatures/](../signatures/). The checks below describe ZZZ.
[HSR](#hsr-contract) and [Endfield](#endfield-contract) use different metadata
layouts and callback rules.

## Checks

1. Verify the bundle ID, executable, thin ARM64 image, encryption status, Mach-O
   segments and function boundaries. Read an installed patch's verified original
   backup when resolving an already patched build.
2. Locate the metadata string pool using the mscorlib name sequence. Infer type
   and method strides and columns from token sequences, `<Module>` and `Locale`
   type records, and `.ctor` and `GetText` method records. Read each name through
   the candidate record's string index so these names can move within the pool. Check module namespaces
   across assemblies to reject columns from adjacent rows. The parameter count
   uses a single byte, independent of the tag byte in the 3.4.0 layout.
3. Resolve methods by namespace, class, name and parameter count. Locate the
   corresponding native module registration. If the binary repeats a DLL name,
   check references to every copy. Verify candidate pointer tables
   with independent registration anchors and check that all required tokens
   lead to executable function entries. Accept only one set of addresses.
4. Mask relocation operands in ARM64 signatures while preserving opcodes and
   register relationships. Independent C++ functions require a unique match in
   executable code. After resolving managed identities, validate the required
   callback ABI and instructions. A validation failure reports that the method
   was found and its implementation changed.
5. Decode field offsets from named getters and static storage references. Check
   instruction forms, register chains, alignment and bounds. Mouse, Keyboard and
   InputSystem must independently resolve the same static-storage pointer. Follow
   the registers from the page address through both loads, including the slot
   load displacement. Device getters must load the result into the return register.
   Distinguish VM addresses, file offsets and zero-filled writable data.
6. Locate each byte edit inside its verified function. Validate its opcode mask
   and record the actual original bytes. Where a patch redirects a branch,
   calculate its destination from the verified target instructions.
7. Save the resolved profile, framework SHA-256, metadata SHA-256, contract ID,
   method addresses and extraction evidence before installation. Standard backup,
   signing, independent-file-change and restore checks still apply.

The regular and experimental ZZZ profiles share a contract. Only the selected
variant's patch functions are required.

Local profile IDs include the game version, variant and a signature-contract digest
(`-auto-<digest>` or `-platform-pc-settings-auto-<digest>-test`). This keeps
contract revisions separate without overwriting previously resolved profiles.
Test aliases use generated profiles from the current contract. Older generated
profiles remain available by full ID and for restoring active installs.
Generated profiles stay outside tracked source.

## Contract rules

Managed function rules specify their metadata identity. They can omit an entry
pattern. ZZZ uses `registration_anchor` on selected methods to establish its
native module table and token indexing. An anchor can search within a function
with `search: true`, allowing its relevant instructions to move.

After method lookup succeeds, `verify` checks a specific instruction sequence
when the bridge requires it. `abi: callback` decodes the callback slot,
checks writable storage, and verifies that the wrapper branches to the same
register that received the function pointer. The slot address and scratch
registers can change. A registration anchor can use this same ABI check.
Callback wrappers can load directly from an ADRP page, add a base displacement,
or build a byte index with MOVZ and MOVK. The load and branch must use the
decoded registers and preserve every incoming argument. ZZZ also uses the
four-argument `NativeInputSystem.IOCTL` as an independent registration anchor
for the time and event callbacks.
Existing contracts with entry `pattern` and `mask` remain supported.

ZZZ locates the obfuscated `InputSelector` and `SettingsCategoryFilter` through
masked instruction sequences contained in Mach-O function boundaries. The
selector's initial call and first tail branch must reach the same helper.
The other tail branch must reach a distinct helper. Both helpers
must match the expected static-storage load and dereference sequence. The
resolver follows the verified branches and requires both helpers to reference
the same static storage as the input-device getters. The category filter
must also contain the verified category-8 edit.

Failures are collected within each stage, including independent field
extractions and patch sites. A missing rule for a template address or field
also stops resolution. Managed rules that map to no bridge address can remain
as registration evidence: ZZZ's `MouseInputEnhancement` getters anchor the
`Logic.dll` table that `EnableMouseProcessing` is read from.

## Endfield contract

`signatures/com.gryphline.endfield.ios.json` uses standard IL2CPP v29 metadata.
The reader requires magic `0xfab11baf`, version 29 and the examined table
strides (type 92, method 32, image 40). Type ranges must be contiguous and cover
every method. Image type ranges must be contiguous and cover every type; method
rows are associated with an image through its owned type ranges because the
image method-start fields are not reliable in this format. Declaring types and
per-image method tokens are validated before name lookup. Code-generation module
tables use the verified bias `-1`, and each candidate table must satisfy all
managed identities and registration anchors in that module.

Managed Input System getters use masked field-load verification and `verify`
prologues. Legacy wrappers use the cached-callback ABI decoder: it simulates the
cache-hit and resolver paths, requiring a unique writable slot, a guard on the
loaded slot, one resolver call with a mapped literal argument, a store of the
resolved pointer back to that slot, preserved argument registers, restored stack
and callee-saved registers, and a common tail branch through the slot or resolved
pointer. Wrapper extraction returns the cache slot and cross-checks the resolved
callback helper. Native `ResolveICall`, `NewString` implementation and callback
resolver patterns mask relocation and branch operands; the `NewString` thunk is
the unique single-instruction branch to the verified implementation.

`typed-static` extraction follows the class-reference slot, the class static
storage load and the member load while tracking register provenance. Unknown or
clobbering instructions clear provenance. Equality rules require InputSystem,
Keyboard, Mouse and CameraManager to agree on the shared static-storage offset.
Field getters recover object offsets; the three framework patches are located
inside their managed functions with masked relocation, field-offset and branch
operands and record the actual expected bytes. The keyboard-support patch
pattern includes the preceding call/branch sequence so the earlier return site
is selected unambiguously.

## HSR contract

`signatures/com.HoYoverse.hkrpgoversea.json` (`"metadata": "hsr"`) covers HSR 4.7.0
and later candidates. Archived 4.6.0 keeps its exact profile and is not resolved.
The resolver locates the HSR metadata accessors
from instructions inside each function, follows their table references and decodes class
and method names from the MHY records. It follows the native method index to
executable function entries, rejecting missing or ambiguous matches. The cursor
and menu rules check the actual destination of the original call.

Callback slots are decoded from verified ADRP/ADD/LDR register chains and must
land in writable data. The resolver finds the input wrappers
by name regardless of their order in executable code. A one-argument wrapper
must preserve x0. For each overloaded key getter, exactly one public wrapper
must share the slot of its independently named integer getter. Each profile
looks up its own patch methods and their call targets. The resolver distinguishes
`GetMousePointerEventData` overloads by the verified scroll call site inside the
function. UI scroll return PCs must follow BLR. The resolver encodes the
mouse-processing call and cursor-mode branch using their resolved destinations.

The legacy ABI and scroll scale remain the reviewed backend contract. See
the [graphics panel checks](games/hsr.md#graphics-panel-patch) for Luau packs.

## Limits

Changes to metadata encoding, instruction patterns or the input ABI can require
a contract update. Keyboard state, extended Mouse payload size and calling
conventions remain backend assumptions. The bridge checks the live Mouse format
and size at startup. Generated profiles record `runtime_validated: false`.

## Validation

Run `sh tests/run.sh` for synthetic checks. Optional local fixtures compare
resolved addresses, fields, edits and framework hashes with reviewed builds.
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
