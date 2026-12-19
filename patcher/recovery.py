"""Read-only app inspection, backup checks, and recovery validation."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import subprocess

from . import backups, bridge_registry, luau
from .backups import digest, write_json
from .bridge_registry import LOAD_PATH, signature_directories
from .macho import executable_content, has_dylib
from .profiles import (PROFILE_ALIASES, instruction_patches, load_profile,
                       match_app, profile_paths, require)

ROOT = Path(__file__).resolve().parent.parent
LIBRARY = 'Frameworks/NativeInputBridge.dylib'


def app_paths(profile):
    binary = profile.get('framework_binary', profile['executable'])
    return binary, str(Path(binary).parent), profile['executable']


def profile_name(profile):
    return next((alias for alias, canonical in PROFILE_ALIASES.items()
                 if canonical == profile['id']), profile['id'])


def is_signature(relative):
    return relative.startswith('_CodeSignature/') or '/_CodeSignature/' in relative


def signature_entries(hashes):
    return {path: value for path, value in hashes.items() if is_signature(path)}


def read_state(state_path):
    try:
        state = json.loads(state_path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Couldn't read saved patch information at {state_path}: {error}") from error
    require(isinstance(state, dict), f"Saved patch information at {state_path} has an unexpected format.")
    return state


def local_directory(profile):
    return ROOT / '.local' / profile['id']


def original_binary(app, profile, local):
    binary, _, _ = app_paths(profile)
    return backups.read_original(app / binary, local / 'original' / binary, profile['original_sha256'])


def save_state(state, local):
    write_json(local / 'state.json', state)


def signature_hashes(app):
    root = app / '_CodeSignature'
    require(root.is_dir() and not root.is_symlink(), 'Missing app signature resources: _CodeSignature')
    return bridge_registry.signature_hashes(app)


def begin_change(state, profile, local, planned):
    binary, _, main = app_paths(profile)
    recovery = state.setdefault('recovery', {})
    signature_paths = {p for p in set(state['original']) | set(state.get('installed', {})) | set(planned)
                       if is_signature(p)}
    for relative in (binary, main, LIBRARY, *sorted(signature_paths)):
        values = recovery.setdefault(relative, [])
        for expected in (state['original'].get(relative), state.get('installed', {}).get(relative), planned.get(relative)):
            if expected not in values:
                values.append(expected)
    state['status'] = 'prepared'
    save_state(state, local)


def check_binary_path(app, binary):
    require((app / binary).resolve() == app.resolve() / binary, 'Unexpected link in binary path')


def check_backup(backup, original, profile):
    binary, _, main = app_paths(profile)
    require(original.get(main), 'The saved original executable hash is missing.')
    for relative, expected in original.items():
        if relative == binary and binary != main:
            continue  # The framework is verified separately after reconstruction.
        source = backup / relative
        require(expected and source.is_file() and digest(source) == expected,
                f'Original backup changed: the saved original file {relative} is missing or has changed.')
    require(signature_hashes(backup) == signature_entries(original), 'Original backup signatures changed')


def check_recoverable(app, state, profile, local):
    """Verify backups and record the live files that restore may replace."""
    binary, _, main = app_paths(profile)
    require(state.get('app') == str(app) and state.get('profile') == profile['id'],
            'The saved backup belongs to a different app or profile.')
    require(state.get('original', {}).get(binary) == profile['original_sha256'],
            'The saved original binary does not match this profile.')
    live = {}
    for scope, path, _, record in luau.saved_packs(app, profile, state):
        if luau.evicted(profile, scope, path):
            continue
        live[path] = digest(path) if path.is_file() else None
        require(live[path] in (record['original'], record['patched']),
                f'Cannot recover changed Luau pack: {path.name}')
    check_binary_path(app, binary)
    check_backup(local / 'original', state['original'], profile)
    try:
        registry = bridge_registry.load(app, profile['bundle_id'], profile['version'], main, create=False,
                                        allow_resign=binary != main)
        if registry is None:
            # Only a fully verified pre-registry install can establish a baseline.
            require(state['status'] == 'installed', 'Missing registry for interrupted installation')
            registry = check_installed(app, state, profile)
    except RuntimeError as error:
        if 'Unrecognized signature' in str(error):
            raise
        raise RuntimeError('Cannot recover: a game file does not match a recorded original or patched file. No files were changed.') from error
    known_paths = set(state['original']) | set(state.get('installed', {})) | set(state.get('recovery', {}))
    for relative in known_paths | {binary, LIBRARY}:
        if relative == main or is_signature(relative):
            continue
        target = app / relative
        actual = live[target] = digest(target) if target.is_file() else None
        known = list(state.get('recovery', {}).get(relative, []))
        known += [state['original'].get(relative), state.get('installed', {}).get(relative)]
        require(actual in known and (actual is not None or relative == LIBRARY),
                f'Cannot recover {relative}: it does not match a recorded original or patched file. No files were changed.')
    return original_binary(app, profile, local), registry, live


def check_staging_inputs(live):
    # The registry checks the executable and signatures separately at commit time.
    for path, expected in live.items():
        require(not path.is_symlink(), f'Unexpected link while staging: {path.name}')
        unchanged = not path.exists() if expected is None else path.is_file() and digest(path) == expected
        require(unchanged,
                f'{path.name} changed while staging. No files were replaced.')


def read_app_info(app):
    require(app.is_dir(), f'Game app not found: {app}')
    info_path = app / 'Info.plist'
    try:
        return plistlib.loads(info_path.read_bytes())
    except (OSError, plistlib.InvalidFileException, ValueError) as error:
        raise RuntimeError(f"Couldn't read game details from {info_path}: {error}") from error


def patch_instructions(original, profile):
    patches = instruction_patches(profile)
    before = memoryview(original)
    binary = bytearray(original)
    for offset, expected, replacement in patches:
        require(before[offset:offset + len(expected)] == expected,
                f'Unexpected instructions at {offset:#x}')
        binary[offset:offset + len(expected)] = replacement
    require(len(binary) == len(before), 'Patch changed binary length')
    # Compare untouched ranges without allocating framework-sized slices.
    cursor = 0
    for offset, expected, replacement in sorted(patches):
        require(binary.startswith(before[cursor:offset], cursor), 'Unintended patch change')
        require(binary[offset:offset + len(expected)] == replacement, 'Patch failed')
        cursor = offset + len(expected)
    require(binary.startswith(before[cursor:], cursor), 'Unintended trailing change')
    return binary


def check_installed(app, state, profile):
    require(state.get('profile', profile['id']) == profile['id'], 'Installation profile mismatch')
    binary, _, main = app_paths(profile)
    require(state.get('original', {}).get(binary) == profile['original_sha256'],
            'Profile does not match the recorded original binary')
    require(state.get('app') == str(app), 'Backup belongs to a different app')
    installed = state.get('installed')
    require(isinstance(installed, dict) and all(installed.get(p) for p in (main, binary, LIBRARY)),
            'The installed file record is incomplete. Check the saved state before continuing.')
    check_binary_path(app, binary)
    require((app / main).is_file() and os.access(app / main, os.X_OK),
            'The game executable is missing or cannot be run. Cannot confirm a working patch.')

    def files_match(skip_registered):
        for relative, expected in installed.items():
            if skip_registered and (relative == main or is_signature(relative)):
                continue
            require((app / relative).is_file() and digest(app / relative) == expected,
                    'A game file changed after patching. It may be from a game update; no files were changed.')

    try:
        registry = bridge_registry.load(app, profile['bundle_id'], profile['version'], main, create=False,
                                        allow_resign=binary != main)
        registered = registry is not None
        if not registered:
            require(binary != main, 'Missing executable baseline for this install.')
            # Check every file before recording a registry baseline from the live app.
            files_match(skip_registered=False)
            require(signature_hashes(app) == signature_entries(installed), 'Unrecognized signature resources were found.')
            registry = bridge_registry.load(app, profile['bundle_id'], profile['version'], main)
    except RuntimeError as error:
        if 'Unrecognized signature' in str(error):
            raise
        raise RuntimeError('A game file changed after patching. It may be from a game update; no files were changed.') from error
    require(not registry.get('pending'), 'A bridge install was interrupted; run restore to finish recovery.')
    require(bridge_registry.OWNER in registry.get('owners', {}), 'The input bridge is not registered as installed.')
    require(has_dylib((app / main).read_bytes(), LOAD_PATH), 'The input bridge load command is missing.')
    for scope, path, _, record in luau.saved_packs(app, profile, state):
        if luau.evicted(profile, scope, path):
            continue
        allowed = {record['patched']}
        if scope == 'download' and profile.get('luau_discovery'):
            allowed.add(record['original'])  # The downloader may refresh the original.
        require(path.is_file() and digest(path) in allowed, 'Installed Luau resource changed')
    if registered:
        # The registry has already validated the executable and signatures.
        files_match(skip_registered=True)
    return registry


def original_executable(app, profile, state, local):
    main = profile['executable']
    expected = state['original'].get(main)
    live = (app / main).read_bytes()
    if (hashlib.sha256(live).hexdigest() == expected and
            signature_hashes(app) == signature_entries(state['original'])):
        return True
    backup = local / 'original' / main
    if not backup.is_file() or digest(backup) != expected:
        return False
    try:
        if executable_content(live) != executable_content(backup.read_bytes()):
            return False
    except RuntimeError:
        return False
    return subprocess.run(['/usr/bin/codesign', '--verify', '--strict', str(app)],
                          capture_output=True).returncode == 0


def applied_profile(app, info):
    applied = []
    changed = []
    for path in profile_paths(ROOT):
        profile = load_profile(path.stem)
        if not match_app(profile, info):
            continue
        local = local_directory(profile)
        state_path = local / 'state.json'
        if not state_path.exists():
            continue
        state = read_state(state_path)
        if state.get('app') != str(app):
            continue
        if state.get('status') in ('prepared', 'restoring'):
            changed.append((profile, state, local, state['status']))
        elif state.get('status') == 'installed':
            binary, _, main = app_paths(profile)
            if not (app / LIBRARY).exists():
                if ((app / main).is_file() and os.access(app / main, os.X_OK) and
                        (app / binary).is_file() and digest(app / binary) == profile['original_sha256'] and
                        original_executable(app, profile, state, local)):
                    continue
                changed.append((profile, state, local, 'changed'))
                continue
            try:
                check_installed(app, state, profile)
            except RuntimeError:
                changed.append((profile, state, local, 'changed'))
            else:
                applied.append((profile, state, local, 'installed'))
    # Reinstalling and choosing another variant can leave a stale installed record.
    # Only a fully verified install supersedes it. Interrupted writes still block.
    if applied:
        changed = [entry for entry in changed if entry[3] != 'changed']
    matches = applied + changed
    require(len(matches) <= 1,
            'More than one profile matches the game files. No changes were made; inspect the saved profile folders under .local before continuing.')
    return matches[0] if matches else None


def unpatched_state(app, app_info, profile):
    require((app / profile['executable']).is_file() and os.access(app / profile['executable'], os.X_OK),
            'The game executable is missing or cannot be run. Cannot confirm an unpatched app.')
    candidates = [profile] + [load_profile(path.stem) for path in profile_paths(ROOT)
                              if path.stem != profile['id']]
    for candidate in candidates:
        if not match_app(candidate, app_info):
            continue
        record = local_directory(candidate) / 'state.json'
        if record.exists():
            saved = read_state(record)
            if saved.get('app') == str(app) and saved.get('status') == 'restored':
                require(original_executable(app, candidate, saved, record.parent),
                        'The game executable differs from its saved original. Cannot confirm an unpatched app.')
    require(not (app / LIBRARY).exists() and
            not has_dylib((app / profile['executable']).read_bytes(), LOAD_PATH) and
            digest(app / app_paths(profile)[0]) == profile['original_sha256'],
            'The game has modified files but no saved patch information. Cannot determine patch status safely.')
    return {'app': str(app), 'status': 'unpatched'}


