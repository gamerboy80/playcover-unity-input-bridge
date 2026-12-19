"""Command-line interface and status formatting for patch.py."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from . import installer, recovery
from .profiles import (AUTO_ALIASES, DEFAULT_PROFILE, NoMatchingProfile,
                       load_profile, profile_paths, require, select_profile)


def print_details(profile, app, local):
    print(f'Profile ID: {profile["id"]}')
    print(f'App location: {app}')
    print(f'Backup location: {local}')
    for kind in ('keyboard_mouse', 'trackpad'):
        print(f'{kind.replace("_", "/")} notes: {profile["validation"][kind]}')


def print_status(state, profile, local, verbose=False):
    name = recovery.profile_name(profile)
    labels = {
        'installed': f'Patched ({name})',
        'restored': 'Unpatched',
        'unpatched': 'Unpatched',
        'prepared': 'The installation may not have finished.',
        'restoring': 'Restore was interrupted; run restore again to finish.',
        'changed': f'Needs attention ({name}); installed files have changed.',
    }
    print(f'{profile["game"]} {profile["version"]}')
    print(f'Status: {labels.get(state["status"], "Unknown status. Use --verbose for details.")}')
    if state['status'] == 'installed':
        print('Original files are saved so you can restore them later.')
    elif state['status'] == 'restored':
        print('A backup copy is still saved.')
    elif state['status'] == 'prepared':
        print('Keep the backup. Check the game before trying to install again.')
    if verbose:
        print_details(profile, state['app'], local)


def main():
    parser = argparse.ArgumentParser(
        description='Build and manage native keyboard and mouse input support for supported PlayCover games.',
        epilog='Examples:\n'
               '  python3 patch.py profiles\n'
               '  python3 patch.py apply --profile hsr\n'
               "  python3 patch.py status --app '/path/to/Honkai: Star Rail.app'\n"
               "  python3 patch.py restore --app '/path/to/Honkai: Star Rail.app'",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        'command', choices=['profiles', 'resolve', 'build', 'apply', 'install', 'update', 'restore', 'status'],
        help='profiles: list games; resolve: detect mappings without changing the app; build: compile; apply/install: install a profile; update: rebuild and reapply it; restore: undo it; status: check it')
    parser.add_argument(
        '--profile',
        help='Profile name or ID (see profiles). Defaults to ZZZ; --app selects a matching regular profile automatically. Choose test profiles explicitly.')
    parser.add_argument(
        '--app', type=Path,
        help='Path to the game .app bundle (uses the standard PlayCover location if omitted)')
    parser.add_argument(
        '--json', action='store_true',
        help='Print status as JSON (only applies to the status command)')
    parser.add_argument(
        '--verbose', action='store_true',
        help='Show profile IDs, file locations and technical notes')
    args = parser.parse_args()
    if args.command == 'apply':
        args.command = 'install'
    if args.json and args.command != 'status':
        parser.error('--json can only be used with the status command')
    if args.command == 'profiles':
        print('Available profiles and apply commands:')
        profiles = [load_profile(path.stem) for path in profile_paths(recovery.ROOT)]
        profiles.sort(key=lambda item: (item['bundle_id'], item['version'], item.get('test_only', False)))
        for profile in profiles:
            label = ' (test profile — experimental)' if profile.get('test_only') else ' (regular profile)'
            print(f'- {profile["game"]} {profile["version"]}{label}')
            if args.verbose:
                print(f'  Profile ID: {profile["id"]}')
                print(f'  App ID: {profile["bundle_id"]}')
            print(f'  Apply: python3 patch.py apply --profile {recovery.profile_name(profile)}')
        print("Add --app '/path/to/Game.app' if the game isn't in PlayCover's default location.")
        return
    app = args.app.expanduser().resolve() if args.app else None
    app_info = recovery.read_app_info(app) if app else None
    if args.command == 'resolve':
        require(app is not None, "Include --app '/path/to/Game.app' to detect its input mappings.")
        source = installer.app_template(app_info, args.profile)
        installer.resolve_app_profile(app, app_info, source)
        return
    profile = None
    if app is None:
        profile = load_profile(args.profile or DEFAULT_PROFILE)
        app = (installer.PLAYCOVER_APPS / (profile['bundle_id'] + '.app')).resolve()
        if args.command != 'build':
            app_info = recovery.read_app_info(app)
    if args.command in ('install', 'update'):
        require(not (app / installer.ZZZ_PLUGIN).exists(), 'Remove ZZZDesktopInput from PlayCover Custom Plugins first.')
    local = detected = detected_status = None
    if args.command in ('status', 'restore', 'update'):
        detected = recovery.applied_profile(app, app_info)
    if detected and args.profile is None:
        profile, state, local, detected_status = detected
    elif app_info is not None:
        requested = args.profile if args.app else args.profile or DEFAULT_PROFILE
        try:
            profile = select_profile(app_info, requested)
        except NoMatchingProfile:
            if args.command != 'install' or (args.profile is not None and args.profile not in AUTO_ALIASES):
                raise
            profile = installer.resolve_app_profile(app, app_info, installer.app_template(app_info, requested))
        if detected:
            active_profile, state, local, detected_status = detected
            if args.command in ('restore', 'update') and active_profile['id'] != profile['id']:
                raise RuntimeError(
                    f'{recovery.profile_name(active_profile)} is active, not {recovery.profile_name(profile)}. '
                    'Rerun without --profile and include --app to act on the active profile.')
            profile = active_profile
    if local is None:
        local = recovery.local_directory(profile)
    if args.command != 'status':
        print(f'{profile["game"]} {profile["version"]}')
        if profile.get('test_only'):
            print('This is an experimental test profile; some game features may not work as expected.')
        if args.verbose:
            print_details(profile, app, local)
    if args.command == 'build':
        installer.build(profile)
    elif args.command == 'install':
        installer.install(app, profile, local)
    elif args.command == 'status':
        if detected:
            state = dict(state, status=detected_status)
        else:
            state = recovery.unpatched_state(app, app_info, profile)
        if args.json:
            print(json.dumps(state, indent=2))
        else:
            print_status(state, profile, local, args.verbose)
    elif args.command in ('restore', 'update') and detected is not None:
        require(detected_status == 'installed' or
                (args.command == 'restore' and detected_status in ('prepared', 'restoring', 'changed')),
                'The saved install is incomplete or its files changed. No update or restore was made; run status --verbose for details.')
        if args.command == 'restore':
            installer.restore(app, state, profile, local)
        else:
            installer.update(app, state, profile, local)
    else:
        raise RuntimeError('No patched profile is active for this game. Run status to check it.')




def run_cli():
    try:
        with installer.installer_lock():
            main()
    except subprocess.CalledProcessError as error:
        command = Path(error.cmd[0]).name if isinstance(error.cmd, (list, tuple)) else str(error.cmd)
        if command == 'codesign':
            message = f'macOS could not sign or verify the app (exit status {error.returncode}). See the signing output above.'
        elif command == 'sh':
            message = f'The bridge build failed (exit status {error.returncode}). See the build output above.'
        else:
            message = f"The required tool '{command}' stopped with exit status {error.returncode}. See the output above."
        print(f'Error: {message}', file=sys.stderr)
        raise SystemExit(1)
    except (RuntimeError, OSError) as error:
        print(f'Error: {error}', file=sys.stderr)
        raise SystemExit(1)
