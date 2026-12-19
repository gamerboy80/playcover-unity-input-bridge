# Native desktop input for PlayCover

An experimental input bridge that forwards macOS keyboard, mouse and trackpad
events to Unity and Unreal Engine games running under PlayCover. Each profile
pins an exact game binary and its input mappings. Game files are not included.

## Supported builds

| Game and analysis | Profile | Backend | Verification |
| --- | --- | --- | --- |
| [Zenless Zone Zero 3.4.0](docs/games/zzz.md) | [`zzz`](profiles/com.HoYoverse.Nap-3.4.0.json) | Unity Input System | **Tested and working** (user-reported). |
| [Honkai: Star Rail 4.7.0](docs/games/hsr.md) | [`hsr`](profiles/com.HoYoverse.hkrpgoversea-4.7.0.json) | Unity legacy input / InControl | **Tested and working** (user-reported). |
| [Arknights: Endfield 1.7.2](docs/games/endfield.md) | [`endfield`](profiles/com.gryphline.endfield.ios-1.7.2.json) | Unity Input System and legacy input | **Left click doesn’t work** (user-reported). Test only. |
| [Silver Palace 1001.0.1](docs/games/silver-palace.md) | [`silver-palace`](profiles/com.elementagames.silverpalace.apple-1001.0.1.json) | Unreal iOS input | **Half functional**. WASD and mouse look work; mobile controls and tutorial prompts remain. Test only. |

[profiles/archive/](profiles/archive/) keeps older builds and the `zzz-test`
and `hsr-test` variants for explicit selection and restoration. Test profiles
(including Endfield and Silver Palace) always require `--profile`.

## Requirements

- Apple Silicon Mac with Python 3.9 or newer
- Apple Command Line Tools, macOS SDK and Catalyst UIKit headers
- PlayCover with a matching decrypted game build

Keep a copy of the original app. Disable PlayCover keymapping for the game and
close it before changing plugins or applying, updating or restoring a patch.
Run one installer operation at a time.

## Patch Manager

On macOS 14 or newer, build and open the native app from the repository root:

~~~sh
sh manager/build.sh
open "build/Patch Manager.app"
~~~

Keep the app in `build/` so it can locate this checkout's installer, profiles
and backups.

- **Sidebar / Add Game (⌘O) / Refresh (⌘R):** lists supported games in
  PlayCover's Applications folder, lets you add another app for the session,
  and rechecks files on disk. Test profiles require explicit selection.
- **Install Patch / Update Patch / Uninstall:** runs the same checks as the CLI.
  Uninstall restores the original files and keeps the backup. Uninstall before
  updating the game itself.
- **Detect Profile:** appears for new versions when a regular signature template
  exists. Saves verified mappings locally without changing the game.
- **Update available:** indicates changed local bridge sources or patch
  settings, or refreshed Star Rail menu scripts. The manager does not fetch
  releases. Older installs need one update to record a revision.

Manage the separate ZZZ PlayCover plugin inside PlayCover, and remove it before
installing the bridge.

## ZZZ PlayCover plugin

PlayCover builds with **Custom Plugins** (4.0 pre-release or newer) can load a
standalone ZZZ plugin instead of patching the app bundle:

~~~sh
sh build.sh --playcover-plugin
~~~

1. Restore any installer-managed ZZZ patch first.
2. Add `build/playcover/ZZZDesktopInput.dylib` under **Misc → Custom Plugins**
   in the game's PlayCover settings.
3. Remove it there to undo the changes on the next launch.

At startup, the plugin resolves the regular global ZZZ input mappings and
verifies the input selector and keyboard settings instructions before patching
them in memory. Missing or ambiguous matches and patch failures show a
**Quit Game** alert. Compatible updates can reuse the same plugin.

## Apply a profile

List available profiles and their apply commands, or install HSR directly:

~~~sh
python3 patch.py profiles
python3 patch.py apply --profile hsr
~~~

`apply` (alias: `install`) builds and installs the bridge. Without `--app`,
the installer looks in `~/Library/Containers/io.playcover.PlayCover/Applications/`.
Passing `--app` alone selects a regular profile by bundle ID, version and
executable:

~~~sh
python3 patch.py apply --app '/path/to/Honkai: Star Rail.app'
~~~

For **Silver Palace**, close the game and run
`python3 patch.py apply --profile silver-palace`. The profile pins the signed
main executable and requests PC layouts on shared widgets; mobile controls and
tutorial prompts remain. Capture follows the game's viewport and player
controller, leaving the cursor free at startup. Restore before changing
PlayCover plugins or updating. See [Silver Palace](docs/games/silver-palace.md)
for details.

For an unknown Unity version, use an unversioned alias (`zzz`, `hsr`,
`endfield`) to [resolve mappings](docs/signatures.md) automatically; versioned
IDs stay pinned. Missing or ambiguous matches stop installation. To detect and
save a profile under `.local/profiles/` without modifying the game:

~~~sh
python3 patch.py resolve --profile zzz --app '/path/to/Zenless Zone Zero.app'
~~~

Detection verifies the binary layout only; gameplay on each new build still
needs physical testing.

## Inspect, update and restore

These commands auto-detect the active profile, including test variants:

~~~sh
python3 patch.py status --app '/path/to/Honkai: Star Rail.app'
python3 patch.py update --app '/path/to/Honkai: Star Rail.app'
python3 patch.py restore --app '/path/to/Honkai: Star Rail.app'
~~~

- `status` reports the active patch, an unpatched app, or files that need
  attention. Add `--verbose` for paths and validation notes, or `--json` for
  machine-readable output.
- `update` rebuilds and reapplies the patch for the **same game build**. Run it
  after HSR downloads new menu scripts to verify and patch the active graphics
  panel.
- `restore` reverses all edits and removes the bridge and its load command.
  **Restore before updating the game**, then apply again afterwards.
- Applying a different profile prompts before restoring the active patch and
  installing the new one (Enter or `n` cancels).

### Backups and recovery

Keep `.local/<profile-id>/` (in this checkout), the installed game, and the
`.PlayCoverPatchRegistry` directory beside the app bundle. The installer saves
the original executable and signature resources in full, stores changed 64 KiB
framework blocks as a compressed reverse diff, and verifies the reconstructed
original against its SHA-256. Apply and update convert older full framework
backups automatically.

If interrupted, close the game and rerun `restore --app` with the same path.
Recovery accepts recorded original or planned files and stops on unknown
changes. Keep the backup even if an operation fails.

After a clean reinstall of the same build, run `apply` again; the installer
refreshes the registry after verifying a clean, re-signed Unity app. PlayCover
custom plugins may change between Unity patch operations—restore preserves them
and rebuilds the app signature for the current set.

## Input behavior

- **Capture:** automatic on both engines; **Option+M** toggles manual capture
  and **Escape** releases it. Losing focus releases held keys and capture.
  Native text fields and other windows keep normal keyboard input.
- **Scrolling:** precise trackpads and Magic Mouse gestures accumulate 16 points
  per 120-unit wheel step. Notched wheels respond immediately.
- **PlayTools:** window and display adjustments can stay enabled. The bridge
  restores Unity's pointer-lock preference when it recognizes the PlayTools
  override. The [optional source patch](patches/playtools-native-pointer-lock.patch)
  is only for older bridges. Physical capture, mouse look, menus and focus
  transitions with vanilla PlayCover still need testing.

## Development

~~~sh
sh tests/run.sh
python3 patch.py build --profile zzz
~~~

Builds go to `build/<profile-id>/`. Installer tests use synthetic apps and
mocked signing; window/view checks require WindowServer. See the
[porting guide](docs/porting.md), [optional fixture tests](docs/signatures.md#validation)
and [contributor guide](AGENTS.md).

## Diagnostics and license

Keep game binaries, metadata dumps, backups and logs out of Git. The bridge logs
setup, capture, cursor-lock changes and failures to
`Data/Documents/LogDir/NativeInputBridge.log` inside the app container, omitting
key identities and pointer coordinates.

Original project code and documentation are under the [MIT License](LICENSE),
which grants no rights to game code or assets. The optional PlayTools patch
retains its [upstream AGPL-3.0 license](patches/PlayTools-LICENSE).
