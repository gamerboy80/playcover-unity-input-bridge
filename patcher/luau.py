"""Stage reversible word edits in reviewed or discovered Luau resource packs."""
import hashlib
from pathlib import Path
import re
import shutil

from .profiles import require, validate_luau
from .luau_resolver import menu_edits, panel_entry


def directory(app, profile, scope):
    root = (app / 'Data/Raw' if scope == 'bundle' else
            Path.home() / 'Library/Containers' / profile['bundle_id'] / 'Data/Documents')
    path = root / 'Lua/iOS'
    require(path.resolve() == path, f'Unexpected link in Luau resource path: {path}')
    return path


def pack_path(directory, name):
    require(re.fullmatch(r'[0-9a-f]{32}\.bytes', name), 'Invalid Luau pack name')
    path = directory / name
    require(not path.is_symlink(), f'Unexpected link in Luau resource path: {path}')
    return path


def saved_packs(app, profile, state):
    for key, record in state.get('luau', {}).items():
        scope = key.split(':')[0]
        # Older installations kept the reviewed edit plan in the profile.
        rule = record.get('rule') or profile.get('luau', {}).get(scope)
        require(rule is not None, 'Missing saved Luau edit plan')
        validate_luau({scope: rule})
        require(rule['sha256'] == record['original'], 'Saved Luau baseline mismatch')
        path = pack_path(directory(app, profile, scope), rule['name'])
        yield scope, path, rule, record


def evicted(profile, scope, path):
    if scope != 'download' or not profile.get('luau_discovery') or path.exists():
        return False
    folder = path.parent
    return not any(folder.glob('*.bytes')) or panel_entry(folder)[0] != path.name


def baseline(path, saved, live=None):
    data = bytearray(path.read_bytes())
    actual = hashlib.sha256(data).hexdigest()
    if live is not None:
        live[path] = actual  # Recheck the on-disk version before replacing it.
    if saved:
        rule, record = saved
        if actual == record['patched']:
            for edit in rule['edits']:
                pos = int(edit['offset'], 16)
                data[pos:pos + 4] = bytes.fromhex(edit['expected'])
            actual = hashlib.sha256(data).hexdigest()
        require(actual == rule['sha256'], f'Cannot recover changed Luau pack: {path.name}')
    return data, actual


def plans(app, profile, state, *, live=None):
    saved = {path: (rule, record) for _, path, rule, record in saved_packs(app, profile, state)}
    discover = profile.get('luau_discovery')
    for scope in (('bundle', 'download') if discover else profile.get('luau', {})):
        folder = directory(app, profile, scope)
        reviewed = profile.get('luau', {}).get(scope)
        if discover:
            if scope == 'download' and not any(folder.glob('*.bytes')):
                continue
            name, size, start, length = panel_entry(folder)
        else:
            name = reviewed['name']
        target = pack_path(folder, name)
        if not discover and scope == 'download' and not target.exists() and target not in saved:
            continue
        require(target.is_file(), f'Missing Luau pack: {name}')
        data, actual = baseline(target, saved.get(target), live)
        if discover:
            require(len(data) == size and hashlib.md5(data).hexdigest() + '.bytes' == name,
                    'Luau pack does not match the manifest')
            edits = menu_edits(memoryview(data)[start:start+length], start, profile.get('test_only', False))
            rule = dict(name=name, sha256=actual, edits=edits)
            if reviewed and actual == reviewed['sha256']:
                require(rule == reviewed, 'Discovered Luau edits disagree with the reviewed profile')
        else:
            require(actual == reviewed['sha256'], 'Luau baseline mismatch')
            rule = reviewed
        yield scope, target, rule, data


def stage(app, staged, temp, profile, state, restoring=False, *, live=None):
    files, records = [], {}
    saved = list(saved_packs(app, profile, state))
    active = [] if restoring else plans(app, profile, state, live=live)
    for scope, target, rule, data in active:
        for edit in rule['edits']:
            pos = int(edit['offset'], 16)
            require(data[pos:pos + 4].hex() == edit['expected'], 'Unexpected Luau instruction')
            data[pos:pos + 4] = bytes.fromhex(edit['replacement'])
        dest = staged / target.relative_to(app) if scope == 'bundle' else temp / target.name
        dest.write_bytes(data)
        shutil.copystat(target, dest)
        files.append((dest, target))
        records[scope] = dict(original=rule['sha256'], patched=hashlib.sha256(data).hexdigest(), rule=rule)

    for scope, target, rule, record in saved:
        if any(target == path for _, path in files):
            continue
        if evicted(profile, scope, target):
            continue  # The game evicted this content-addressed pack.
        data, _ = baseline(target, (rule, record))
        if restoring:
            dest = staged / target.relative_to(app) if scope == 'bundle' else temp / target.name
            dest.write_bytes(data)
            shutil.copystat(target, dest)
            files.append((dest, target))
        else:
            # An older cached download may coexist with the active manifest's pack.
            require(scope == 'download', 'Bundled Luau pack changed outside installation')
            records['download:' + target.name] = dict(record, rule=rule)
    return files, records
