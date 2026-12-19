#!/usr/bin/env python3
"""Profile-locked native desktop input patch; local backups never enter Git."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from profiles import (AUTO_ALIASES, DEFAULT_PROFILE, PROFILE_ALIASES, NoMatchingProfile, generate_header, instruction_patches,
                      load_profile, match_app, require, select_profile, profile_paths, verify_unreal_image)
import bridge_registry
import backups
import luau
from backups import digest, write_json
from bridge_registry import LOAD_PATH, signature_directories
from macho import Image, has_dylib, executable_content

ROOT = Path(__file__).resolve().parent
PLAYCOVER_APPS = Path.home() / 'Library/Containers/io.playcover.PlayCover/Applications'
LIBRARY = 'Frameworks/NativeInputBridge.dylib'
ZZZ_PLUGIN = 'Frameworks/UserPlugins/ZZZDesktopInput.dylib'


@contextmanager
def installer_lock():
    # Serialize the manager and CLI even during the build and backup steps.
    fd = os.open(ROOT, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('Another patch operation is running. Wait for it to finish and retry.') from error
        yield
    finally:
        os.close(fd)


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


def run(*args):
    try:
        subprocess.run(args, check=True)
    except FileNotFoundError as error:
        tool = Path(args[0]).name
        raise RuntimeError(f"Required tool '{tool}' was not found. Install Xcode Command Line Tools and try again.") from error


def save_state(state, local):
    write_json(local / 'state.json', state)


def replace_file(source, target):
    fd, name = tempfile.mkstemp(prefix=target.name + '.zzz-', dir=target.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        shutil.copy2(source, temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def replace_signature(source, target):
    require(not source.is_symlink() and not target.is_symlink(), 'Unexpected link in signature directory')
    target.mkdir(exist_ok=True)
    for file in source.iterdir():
        require(file.is_file(), 'Unexpected signature directory')
        replace_file(file, target / file.name)
    for file in target.iterdir():
        if not (source / file.name).exists():
            require(file.is_file(), 'Unexpected signature resource')
            file.unlink()


def replace_all_signatures(source_app, target_app):
    source_dirs = signature_directories(source_app)
    for relative in sorted(source_dirs):
        replace_signature(source_app / relative, target_app / relative)
    for relative in sorted(signature_directories(target_app) - source_dirs):
        shutil.rmtree(target_app / relative)


def copy_all_signatures(source_app, target_app):
    for relative in sorted(signature_directories(source_app)):
        shutil.copytree(source_app / relative, target_app / relative)


def signature_hashes(app):
    root = app / '_CodeSignature'
    require(root.is_dir() and not root.is_symlink(), 'Missing app signature resources: _CodeSignature')
    return bridge_registry.signature_hashes(app)


def clone_app(app, destination):
    # The clone keeps signing off the live app and uses APFS copy-on-write.
    run('/bin/cp', '-cR', str(app), str(destination))


def sign_app(staged):
    run('/usr/bin/codesign', '--force', '--sign', '-', '--preserve-metadata=entitlements', str(staged))
    run('/usr/bin/codesign', '--verify', '--strict', str(staged))


def closed(profile):
    executable = profile['executable']
    # pgrep matches the kernel's process name, which macOS truncates to 15 bytes.
    pattern = executable[:15] if len(executable.encode('utf-8')) > 15 else executable
    result = subprocess.run(['/usr/bin/pgrep', '-x', pattern], capture_output=True)
    require(result.returncode in (0, 1),
            f'Could not check whether {profile["game"]} is running: ' +
            result.stderr.decode(errors='replace').strip())
    if result.returncode == 0 and pattern != executable:
        pids = [pid for pid in result.stdout.decode(errors='replace').split() if pid.isdigit()]
        if pids:
            ps = subprocess.run(['/bin/ps', '-p', ','.join(pids), '-o', 'comm='], capture_output=True)
            require(ps.returncode in (0, 1),
                    f'Could not check whether {profile["game"]} is running: ' +
                    ps.stderr.decode(errors='replace').strip())
            running = any(Path(line.strip()).name == executable
                          for line in ps.stdout.decode(errors='replace').splitlines() if line.strip())
            require(not running, f'Quit {profile["game"]} before changing its files.')
        return
    require(result.returncode == 1, f'Quit {profile["game"]} before changing its files.')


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


def patch_revision(profile):
    """Fingerprint the local bridge sources, generated settings and patch plans."""
    root = Path(__file__).resolve().parent
    source = root / 'src'
    engine = source / profile['bridge']['backend'].split('-')[0]
    files = [root / 'build.sh', engine / 'NativeInputBridge.m']
    files.extend(sorted(engine.glob('*.h')))
    files.extend(sorted((source / 'host').glob('*.h')))
    if profile.get('luau_discovery'):
        files.extend([root / 'luau.py', root / 'luau_resolver.py'])
    inputs = [generate_header(profile), profile['patches'], profile.get('luau'),
              [(path.name, digest(path)) for path in files]]
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def build(profile):
    print(f'Building the input bridge for {profile["game"]} {profile["version"]}...', flush=True)
    run('/bin/sh', str(ROOT / 'build.sh'), profile['id'])


def resolve_app_profile(app, info, source):
    """Resolve a new exact-build profile, retaining its evidence for update/restore."""
    from signatures import resolve_profile
    require(info.get('CFBundleIdentifier') == source['bundle_id'] and
            info.get('CFBundleExecutable') == source['executable'], 'The signature template belongs to a different game.')
    version = info.get('CFBundleShortVersionString', '')
    require(isinstance(version, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', version), 'The game has an invalid version identifier.')
    contract_path = ROOT / 'signatures' / (source['bundle_id'] + '.json')
    require(contract_path.is_file(), 'Automatic version detection is not available for this game yet. Use a profile for its exact version.')
    framework = app / source['framework_binary']
    active = applied_profile(app, info)
    if active:
        installed, state, local, status = active
        require(status == 'installed', 'Restore or repair the active patch before resolving a version.')
        check_installed(app, state, installed)
        original_bytes = original_binary(app, installed, local)
    else:
        require(not has_dylib((app / source['executable']).read_bytes(), LOAD_PATH) and not (app / LIBRARY).exists(),
                'An input bridge is present without a verified active profile. Run status --verbose before resolving this app.')
        original_bytes = framework.read_bytes()
    metadata = app / 'Data/Managed/Metadata/global-metadata.dat'
    require(metadata.is_file() and metadata.stat().st_size <= 512 * 1024 * 1024, 'Game metadata is missing or too large.')
    print('Finding input methods and checking their signatures and object layouts...', flush=True)
    profile = resolve_profile(original_bytes, metadata.read_bytes(), source,
                              json.loads(contract_path.read_text()), version)
    if profile.get('luau_discovery'):
        # Cache only the bundled mapping in a generated profile. Downloads have
        # their own version lifecycle and are resolved again during staging.
        saved = {}
        if active:
            saved['luau'] = {scope + ':' + path.name: dict(record, rule=rule)
                             for scope, path, rule, record in luau.saved_packs(app, installed, state)}
        for scope, _, rule, _ in luau.plans(app, profile, saved):
            if scope == 'bundle':
                profile.setdefault('luau', {})[scope] = rule
        profile['luau'].pop('download', None)
    revision = profile['resolution']['contract_sha256'][:12]
    suffix = f'-platform-pc-settings-auto-{revision}-test' if source.get('test_only') else f'-auto-{revision}'
    profile['id'] = f'{source["bundle_id"]}-{version}{suffix}'
    directory = ROOT / '.local' / 'profiles'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (profile['id'] + '.json')
    if path.exists():
        require(json.loads(path.read_text()) == profile, 'The saved automatic profile differs from this resolution. Keep it and its backups for inspection.')
    else:
        write_json(path, profile)
    print(f'Found and verified the required input mappings for {source["game"]} {version}.')
    print('This build still needs a physical keyboard, mouse and menu check.')
    print(f'Saved profile: {profile["id"]}')
    return profile


def app_template(info, requested=None):
    if requested:
        return load_profile(requested)
    candidates = [load_profile(path.stem) for path in profile_paths(ROOT)]
    candidates = [p for p in candidates if not p.get('test_only') and not p.get('resolution') and
                  p['bundle_id'] == info.get('CFBundleIdentifier') and p['executable'] == info.get('CFBundleExecutable')]
    require(candidates, 'No input signature template is available for this game.')
    return max(candidates, key=lambda p: tuple(int(v) for v in re.findall(r'\d+', p['version'])))


def stage_framework(staged, profile, local, original):
    binary, framework_path, _ = app_paths(profile)
    framework = staged / framework_path
    check_binary_path(staged, binary)
    replace_signature(local / 'original' / framework_path / '_CodeSignature', framework / '_CodeSignature')
    (staged / binary).write_bytes(patch_instructions(original, profile))
    run('/usr/bin/codesign', '--force', '--sign', '-', str(framework))
    run('/usr/bin/codesign', '--verify', '--strict', str(framework))


def _apply_staged(app, state, profile, local, registry, original, revision, status_message=None):
    binary, _, main = app_paths(profile)
    with tempfile.TemporaryDirectory(dir=app.parent) as tmp:
        staged = Path(tmp) / app.name
        clone_app(app, staged)
        current = state['installed'] or state['original']
        live = {app / binary: current[binary], app / LIBRARY: current.get(LIBRARY)}
        resources, records = luau.stage(app, staged, Path(tmp), profile, state, live=live)
        staged_main = staged / main
        executable = bridge_registry.compose(registry, bridge_registry.OWNERS)
        if binary == main:
            require(registry['base_sha256'] == profile['original_sha256'],
                    'The registered executable differs from the reviewed original.')
            verify_unreal_image(Image(original), profile)
            executable = patch_instructions(executable, profile)
        else:
            stage_framework(staged, profile, local, original)
        staged_main.write_bytes(executable)
        shutil.copystat(app / main, staged_main)
        replace_file(ROOT / 'build' / profile['id'] / 'NativeInputBridge.dylib', staged / LIBRARY)
        sign_app(staged)
        planned = {path: digest(staged / path) for path in {binary, main, LIBRARY}}
        planned.update(signature_hashes(staged))
        check_binary_path(app, binary)
        check_staging_inputs(live)
        if binary != main:
            backups.write_diff(local / 'original' / binary, original,
                               [app / binary, staged / binary], profile['original_sha256'])
        if records:
            state['luau'] = records
        begin_change(state, profile, local, planned)
        bridge_registry.begin(registry, bridge_registry.OWNERS, staged)
        try:
            if status_message:
                print(status_message, flush=True)
            for source, target in resources:
                replace_file(source, target)
            if binary != main:
                replace_file(staged / binary, app / binary)
            replace_file(staged / main, app / main)
            replace_file(staged / LIBRARY, app / LIBRARY)
            replace_all_signatures(staged, app)
            require(all(digest(app / path) == expected for path, expected in planned.items()),
                    'Installed files differ from the staged patch.')
            state['profile'] = profile['id']
            state['revision'] = revision
            state['installed'] = planned
            state['status'] = 'installed'
            state.pop('recovery', None)
            save_state(state, local)
            bridge_registry.finish(registry, app)
        except BaseException:
            restore(app, state, profile, local)
            raise


def install_state(app, profile, original):
    return {'profile': profile['id'], 'app': str(app), 'original': original, 'installed': {}, 'status': 'restored'}


def saved_backup(app, profile, local, registry):
    """Validate an earlier backup and carry over any installed Luau packs."""
    binary, framework, _ = app_paths(profile)
    backup = local / 'original'
    state_path = local / 'state.json'
    require(state_path.is_file() and backup.is_dir(),
            'The saved backup is incomplete. Keep it and run status --verbose before changing the game.')
    saved = read_state(state_path)
    require(saved.get('app') == str(app) and saved.get('profile') == profile['id'],
            'The saved backup belongs to a different app or profile.')
    require(saved.get('status') in ('restored', 'installed'),
            f'{profile_name(profile)} has an unfinished setup. Run status --verbose before trying again.')
    original = saved.get('original')
    require(isinstance(original, dict) and original.get(binary) == profile['original_sha256'],
            'The saved original files do not match this profile.')
    original_bytes = original_binary(app, profile, local)
    require((backup / framework / '_CodeSignature').is_dir() and (backup / '_CodeSignature').is_dir(),
            'The saved app signatures are missing. Keep this backup and inspect it before continuing.')
    check_backup(backup, original, profile)
    require(set(signature_hashes(app)) == set(registry['current']['signatures']),
            'The game signatures differ from the registered app state. No files were changed.')
    state = install_state(app, profile, original)
    if saved['status'] == 'installed' and saved.get('luau'):
        state['luau'] = saved['luau']
    return state, original_bytes


def new_backup(app, profile, local):
    """Save the executable, signatures and any framework diff."""
    binary, _, main = app_paths(profile)
    original_bytes = (app / binary).read_bytes()
    local.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.backup-', dir=local.parent) as tmp:
        saved = Path(tmp) / 'saved'
        backup = saved / 'original'
        backup.mkdir(parents=True)
        if binary != main:
            backups.write_diff(backup / binary, original_bytes, [], profile['original_sha256'])
        shutil.copy2(app / main, backup / main)
        copy_all_signatures(app, backup)
        original = {binary: profile['original_sha256'], main: digest(backup / main), **signature_hashes(backup)}
        require(original[binary] == profile['original_sha256'], 'Original binary changed during backup')
        state = install_state(app, profile, original)
        save_state(state, saved)
        if local.exists():
            require(not any(local.iterdir()), 'The backup folder contains unrecognized files. No files were changed.')
            local.rmdir()
        saved.rename(local)
    return state, original_bytes


def install(app, profile, local):
    binary, _, main = app_paths(profile)
    closed(profile)
    info = read_app_info(app)
    require(match_app(profile, info),
            f'This app does not match the selected {profile["game"]} {profile["version"]} profile.')
    require(os.access(app / main, os.X_OK),
            'The game app is missing its executable file permission. Reinstall the app in PlayCover, then try again.')
    active = applied_profile(app, info)
    if active:
        active_profile, active_state, active_local, active_status = active
        app_option = f'--app {shlex.quote(str(app))}'
        if active_status == 'installed' and active_profile['id'] == profile['id']:
            raise RuntimeError(
                f'{profile_name(profile)} is already applied. Run `python3 patch.py update {app_option}` to update it, '
                f'or `python3 patch.py restore {app_option}` to remove it.')
        if active_status != 'installed':
            raise RuntimeError(
                f'{profile_name(active_profile)} needs attention before another profile can be applied. '
                'Run status --verbose to inspect it.')
        require(active_profile['original_sha256'] == profile['original_sha256'],
                'The selected profile targets a different game binary. No files were changed.')
        try:
            answer = input(
                f'Restore {profile_name(active_profile)} and apply {profile_name(profile)} '
                f'for {profile["game"]}? [y/N] ')
        except (EOFError, KeyboardInterrupt):
            answer = ''
        if answer.strip().lower() not in ('y', 'yes'):
            print('Profile switch cancelled. No files were changed.')
            return
        restore(app, active_state, active_profile, active_local)

    check_binary_path(app, binary)
    require(digest(app / binary) == profile['original_sha256'],
            'These game files do not match the selected profile. Restore the original game files or choose a profile for this exact version.')
    require(not (app / LIBRARY).exists(),
            'An input bridge is already present in this app. Run status or restore before installing again.')
    try:
        registry = bridge_registry.load(app, profile['bundle_id'], profile['version'], main,
                                        allow_reinstall=True)
    except RuntimeError as error:
        raise RuntimeError('The game signatures differ or the main executable changed outside a registered bridge install. No files were changed.') from error
    require(not registry.get('pending'),
            'A bridge install was interrupted. Run restore or status before installing another patch.')
    require(not bridge_registry.owners_in((app / main).read_bytes()),
            'The input bridge is already present but has no active profile record. Run status --verbose before changing the game.')

    has_backup = (local / 'state.json').exists() or (local / 'original').exists()
    if has_backup:
        state, original_bytes = saved_backup(app, profile, local, registry)
    revision = patch_revision(profile)
    build(profile)
    print('Using the saved backup of the original game files...' if has_backup
          else 'Saving a backup of the original game files...', flush=True)
    if not has_backup:
        state, original_bytes = new_backup(app, profile, local)
    _apply_staged(app, state, profile, local, registry, original_bytes, revision,
                  'Installing the bridge and checking the app signature...')
    print(f'Done. The input bridge is installed for {profile["game"]} {profile["version"]}.')
    print('Option+M toggles manual mouse capture. Escape releases it.')


def restore(app, state, profile, local):
    closed(profile)
    require(state.get('status') in ('installed', 'prepared', 'restoring'),
            f'{profile_name(profile)} is not currently patched, so there is nothing to restore. Run status to check the active profile.')
    original, registry, live = check_recoverable(app, state, profile, local)
    state['status'] = 'restoring'
    save_state(state, local)
    print(f'Restoring the original {profile["game"]} files...', flush=True)

    binary, framework, main = app_paths(profile)
    backup = local / 'original'
    if registry.get('pending'):
        bridge_registry.recover(registry, app)
    backup_main = (backup / main).read_bytes()
    restore_exact = (not bridge_registry.owners_in(backup_main) and
                     set(signature_hashes(backup)) == set(registry['current']['signatures']))
    with tempfile.TemporaryDirectory(dir=app.parent) as tmp:
        staged = Path(tmp) / app.name
        clone_app(app, staged)
        check_binary_path(staged, binary)
        if binary != main:
            (staged / binary).write_bytes(original)
        staged_main = staged / main
        staged_main.write_bytes(backup_main if restore_exact else bridge_registry.compose(registry, {}))
        shutil.copystat(app / main, staged_main)
        (staged / LIBRARY).unlink(missing_ok=True)
        resources, _ = luau.stage(app, staged, Path(tmp), profile, state, restoring=True)
        if restore_exact:
            replace_all_signatures(backup, staged)
        else:
            if binary != main:
                replace_signature(backup / framework / '_CodeSignature', staged / framework / '_CodeSignature')
            replace_signature(backup / '_CodeSignature', staged / '_CodeSignature')
        if binary == main:
            # Preserve the exact signed executable that identifies this build.
            run('/usr/bin/codesign', '--verify', '--strict', str(staged))
        else:
            # Plugin files may have been added or removed since the backup was signed.
            sign_app(staged)
        check_binary_path(app, binary)
        check_staging_inputs(live)
        bridge_registry.begin(registry, {}, staged)
        for source, target in resources:
            replace_file(source, target)
        if binary != main:
            replace_file(staged / binary, app / binary)
        replace_file(staged / main, app / main)
        (app / LIBRARY).unlink(missing_ok=True)
        replace_all_signatures(staged, app)
        bridge_registry.finish(registry, app)
    run('/usr/bin/codesign', '--verify', '--strict', str(app))
    state['status'] = 'restored'
    state.pop('recovery', None)
    save_state(state, local)
    print('Done. The original game files are restored. The backup is kept for future installs.')


def update(app, state, profile, local):
    closed(profile)
    require(state.get('status') == 'installed',
            f'{profile_name(profile)} is not currently patched, so there is nothing to update. Run status to check the active profile.')
    registry = check_installed(app, state, profile)
    original = original_binary(app, profile, local)
    revision = patch_revision(profile)
    build(profile)
    print('Updating the bridge and checking the app signature...', flush=True)
    _apply_staged(app, state, profile, local, registry, original, revision)
    print('Done. The input bridge is updated. Your original backup is unchanged.')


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


def print_details(profile, app, local):
    print(f'Profile ID: {profile["id"]}')
    print(f'App location: {app}')
    print(f'Backup location: {local}')
    for kind in ('keyboard_mouse', 'trackpad'):
        print(f'{kind.replace("_", "/")} notes: {profile["validation"][kind]}')


def print_status(state, profile, local, verbose=False):
    name = profile_name(profile)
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
        profiles = [load_profile(path.stem) for path in profile_paths(ROOT)]
        profiles.sort(key=lambda item: (item['bundle_id'], item['version'], item.get('test_only', False)))
        for profile in profiles:
            label = ' (test profile — experimental)' if profile.get('test_only') else ' (regular profile)'
            print(f'- {profile["game"]} {profile["version"]}{label}')
            if args.verbose:
                print(f'  Profile ID: {profile["id"]}')
                print(f'  App ID: {profile["bundle_id"]}')
            print(f'  Apply: python3 patch.py apply --profile {profile_name(profile)}')
        print("Add --app '/path/to/Game.app' if the game isn't in PlayCover's default location.")
        return
    app = args.app.expanduser().resolve() if args.app else None
    app_info = read_app_info(app) if app else None
    if args.command == 'resolve':
        require(app is not None, "Include --app '/path/to/Game.app' to detect its input mappings.")
        source = app_template(app_info, args.profile)
        resolve_app_profile(app, app_info, source)
        return
    profile = None
    if app is None:
        profile = load_profile(args.profile or DEFAULT_PROFILE)
        app = (PLAYCOVER_APPS / (profile['bundle_id'] + '.app')).resolve()
        if args.command != 'build':
            app_info = read_app_info(app)
    if args.command in ('install', 'update'):
        require(not (app / ZZZ_PLUGIN).exists(), 'Remove ZZZDesktopInput from PlayCover Custom Plugins first.')
    local = detected = detected_status = None
    if args.command in ('status', 'restore', 'update'):
        detected = applied_profile(app, app_info)
    if detected and args.profile is None:
        profile, state, local, detected_status = detected
    elif app_info is not None:
        requested = args.profile if args.app else args.profile or DEFAULT_PROFILE
        try:
            profile = select_profile(app_info, requested)
        except NoMatchingProfile:
            if args.command != 'install' or (args.profile is not None and args.profile not in AUTO_ALIASES):
                raise
            profile = resolve_app_profile(app, app_info, app_template(app_info, requested))
        if detected:
            active_profile, state, local, detected_status = detected
            if args.command in ('restore', 'update') and active_profile['id'] != profile['id']:
                raise RuntimeError(
                    f'{profile_name(active_profile)} is active, not {profile_name(profile)}. '
                    'Rerun without --profile and include --app to act on the active profile.')
            profile = active_profile
    if local is None:
        local = local_directory(profile)
    if args.command != 'status':
        print(f'{profile["game"]} {profile["version"]}')
        if profile.get('test_only'):
            print('This is an experimental test profile; some game features may not work as expected.')
        if args.verbose:
            print_details(profile, app, local)
    if args.command == 'build':
        build(profile)
    elif args.command == 'install':
        install(app, profile, local)
    elif args.command == 'status':
        if detected:
            state = dict(state, status=detected_status)
        else:
            state = unpatched_state(app, app_info, profile)
        if args.json:
            print(json.dumps(state, indent=2))
        else:
            print_status(state, profile, local, args.verbose)
    elif args.command in ('restore', 'update') and detected is not None:
        require(detected_status == 'installed' or
                (args.command == 'restore' and detected_status in ('prepared', 'restoring', 'changed')),
                'The saved install is incomplete or its files changed. No update or restore was made; run status --verbose for details.')
        if args.command == 'restore':
            restore(app, state, profile, local)
        else:
            update(app, state, profile, local)
    else:
        raise RuntimeError('No patched profile is active for this game. Run status to check it.')


if __name__ == '__main__':
    try:
        with installer_lock():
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
