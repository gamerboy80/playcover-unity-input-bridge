"""Installer locking, staging, signing, build, apply, update, and restore."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile

from . import backups, bridge_registry, luau, recovery
from .backups import digest
from .bridge_registry import LOAD_PATH, signature_directories
from .macho import Image, has_dylib
from .profiles import (generate_header, load_profile, match_app, profile_paths,
                       require, verify_unreal_image)

PLAYCOVER_APPS = Path.home() / 'Library/Containers/io.playcover.PlayCover/Applications'
ZZZ_PLUGIN = 'Frameworks/UserPlugins/ZZZDesktopInput.dylib'


@contextmanager
def installer_lock():
    # Serialize the manager and CLI even during the build and backup steps.
    fd = os.open(recovery.ROOT, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('Another patch operation is running. Wait for it to finish and retry.') from error
        yield
    finally:
        os.close(fd)


def run(*args):
    try:
        subprocess.run(args, check=True)
    except FileNotFoundError as error:
        tool = Path(args[0]).name
        raise RuntimeError(f"Required tool '{tool}' was not found. Install Xcode Command Line Tools and try again.") from error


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


def patch_revision(profile):
    """Fingerprint the local bridge sources, generated settings and patch plans."""
    root = Path(__file__).resolve().parent.parent
    source = root / 'src'
    engine = source / profile['bridge']['backend'].split('-')[0]
    files = [root / 'build.sh', engine / 'NativeInputBridge.m']
    files.extend(sorted(engine.glob('*.h')))
    files.extend(sorted((source / 'host').glob('*.h')))
    if profile.get('luau_discovery'):
        files.extend([root / 'patcher' / 'luau.py', root / 'patcher' / 'luau_resolver.py'])
    inputs = [generate_header(profile), profile['patches'], profile.get('luau'),
              [(path.name, digest(path)) for path in files]]
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def build(profile):
    print(f'Building the input bridge for {profile["game"]} {profile["version"]}...', flush=True)
    run('/bin/sh', str(recovery.ROOT / 'build.sh'), profile['id'])


def resolve_app_profile(app, info, source):
    """Resolve a new exact-build profile, retaining its evidence for update/restore."""
    from .signatures import resolve_profile
    require(info.get('CFBundleIdentifier') == source['bundle_id'] and
            info.get('CFBundleExecutable') == source['executable'], 'The signature template belongs to a different game.')
    version = info.get('CFBundleShortVersionString', '')
    require(isinstance(version, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', version), 'The game has an invalid version identifier.')
    contract_path = recovery.ROOT / 'signatures' / (source['bundle_id'] + '.json')
    require(contract_path.is_file(), 'Automatic version detection is not available for this game yet. Use a profile for its exact version.')
    framework = app / source['framework_binary']
    active = recovery.applied_profile(app, info)
    if active:
        installed, state, local, status = active
        require(status == 'installed', 'Restore or repair the active patch before resolving a version.')
        recovery.check_installed(app, state, installed)
        original_bytes = recovery.original_binary(app, installed, local)
    else:
        require(not has_dylib((app / source['executable']).read_bytes(), LOAD_PATH) and not (app / recovery.LIBRARY).exists(),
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
    directory = recovery.ROOT / '.local' / 'profiles'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (profile['id'] + '.json')
    if path.exists():
        require(json.loads(path.read_text()) == profile, 'The saved automatic profile differs from this resolution. Keep it and its backups for inspection.')
    else:
        backups.write_json(path, profile)
    print(f'Found and verified the required input mappings for {source["game"]} {version}.')
    print('This build still needs a physical keyboard, mouse and menu check.')
    print(f'Saved profile: {profile["id"]}')
    return profile


def app_template(info, requested=None):
    if requested:
        return load_profile(requested)
    candidates = [load_profile(path.stem) for path in profile_paths(recovery.ROOT)]
    candidates = [p for p in candidates if not p.get('test_only') and not p.get('resolution') and
                  p['bundle_id'] == info.get('CFBundleIdentifier') and p['executable'] == info.get('CFBundleExecutable')]
    require(candidates, 'No input signature template is available for this game.')
    return max(candidates, key=lambda p: tuple(int(v) for v in re.findall(r'\d+', p['version'])))


def stage_framework(staged, profile, local, original):
    binary, framework_path, _ = recovery.app_paths(profile)
    framework = staged / framework_path
    recovery.check_binary_path(staged, binary)
    replace_signature(local / 'original' / framework_path / '_CodeSignature', framework / '_CodeSignature')
    (staged / binary).write_bytes(recovery.patch_instructions(original, profile))
    run('/usr/bin/codesign', '--force', '--sign', '-', str(framework))
    run('/usr/bin/codesign', '--verify', '--strict', str(framework))


def _apply_staged(app, state, profile, local, registry, original, revision, status_message=None):
    binary, _, main = recovery.app_paths(profile)
    with tempfile.TemporaryDirectory(dir=app.parent) as tmp:
        staged = Path(tmp) / app.name
        clone_app(app, staged)
        current = state['installed'] or state['original']
        live = {app / binary: current[binary], app / recovery.LIBRARY: current.get(recovery.LIBRARY)}
        resources, records = luau.stage(app, staged, Path(tmp), profile, state, live=live)
        staged_main = staged / main
        executable = bridge_registry.compose(registry, bridge_registry.OWNERS)
        if binary == main:
            require(registry['base_sha256'] == profile['original_sha256'],
                    'The registered executable differs from the reviewed original.')
            verify_unreal_image(Image(original), profile)
            executable = recovery.patch_instructions(executable, profile)
        else:
            stage_framework(staged, profile, local, original)
        staged_main.write_bytes(executable)
        shutil.copystat(app / main, staged_main)
        replace_file(recovery.ROOT / 'build' / profile['id'] / 'NativeInputBridge.dylib', staged / recovery.LIBRARY)
        sign_app(staged)
        planned = {path: digest(staged / path) for path in {binary, main, recovery.LIBRARY}}
        planned.update(recovery.signature_hashes(staged))
        recovery.check_binary_path(app, binary)
        recovery.check_staging_inputs(live)
        if binary != main:
            backups.write_diff(local / 'original' / binary, original,
                               [app / binary, staged / binary], profile['original_sha256'])
        if records:
            state['luau'] = records
        recovery.begin_change(state, profile, local, planned)
        bridge_registry.begin(registry, bridge_registry.OWNERS, staged)
        try:
            if status_message:
                print(status_message, flush=True)
            for source, target in resources:
                replace_file(source, target)
            if binary != main:
                replace_file(staged / binary, app / binary)
            replace_file(staged / main, app / main)
            replace_file(staged / recovery.LIBRARY, app / recovery.LIBRARY)
            replace_all_signatures(staged, app)
            require(all(digest(app / path) == expected for path, expected in planned.items()),
                    'Installed files differ from the staged patch.')
            state['profile'] = profile['id']
            state['revision'] = revision
            state['installed'] = planned
            state['status'] = 'installed'
            state.pop('recovery', None)
            recovery.save_state(state, local)
            bridge_registry.finish(registry, app)
        except BaseException:
            restore(app, state, profile, local)
            raise


def install_state(app, profile, original):
    return {'profile': profile['id'], 'app': str(app), 'original': original, 'installed': {}, 'status': 'restored'}


def saved_backup(app, profile, local, registry):
    """Validate an earlier backup and carry over any installed Luau packs."""
    binary, framework, _ = recovery.app_paths(profile)
    backup = local / 'original'
    state_path = local / 'state.json'
    require(state_path.is_file() and backup.is_dir(),
            'The saved backup is incomplete. Keep it and run status --verbose before changing the game.')
    saved = recovery.read_state(state_path)
    require(saved.get('app') == str(app) and saved.get('profile') == profile['id'],
            'The saved backup belongs to a different app or profile.')
    require(saved.get('status') in ('restored', 'installed'),
            f'{recovery.profile_name(profile)} has an unfinished setup. Run status --verbose before trying again.')
    original = saved.get('original')
    require(isinstance(original, dict) and original.get(binary) == profile['original_sha256'],
            'The saved original files do not match this profile.')
    original_bytes = recovery.original_binary(app, profile, local)
    require((backup / framework / '_CodeSignature').is_dir() and (backup / '_CodeSignature').is_dir(),
            'The saved app signatures are missing. Keep this backup and inspect it before continuing.')
    recovery.check_backup(backup, original, profile)
    require(set(recovery.signature_hashes(app)) == set(registry['current']['signatures']),
            'The game signatures differ from the registered app state. No files were changed.')
    state = install_state(app, profile, original)
    if saved['status'] == 'installed' and saved.get('luau'):
        state['luau'] = saved['luau']
    return state, original_bytes


def new_backup(app, profile, local):
    """Save the executable, signatures and any framework diff."""
    binary, _, main = recovery.app_paths(profile)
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
        original = {binary: profile['original_sha256'], main: digest(backup / main), **recovery.signature_hashes(backup)}
        require(original[binary] == profile['original_sha256'], 'Original binary changed during backup')
        state = install_state(app, profile, original)
        recovery.save_state(state, saved)
        if local.exists():
            require(not any(local.iterdir()), 'The backup folder contains unrecognized files. No files were changed.')
            local.rmdir()
        saved.rename(local)
    return state, original_bytes


def install(app, profile, local):
    binary, _, main = recovery.app_paths(profile)
    closed(profile)
    info = recovery.read_app_info(app)
    require(match_app(profile, info),
            f'This app does not match the selected {profile["game"]} {profile["version"]} profile.')
    require(os.access(app / main, os.X_OK),
            'The game app is missing its executable file permission. Reinstall the app in PlayCover, then try again.')
    active = recovery.applied_profile(app, info)
    if active:
        active_profile, active_state, active_local, active_status = active
        app_option = f'--app {shlex.quote(str(app))}'
        if active_status == 'installed' and active_profile['id'] == profile['id']:
            raise RuntimeError(
                f'{recovery.profile_name(profile)} is already applied. Run `python3 patch.py update {app_option}` to update it, '
                f'or `python3 patch.py restore {app_option}` to remove it.')
        if active_status != 'installed':
            raise RuntimeError(
                f'{recovery.profile_name(active_profile)} needs attention before another profile can be applied. '
                'Run status --verbose to inspect it.')
        require(active_profile['original_sha256'] == profile['original_sha256'],
                'The selected profile targets a different game binary. No files were changed.')
        try:
            answer = input(
                f'Restore {recovery.profile_name(active_profile)} and apply {recovery.profile_name(profile)} '
                f'for {profile["game"]}? [y/N] ')
        except (EOFError, KeyboardInterrupt):
            answer = ''
        if answer.strip().lower() not in ('y', 'yes'):
            print('Profile switch cancelled. No files were changed.')
            return
        restore(app, active_state, active_profile, active_local)

    recovery.check_binary_path(app, binary)
    require(digest(app / binary) == profile['original_sha256'],
            'These game files do not match the selected profile. Restore the original game files or choose a profile for this exact version.')
    require(not (app / recovery.LIBRARY).exists(),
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
            f'{recovery.profile_name(profile)} is not currently patched, so there is nothing to restore. Run status to check the active profile.')
    original, registry, live = recovery.check_recoverable(app, state, profile, local)
    state['status'] = 'restoring'
    recovery.save_state(state, local)
    print(f'Restoring the original {profile["game"]} files...', flush=True)

    binary, framework, main = recovery.app_paths(profile)
    backup = local / 'original'
    if registry.get('pending'):
        bridge_registry.recover(registry, app)
    backup_main = (backup / main).read_bytes()
    restore_exact = (not bridge_registry.owners_in(backup_main) and
                     set(recovery.signature_hashes(backup)) == set(registry['current']['signatures']))
    with tempfile.TemporaryDirectory(dir=app.parent) as tmp:
        staged = Path(tmp) / app.name
        clone_app(app, staged)
        recovery.check_binary_path(staged, binary)
        if binary != main:
            (staged / binary).write_bytes(original)
        staged_main = staged / main
        staged_main.write_bytes(backup_main if restore_exact else bridge_registry.compose(registry, {}))
        shutil.copystat(app / main, staged_main)
        (staged / recovery.LIBRARY).unlink(missing_ok=True)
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
        recovery.check_binary_path(app, binary)
        recovery.check_staging_inputs(live)
        bridge_registry.begin(registry, {}, staged)
        for source, target in resources:
            replace_file(source, target)
        if binary != main:
            replace_file(staged / binary, app / binary)
        replace_file(staged / main, app / main)
        (app / recovery.LIBRARY).unlink(missing_ok=True)
        replace_all_signatures(staged, app)
        bridge_registry.finish(registry, app)
    run('/usr/bin/codesign', '--verify', '--strict', str(app))
    state['status'] = 'restored'
    state.pop('recovery', None)
    recovery.save_state(state, local)
    print('Done. The original game files are restored. The backup is kept for future installs.')


def update(app, state, profile, local):
    closed(profile)
    require(state.get('status') == 'installed',
            f'{recovery.profile_name(profile)} is not currently patched, so there is nothing to update. Run status to check the active profile.')
    registry = recovery.check_installed(app, state, profile)
    original = recovery.original_binary(app, profile, local)
    revision = patch_revision(profile)
    build(profile)
    print('Updating the bridge and checking the app signature...', flush=True)
    _apply_staged(app, state, profile, local, registry, original, revision)
    print('Done. The input bridge is updated. Your original backup is unchanged.')


