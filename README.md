# Native desktop input for PlayCover

This experimental bridge forwards macOS keyboard, mouse and trackpad events to
Unity and Unreal Engine games running under PlayCover. Each profile identifies
an exact game binary and its input mappings. Game files are not included.

## Supported builds

| Game and analysis | Profile | Backend | Verification |
| --- | --- | --- | --- |
| [Zenless Zone Zero 3.4.0](docs/games/zzz.md) | [`zzz`](profiles/com.HoYoverse.Nap-3.4.0.json) | Unity Input System | **Tested and working** (user-reported). |
| [Honkai: Star Rail 4.7.0](docs/games/hsr.md) | [`hsr`](profiles/com.HoYoverse.hkrpgoversea-4.7.0.json) | Unity legacy input / InControl | **Tested and working** (user-reported). |
| [Arknights: Endfield 1.7.2](docs/games/endfield.md) | [`endfield`](profiles/com.gryphline.endfield.ios-1.7.2.json) | Unity Input System and legacy input | **Left click doesn’t work** (user-reported). Test only. |
| [Silver Palace 1001.0.1](docs/games/silver-palace.md) | [`silver-palace`](profiles/com.elementagames.silverpalace.apple-1001.0.1.json) | Unreal iOS input | **Half functional**. WASD and mouse look work. Mobile controls and tutorial prompts remain. Test only. |

The [archive](profiles/archive/) keeps older builds and the `zzz-test` and
`hsr-test` variants for explicit selection and restoration. Test profiles,
including Endfield and Silver Palace, require explicit selection with `--profile`.

## Requirements

- Apple Silicon Mac with Python 3.9 or newer
- Apple Command Line Tools, macOS SDK and Catalyst UIKit headers
- PlayCover with a matching decrypted game build

Keep a copy of the original app. Disable PlayCover keymapping for the game and
close it before changing plugins or applying, updating or restoring a patch.
Run one installer operation at a time.

## Patch Manager

On macOS 14 or newer, build and open the native app from the repository root.

~~~sh
sh manager/build.sh
open "build/Patch Manager.app"
~~~

Keep the app in `build/` so it can use this checkout's installer, profiles
and backups. The sidebar lists supported games in PlayCover's Applications
folder. **Add Game** (⌘O) includes another app for this session. **Refresh**
(⌘R) rechecks the game files. Choose a test profile explicitly to install it.

**Install Patch**, **Update Patch** and **Uninstall** run the same checks as
the command line. Uninstall restores the original files and keeps the backup.
Uninstall before updating the game itself. For a new version, **Detect Profile**
appears when a regular signature template is available. It saves verified
mappings without installing anything.

**Update available** means the local bridge sources or patch settings changed,
or Star Rail refreshed its menu scripts. The manager does not fetch releases.
Older installs need one update to record a revision. Manage the separate
ZZZ plugin in PlayCover. Remove it before installing the bridge.

## ZZZ PlayCover plugin

PlayCover builds with **Custom Plugins** (4.0 pre-release or newer) can load a
standalone ZZZ plugin. Build it from the repository root.

~~~sh
sh build.sh --playcover-plugin
~~~

Restore any installer-managed ZZZ patch first. Add
`build/playcover/ZZZDesktopInput.dylib` under **Misc → Custom Plugins** in the
game's settings. Remove it there to undo the changes on the next launch.

The plugin resolves the regular global ZZZ input mappings at startup. It
verifies the input selector and keyboard settings instructions before patching
them in memory. Missing or ambiguous matches and patch failures show a
**Quit Game** alert. Compatible updates can use the same plugin.

## Apply a profile

The first command lists profiles and their apply commands. The second installs
the regular HSR profile.

~~~sh
python3 patch.py profiles
python3 patch.py apply --profile hsr
~~~

`apply` (also called `install`) builds and installs the bridge. Without `--app`,
the installer looks in `~/Library/Containers/io.playcover.PlayCover/Applications/`.
For a custom location, specify the app bundle. With `--app` alone, the installer
selects a regular profile by bundle ID, version and executable.

~~~sh
python3 patch.py apply --app '/path/to/Honkai: Star Rail.app'
~~~

For **Silver Palace**, close the game and run
`python3 patch.py apply --profile silver-palace`. The profile requests PC layouts on
shared widgets. Mobile controls and tutorial prompts remain. Capture follows
the game's viewport and player controller, leaving the cursor free at startup. The profile pins the signed
main executable. Restore before changing PlayCover plugins or updating.
See the [build notes](docs/games/silver-palace.md) for checks and limitations.

For an unknown Unity version, the installer can [resolve mappings](docs/signatures.md)
automatically. Use an unversioned alias such as `zzz`, `hsr` or `endfield`.
Versioned IDs stay pinned. Missing or ambiguous matches stop installation.
The installer checks the original binary hash and every patch site before
applying edits. The following command saves a detected profile under
`.local/profiles/` without changing the game.

~~~sh
python3 patch.py resolve --profile zzz --app '/path/to/Zenless Zone Zero.app'
~~~

Detection checks the binary layout. Gameplay on each new build still needs testing.

## Inspect, update and restore

These commands detect the active profile, including test variants.

~~~sh
python3 patch.py status --app '/path/to/Honkai: Star Rail.app'
python3 patch.py update --app '/path/to/Honkai: Star Rail.app'
python3 patch.py restore --app '/path/to/Honkai: Star Rail.app'
~~~

- `status` reports the active patch, an unpatched app or files that need
  attention. Add `--verbose` for paths and validation notes or `--json` for
  machine-readable status.
- `update` rebuilds and reapplies the patch for the **same game build**.
  Run it after HSR downloads new menu scripts to verify and patch the active
  graphics panel.
- **Restore before updating the game.** `restore` reverses the edits and removes
  the bridge and its load command. Apply again after the game update.
- Applying a different profile prompts before restoring the active patch and
  installing the new one. Press Enter or answer `n` to cancel.

### Backups and recovery

Keep `.local/<profile-id>/`, the installed game and the `.PlayCoverPatchRegistry`
beside the app bundle. The installer saves the original executable and signature
resources in full. It stores changed 64 KiB framework blocks as a compressed
reverse diff and verifies the reconstructed original against its SHA-256.
Apply and update convert older full framework backups automatically.

If interrupted, close the game and run `restore --app` with the same path.
Recovery accepts recorded original or planned files and stops on unknown
changes. Keep the backup even if an operation fails.

After a clean reinstall of the same build, run `apply` again. The installer
can refresh the registry after verifying a clean, re-signed Unity app. PlayCover
custom plugins can change between Unity patch operations. Restore preserves
them and rebuilds the app signature for the current set.

## Input behavior

Both engines support automatic mouse capture. **Option+M** toggles manual
capture and **Escape** releases it. Losing focus releases held keys and capture.
Native text fields and other windows keep their normal keyboard input.

Precise trackpads and Magic Mouse gestures accumulate 16 points per 120-unit
wheel step. Notched wheels respond immediately.

PlayTools window and display adjustments can stay enabled. The bridge restores
Unity's pointer-lock preference when it recognizes the PlayTools override.
The [optional source patch](patches/playtools-native-pointer-lock.patch) is for
older bridges. Physical capture, mouse look, menus and focus transitions with
vanilla PlayCover still need testing.

## Development

These commands run the checks and build a bridge without installing it.

~~~sh
sh tests/run.sh
python3 patch.py build --profile zzz
~~~

Builds go to `build/<profile-id>/`. Installer tests use synthetic apps and mocked
signing. Window and view checks require WindowServer. See the [porting guide](docs/porting.md),
[optional fixture tests](docs/signatures.md#validation) and [contributor guide](AGENTS.md).

## Distribution and diagnostics

Keep game binaries, metadata dumps, backups and logs out of Git. The bridge logs
setup, capture, cursor-lock changes and failures in the app container under
`Data/Documents/LogDir/NativeInputBridge.log`. It omits key identities and pointer
coordinates.

The [MIT License](LICENSE) covers original project code and documentation.
It grants no rights to game code or assets. The optional PlayTools patch retains
its [upstream AGPL-3.0 license](patches/PlayTools-LICENSE).
