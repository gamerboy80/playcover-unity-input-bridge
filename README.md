# Native desktop input for PlayCover

This project enables built-in desktop input paths in selected mobile Unity game
builds running under PlayCover. A native bridge forwards macOS keyboard, mouse
and trackpad events to Unity. Exact-build profiles describe the game patches,
binary identity and native input ABI.

The project is experimental. Reviewed profiles cover the builds below. ZZZ, HSR and Endfield also
have automatic mapping detection for compatible updates. Game files are not
included or distributed.

## Supported builds

| Game | Profile | Backend | Status |
| --- | --- | --- | --- |
| Zenless Zone Zero 3.4.0 | [`zzz`](profiles/com.HoYoverse.Nap-3.4.0.json) | Unity Input System | Launch verified. Gameplay checks pending. |
| Zenless Zone Zero 3.4.0 | [`zzz-test`](profiles/com.HoYoverse.Nap-3.4.0-platform-pc-settings-test.json) | Unity Input System | Test profile with the game's native graphics menu. PC graphics menu unavailable in testing. |
| Honkai: Star Rail 4.7.0 | [`hsr`](profiles/com.HoYoverse.hkrpgoversea-4.7.0.json) | Unity legacy input / InControl | Static verification complete, gameplay verification pending |
| Honkai: Star Rail 4.7.0 | [`hsr-test`](profiles/com.HoYoverse.hkrpgoversea-4.7.0-platform-pc-settings-test.json) | Unity legacy input / InControl | Experimental PC app platform and graphics menu. Runtime checks pending. |
| Arknights: Endfield 1.7.2 | [`endfield`](profiles/com.gryphline.endfield.ios-1.7.2.json) | Unity Input System + legacy input | Experimental test profile; static verification complete, runtime validation pending. Automatic detection with `--profile endfield`. |

Test-only profiles require explicit selection and are excluded from automatic
app matching. Validation applies only to the listed binary versions. See
[ZZZ analysis](docs/games/zzz.md) and [HSR analysis](docs/games/hsr.md) for details and
remaining limitations.

The [profile archive](profiles/archive/) contains ZZZ 3.3.0, ZZZ 3.3.1, HSR
4.6.0 and Endfield 1.6.3, including their test variants. Existing profile IDs
still work for older installations and restoration.

## Requirements

- Apple Silicon Mac running macOS
- Python 3.9 or newer
- Apple Command Line Tools, macOS SDK and Catalyst UIKit headers
- PlayCover with the matching decrypted game build installed

Full Xcode is not required. Keep a copy of the original app available for
restoration.

## ZZZ PlayCover plugin

With a PlayCover build that supports **Custom Plugins** (4.0 pre-release or
newer), build the ZZZ plugin on an Apple Silicon Mac:

~~~sh
sh build.sh --playcover-plugin
~~~

Close ZZZ, restore any existing installer-managed input patch, and add
`build/playcover/ZZZDesktopInput.dylib` in the game's PlayCover settings under
**Misc → Custom Plugins**. Disable PlayCover keymapping for that app.
Remove the plugin in the same settings to undo it on the next launch.

The single dylib uses the ZZZ signature contract at startup to locate the Unity
input functions, device fields, PC input selector, and keyboard settings
category patch. It verifies both original instruction sequences before
applying the edits in memory. Missing or ambiguous matches and patch failures
show a **Quit Game** alert. Compatible updates can resolve using the same plugin.
Updates that change the supported Unity layout or instructions may need a
contract update. The plugin targets the regular global ZZZ profile behavior.

## Apply a profile

Close the game before applying, updating or restoring a profile. List the
profiles and copy-ready apply commands:

~~~sh
python3 patch.py profiles
~~~

For example, apply the regular HSR profile or its experimental test profile:

~~~sh
python3 patch.py apply --profile hsr
python3 patch.py apply --profile hsr-test
~~~

`apply` builds the bridge and installs it. To only build without installing,
run `python3 patch.py build --profile hsr`. `install` is also accepted as an
alias for `apply`.

If HSR downloads new menu scripts, close the game and run
`python3 patch.py update --profile hsr` (or `hsr-test` for that variant).
The patcher detects the active graphics panel and verifies its resolution
controls before applying the menu fix.

For a game stored outside PlayCover's standard location, pass the app path:

~~~sh
python3 patch.py apply --profile hsr --app '/path/to/Honkai: Star Rail.app'
~~~

The app's bundle ID, version, executable and original framework must match the
selected profile. Test profiles require explicit selection with `--profile`.

For a ZZZ, HSR or Endfield update without a reviewed profile, `apply --profile zzz`,
`apply --profile hsr` or `apply --profile endfield` tries to find the required
methods and input mappings automatically. ZZZ and HSR combine managed method
lookup with native signatures. ZZZ follows register chains to recover device
fields. HSR identifies input callbacks by managed name on newer builds and
verifies the targets of calls before editing cursor and menu behavior. Endfield
reads standard IL2CPP v29 metadata, verifies cached legacy callback wrappers and
type-static chains, and checks its native helpers and patch sites. An ambiguous
or missing match stops installation. Successful detection saves an exact-build
profile under `.local/profiles/`, so status, update and restore keep working.
Detection verifies the supported input ABI; gameplay on a new build still needs
checking.

To check detection and save its report without changing game files:

~~~sh
python3 patch.py resolve --app '/path/to/Zenless Zone Zero.app'
python3 patch.py resolve --profile zzz-test --app '/path/to/Zenless Zone Zero.app'
python3 patch.py resolve --profile hsr --app '/path/to/Honkai Star Rail.app'
python3 patch.py resolve --profile endfield --app '/path/to/Arknights: Endfield.app'
~~~

Automatic detection covers the examined ZZZ metadata layouts, HSR native
signature contract and Endfield IL2CPP v29/native contract. A changed metadata
format, native code shape or input backend can require a resolver update. See
[signature detection](docs/signatures.md) for the checks and limitations.

The standard PlayCover app locations are under
`~/Library/Containers/io.playcover.PlayCover/Applications/`. Short profile names
are `zzz`, `hsr`, `zzz-test`, `hsr-test` and `endfield`. Endfield's reviewed
1.7.2 profile is test-only, so automatic detection uses explicit
`--profile endfield` selection; see its [porting notes](docs/games/endfield.md).

## Inspect, update and restore

Use `--app` to check or operate on whichever profile is currently applied:

~~~sh
python3 patch.py status --app '/path/to/Honkai: Star Rail.app'
python3 patch.py update --app '/path/to/Honkai: Star Rail.app'
python3 patch.py restore --app '/path/to/Honkai: Star Rail.app'
~~~

`status` reports `Patched (profile name)` when a saved profile matches the
installed files, and `Unpatched` when the original game files are present. With
`--app`, `status`, `update` and `restore` detect the active profile, including
test profiles. Applying a different profile asks for confirmation, then restores
the active profile and applies the requested one. Press Enter or answer `n` to
cancel. Modified or incomplete installs must be repaired before switching.
A verified backup can be reused when applying that profile again.

After a clean reinstall of the same build, run `apply` as usual. The installer
checks the live framework, executable, bridge files and signature. If PlayCover
re-signed the same code and removed all bridges, `status` reports the game as
unpatched and `apply` refreshes the bridge registry automatically.
Keep the backup and registry for rollback and interrupted operations.

Add `--verbose` to see profile IDs and file locations, or `--json` to print
status details as JSON. Incomplete or modified installs report that they need
attention instead of claiming to be unpatched. Run `python3 patch.py --help` for
the command options and examples.

The installer stores a compressed reverse diff for the original Unity framework,
plus full copies of the executable and signature resources, under
`.local/<profile-id>/`. The diff saves changed 64 KiB blocks, including bytes
changed by signing, and verifies the reconstructed original SHA-256 before use.
Existing full framework backups remain readable and are converted when applying
or updating a patch. Preserve this directory and the installed game for restoration.
Update applies the same profile to the same exact binary; it does not port patches to a newer
game release. Restore before updating the game. The installer rejects changed
game code rather than overwriting it. PlayCover custom plugins can be added or
removed between patch operations: verified re-signing of the unchanged executable
is accepted, plugin files are preserved, and restore rebuilds the app's resource
signature for the current plugin set.

The installer records the executable's baseline and signature state in
`.PlayCoverPatchRegistry` beside the app bundle. Restoring removes
`NativeInputBridge.dylib` and its load command and restores the Unity framework
edits.

Only one install, update or restore operation should run at a time. Builds are
stored under `build/<profile-id>/`.

If an operation is interrupted, close the game and run `restore --app` with
the same app path. Restore can resume when the files match recorded originals
or planned patch files. It stops if it finds an unrecognized file, preserving
independent changes. Keep `.local/` even when an operation fails.

## Input behavior

Disable PlayCover keymapping while using the bridge. The game can capture the
mouse natively; Option+M is an optional fallback capture toggle and Escape
releases manual capture. Losing app focus releases held keys and mouse capture.
Native text fields and other app windows retain their normal keyboard input.

Trackpad and Magic Mouse movement is accumulated until 16 points produce one
standard 120-unit wheel step. Physical notched wheels remain immediate. See the
analysis notes for implementation details and hardware validation.

PlayTools window and display adjustments can remain enabled with keymapping off.
The bridge restores Unity's native pointer-lock preference when it recognizes
PlayTools' `IOSViewController.prefersPointerLocked` override. This works inside
the game process, so rebuilding PlayCover or PlayTools with
[patches/playtools-native-pointer-lock.patch](patches/playtools-native-pointer-lock.patch)
is no longer required for that override. Already patched PlayTools is left alone.
The source patch remains available for older bridges and is not installed
automatically. The runtime workaround has synthetic coverage; physical capture,
mouse look, menus and focus transitions with vanilla PlayCover still need checking.

## Development

Run the synthetic/native checks and build a profile:

~~~sh
sh tests/run.sh
python3 patch.py build --profile com.HoYoverse.Nap-3.3.0
~~~

Tests cover profile validation, binary edits, installer recovery, backup integrity,
recognition/restoration of the PlayTools pointer-lock override,
and the shared event handler's key releases, capture controls and queued scroll
delivery using fake host/backend callbacks. AppKit wheel conversion is also
checked. Window and view checks require WindowServer
access and are skipped in headless environments. Synthetic checks do not
validate live game behavior.

See [porting instructions](docs/porting.md) before adding a profile or backend.
[AGENTS.md](AGENTS.md) records repository invariants for contributors and
automation.

## Distribution and diagnostics

Game binaries, metadata dumps, installation backups and runtime logs are local
artifacts and must not be committed. Logs record one-time setup and capture
events, cursor-lock changes and failures; they do not record key identities or
pointer coordinates. Logs are stored in the app container under
`Data/Documents/LogDir/NativeInputBridge.log`.

Original project code and documentation are licensed under the [MIT License](LICENSE).
That license does not grant rights to game code or assets. The optional
PlayTools patch remains under its upstream AGPL-3.0 license in
[patches/PlayTools-LICENSE](patches/PlayTools-LICENSE).
