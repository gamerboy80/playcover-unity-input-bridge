"""Inventory for the macOS patch manager. All changes go through patch.py."""
import json
from pathlib import Path
import sys

from . import backups, installer, luau, recovery
from .profiles import NoMatchingProfile, load_profile, match_app, profile_paths, select_profile


def profile_details(profile, app):
    local = recovery.local_directory(profile)
    record = local / 'state.json'
    backup = None
    if record.is_file() and recovery.read_state(record).get('app') == str(app) and (local / 'original').is_dir():
        backup = str(local)
    return dict(id=profile['id'], test=profile.get('test_only', False),
                detected=bool(profile.get('resolution')), backup=backup,
                keyboard=profile['validation']['keyboard_mouse'], trackpad=profile['validation']['trackpad'])


def update_status(app, profile, state):
    if profile.get('luau_discovery'):
        directory = luau.directory(app, profile, 'download')
        if any(directory.glob('*.bytes')):
            name = luau.panel_entry(directory)[0]
            path = luau.pack_path(directory, name)
            if not any(saved == path and backups.digest(path) == record['patched']
                       for _, saved, _, record in luau.saved_packs(app, profile, state)):
                return 'scripts'
    if not state.get('revision'):
        return 'unknown'
    return 'current' if state['revision'] == installer.patch_revision(profile) else 'changed'


def inspect_game(game, app, info, candidates):
    active = recovery.applied_profile(app, info)
    if active:
        profile, state, _, status = active
        game.update(status=status, profiles=[profile_details(profile, app)])
        if status == 'installed':
            game['update'] = update_status(app, profile, state)
        return

    # Test variants are offered for explicit selection only.
    choices = [p for p in candidates if match_app(p, info) and p.get('test_only') and not p.get('resolution')]
    try:
        choices.insert(0, select_profile(info))
    except NoMatchingProfile:
        if not choices:
            game['status'] = 'unsupported'
            game['canResolve'] = (any(not p.get('test_only') for p in candidates) and
                                  (recovery.ROOT / 'signatures' / (candidates[0]['bundle_id'] + '.json')).is_file())
            return
    game['profiles'] = [profile_details(p, app) for p in choices]
    recovery.unpatched_state(app, info, choices[0])
    game['status'] = 'unpatched'


def inventory(extra):
    profiles = [load_profile(path.stem) for path in profile_paths()]
    games = []
    custom = {Path(path).resolve() for path in extra}
    paths = set(custom)
    if installer.PLAYCOVER_APPS.is_dir():
        paths.update(path.resolve() for path in installer.PLAYCOVER_APPS.iterdir() if path.suffix == '.app')
    for app in sorted(paths):
        game = dict(path=str(app), name=app.stem, version='', status='error', profiles=[], plugin=False)
        try:
            info = recovery.read_app_info(app)
            candidates = [p for p in profiles if p['bundle_id'] == info.get('CFBundleIdentifier')
                          and p['executable'] == info.get('CFBundleExecutable')]
            if not candidates:
                if app not in custom:
                    continue
                raise RuntimeError('No patch profile is available for this application.')
            game.update(name=candidates[0]['game'], version=str(info.get('CFBundleShortVersionString', '')),
                        plugin=(app / installer.ZZZ_PLUGIN).exists())
            inspect_game(game, app, info, candidates)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as error:
            game['error'] = str(error)
        games.append(game)
    return sorted(games, key=lambda game: game['name'])


if __name__ == '__main__':
    try:
        with installer.installer_lock():
            print(json.dumps(inventory(sys.argv[1:])))
    except (OSError, RuntimeError) as error:
        raise SystemExit(str(error))
