"""Load reviewed game profiles and generate constants for the shared bridge."""
import json
import hashlib
from pathlib import Path, PurePosixPath
import re
import sys

ROOT = Path(__file__).resolve().parent
PROFILE_DIRECTORIES = ('profiles', 'profiles/archive', '.local/profiles')
DEFAULT_PROFILE = 'com.HoYoverse.Nap-3.4.0'
PROFILE_ALIASES = {
    'zzz': DEFAULT_PROFILE,
    'silver-palace': 'com.elementagames.silverpalace.apple-1001.0.1',
    'zzz-3.3.0': 'com.HoYoverse.Nap-3.3.0',
    'zzz-3.4.0': DEFAULT_PROFILE,
    'zzz-3.3.1': 'com.HoYoverse.Nap-3.3.1',
    'hsr': 'com.HoYoverse.hkrpgoversea-4.7.0',
    'endfield': 'com.gryphline.endfield.ios-1.7.2',
    'zzz-test': 'com.HoYoverse.Nap-3.4.0-platform-pc-settings-test',
    'hsr-test': 'com.HoYoverse.hkrpgoversea-4.7.0-platform-pc-settings-test',
}
# Unversioned aliases follow the installed app's version and may resolve a new build.
AUTO_ALIASES = {alias for alias in PROFILE_ALIASES if not re.search(r'\d', alias)}
ADDRESS_NAMES = {
    'Statics', 'NewString', 'AddDevice', 'MouseMakeCurrent', 'NativeTime',
    'QueueInputEvent', 'ScreenWidth', 'ScreenHeight', 'CursorLock', 'CursorVisible',
    'EnableMouseProcessing',
}
FIELD_NAMES = {
    'StaticInputManager', 'StaticKeyboard', 'StaticMouse', 'DeviceID',
    'StateBlock', 'MousePosition', 'MouseDelta', 'MouseScroll',
}
LEGACY_ADDRESSES = {'ScrollWrapperReturn','UIScrollReturn','ScreenWidth','ScreenHeight','CursorLock','CursorVisible','FrameCount',
    'KeySlot','KeyDownSlot','KeyUpSlot','AnyKeySlot','AnyKeyDownSlot','MousePositionSlot','MouseScrollSlot','MouseButtonSlot',
    'MouseButtonDownSlot','MouseButtonUpSlot','AxisSlot','AxisRawSlot','LegacyMousePresentSlot'}

OPTIONAL_ADDRESSES = {'LegacyMousePresentSlot', 'ResolveICall',
                      'CameraManagerType', 'CameraInput', 'CameraStaticOffset'}
# Diagnostic-only addresses that older generated profiles still carry; ignored on load.
RETIRED_ADDRESSES = {'GetMouseProcessing', 'MouseProcessingEnabled', 'ReadProcessedScroll',
                     'ReadVector2', 'LegacyMousePresent'}


def contract_sha256(contract):
    return hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def hex_number(value):
    require(isinstance(value, str) and re.fullmatch(r'0x[0-9a-fA-F]+', value),
            f'Expected a hexadecimal string, got {value!r}')
    result = int(value, 16)
    require(result < 2**64, 'Address/offset exceeds 64 bits')
    return result


def validate_luau(resources):
    for scope, rule in resources.items():
        require(scope in ('bundle', 'download') and re.fullmatch(r'[0-9a-f]{32}\.bytes', rule['name']),
                'Invalid Luau resource location')
        require(re.fullmatch(r'[0-9a-f]{64}', rule['sha256']), 'Invalid Luau resource hash')
        end = 0
        require(rule['edits'], 'Missing Luau edits')
        for edit in rule['edits']:
            offset = int(edit['offset'], 16)
            require(offset >= end and all(re.fullmatch(r'[0-9a-f]{8}', edit[k])
                                          for k in ('expected', 'replacement')), 'Invalid Luau word edit')
            end = offset + 4


def validate(data, profile_id):
    require(data['schema_version'] == 1, 'Unsupported profile schema')
    require(data['id'] == profile_id, 'Profile ID must match its filename')
    require(type(data.get('test_only', False)) is bool, 'test_only must be a boolean')
    for key in ('game', 'version', 'bundle_id', 'executable'):
        require(isinstance(data[key], str) and data[key] and
                not any(ord(c) < 32 for c in data[key]), f'Invalid {key}')
    require(re.fullmatch(r'[A-Za-z0-9_.-]+', data['bundle_id']), 'Invalid bundle ID')
    require(data['executable'] not in ('.', '..') and '/' not in data['executable'],
            'Executable must be a bundle-root filename')
    require(data['architecture'] == 'arm64', 'Only arm64 Catalyst is implemented')
    require(re.fullmatch(r'[0-9a-f]{64}', data['original_sha256']), 'Invalid original SHA-256')
    require(type(data.get('luau_discovery', False)) is bool, 'Invalid Luau discovery flag')
    if 'luau' in data:
        validate_luau(data['luau'])
    ranges = []
    names = set()
    require(isinstance(data['patches'], list), 'Patches must be a list')
    for patch in data['patches']:
        require(patch['name'] and patch['name'] not in names and patch['reason'],
                'Patches need unique names and reasons')
        names.add(patch['name'])
        if 'enabled' in patch or patch['name'] == 'mac-absolute-file-paths':
            require(data['bridge']['backend'] == 'unreal-ios-v1' and
                    patch['name'] == 'mac-absolute-file-paths' and type(patch.get('enabled')) is bool,
                    'Only the Unreal path adapter accepts a boolean enabled flag')
            for key in ('ios_prefix', 'mac_prefix', 'copy_string', 'starts_with'):
                require(hex_number(patch.get(key)) % (2 if key.endswith('_prefix') else 4) == 0,
                        'Unaligned Unreal path address')
        offset = hex_number(patch['file_offset'])
        for key in ('expected', 'replacement'):
            require(isinstance(patch[key], str) and
                    re.fullmatch(r'(?:[0-9a-fA-F]{2})+', patch[key]), 'Invalid patch bytes')
        expected, replacement = bytes.fromhex(patch['expected']), bytes.fromhex(patch['replacement'])
        require(len(expected) == len(replacement), 'Patch must preserve binary length')
        require(offset % 4 == 0 and len(expected) % 4 == 0, 'Unaligned arm64 instruction patch')
        ranges.append((offset, offset + len(expected)))
    ranges.sort()
    require(all(a[1] <= b[0] for a, b in zip(ranges, ranges[1:])), 'Overlapping patches')
    require(all(isinstance(data['validation'][key], str) and data['validation'][key]
                for key in ('keyboard_mouse', 'trackpad', 'evidence')), 'Missing validation notes')
    evidence = Path(data['validation']['evidence'])
    require(not evidence.is_absolute() and '..' not in evidence.parts and
            (Path(__file__).resolve().parent / evidence).is_file(),
            'Profile evidence must point to an existing repository document')
    if data['bridge']['backend'] == 'unreal-ios-v1':
        validate_unreal(data)
    else:
        validate_unity(data)
    return data


def validate_unreal(data):
    require('framework_binary' not in data and 'luau' not in data and not data.get('luau_discovery'),
            'Unreal iOS expects a standalone executable')
    bridge = data['bridge']
    settings = {'backend', 'uuid', 'addresses', 'fields'}
    require(set(bridge) == settings, 'Invalid Unreal bridge settings')
    require(re.fullmatch(r'[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12}', bridge['uuid']),
            'Invalid executable UUID')
    pointers = {'PollSlot', 'InputVTable', 'EngineSlot'}
    functions = {'PollGameDeviceState', 'DispatchEvent', 'GetKeyManager', 'MakeName', 'ResolveKey',
                 'InsertKey', 'FirstPlayerController'}
    require(set(bridge['addresses']) == pointers | functions, 'Unexpected/missing Unreal addresses')
    for name, value in bridge['addresses'].items():
        address = hex_number(value)
        require(address > 0 and address % (8 if name in pointers else 4) == 0, f'Invalid address: {name}')
    fields = {name: hex_number(value) for name, value in bridge['fields'].items()}
    require(set(fields) == {'InputInterface', 'MessageHandler', 'MouseX', 'MouseY', 'Wheel', 'MouseConnected',
                            'GameViewport', 'World', 'MouseCaptureMode', 'Pawn', 'CursorFlags'},
            'Unexpected/missing Unreal fields')
    require(all(0 < value < 65536 for value in fields.values()) and
            all(fields[name] % 8 == 0 for name in ('InputInterface', 'MessageHandler', 'GameViewport', 'World', 'Pawn')) and
            fields['MouseX'] % 4 == 0 and
            fields['MessageHandler'] + 8 <= fields['MouseX'] and
            [fields[name] - fields['MouseX'] for name in ('MouseY', 'Wheel', 'MouseConnected')] == [4, 8, 12],
            'Invalid Unreal input layout')


def verify_unreal_image(image, profile):
    bridge = profile['bridge']
    require(image.uuid == bridge['uuid'], 'Unexpected Unreal executable UUID')
    for name, value in bridge['addresses'].items():
        address = hex_number(value)
        if name in ('PollSlot', 'InputVTable'):
            image.file(address, 8, '__DATA_CONST')
        elif name == 'EngineSlot':
            require(any(segment == '__DATA' and vm <= address and address + 8 <= vm + size
                        for segment, vm, size, _, _ in image.segments), f'Invalid Unreal global: {name}')
        else:
            require(image.code(address) and address in image.function_set, f'Invalid Unreal function: {name}')
    for offset, expected, _ in instruction_patches(profile):
        start = image.vm(offset)
        require(image.code(start) and image.code(start + len(expected) - 4),
                'Unreal instruction edit outside executable code')
    for edit in profile['patches']:
        if edit.get('name') == 'mac-absolute-file-paths' and edit['enabled']:
            from src.unreal.paths import path_edit
            words = path_edit(image, hex_number(edit['file_offset']),
                              hex_number(edit['ios_prefix']), hex_number(edit['mac_prefix']),
                              hex_number(edit['copy_string']), hex_number(edit['starts_with']))
            require(words == (bytes.fromhex(edit['expected']), bytes.fromhex(edit['replacement'])),
                    'Unreal path adapter does not match the reviewed instructions')


def validate_unity(data):
    binary = PurePosixPath(data['framework_binary'])
    require(not binary.is_absolute() and '..' not in binary.parts and
            len(binary.parts) == 3 and binary.parts[0] == 'Frameworks' and
            binary.parts[1].endswith('.framework') and
            binary.parts[2] == binary.parts[1][:-10], 'Invalid framework binary path')
    bridge = data['bridge']
    require(bridge['backend'] in ('unity-input-system-v1','unity-legacy-v1'), 'Unsupported bridge backend')
    legacy = bridge['backend'] == 'unity-legacy-v1'
    supplement = bridge.get('legacy_input', False)
    require(type(supplement) is bool and not (legacy and supplement),
            'legacy_input must enable the legacy supplement on an Input System backend')
    require(type(bridge.get('legacy_buttons', True)) is bool, 'legacy_buttons must be a boolean')
    require(type(bridge.get('native_menu_buttons', False)) is bool, 'native_menu_buttons must be a boolean')
    axes = bridge.get('legacy_axes', {})
    require(isinstance(axes, dict) and axes.keys() <= {'x', 'y', 'scroll'}, 'Invalid legacy_axes roles')
    require(all(isinstance(v, str) and re.fullmatch(r'[\x20-\x7e]{1,64}', v)
                for v in axes.values()), 'Invalid legacy axis label')
    canonical = {'x': 'mouse x', 'y': 'mouse y', 'scroll': 'mouse scrollwheel'}
    labels = {}
    for role, name in {**canonical, **axes}.items():
        for label in (canonical[role], name.lower()):
            require(label not in labels or labels[label] == role, 'Ambiguous legacy axis label')
            labels[label] = role
    storage = bridge.get('static_storage', 'flat')
    require(storage in ('flat', 'il2cpp-types') and (not legacy or storage == 'flat'),
            'Unsupported static storage layout')
    typed = storage == 'il2cpp-types'
    if legacy or supplement:
        require(type(bridge.get('scroll_units_per_step')) is int and
                1 <= bridge['scroll_units_per_step'] <= 1200, 'Invalid legacy scroll units per step')
    require(bridge['image_suffix'] == '/' + '/'.join(binary.parts[1:]), 'Image suffix mismatch')
    require(type(bridge['mouse_state_bytes']) is int and 30 <= bridge['mouse_state_bytes'] <= 64,
            'Mouse payload must fit the supported layout')
    addresses = LEGACY_ADDRESSES if legacy else ADDRESS_NAMES
    fields = set() if legacy else FIELD_NAMES
    if typed:
        addresses = (addresses - {'Statics'}) | {'InputSystemType', 'KeyboardType', 'MouseType'}
        fields = fields | {'StaticFields'}
    if supplement:
        addresses = addresses | LEGACY_ADDRESSES
    for group, expected_names in (('addresses', addresses), ('fields', fields)):
        names = set(bridge[group])
        allowed = expected_names | (OPTIONAL_ADDRESSES if group == 'addresses' else set())
        require(expected_names <= names <= allowed, f'Unexpected/missing bridge {group}')
        for name, value in bridge[group].items():
            number = hex_number(value)
            require(number > 0 or name == 'EnableMouseProcessing' or name in OPTIONAL_ADDRESSES or
                    ((legacy or supplement) and name in ('UIScrollReturn', 'ScrollWrapperReturn')) or
                    (typed and name in ('StaticKeyboard', 'StaticMouse')), f'Zero {name}')
            if group == 'addresses':
                require(number % 4 == 0, f'Unaligned address: {name}')
                if name.endswith('Slot'):
                    require(number % 8 == 0, 'Unaligned mouse presence callback slot')
    camera_names = ('CameraManagerType', 'CameraInput', 'CameraStaticOffset')
    camera_values = [int(bridge['addresses'].get(name, '0x0'), 16) for name in camera_names]
    require(all(camera_values) or not any(camera_values), 'Camera input requires the complete verified mapping')
    require(not any(camera_values) or typed, 'Camera input requires per-class static storage')


def load_profile(profile_id=DEFAULT_PROFILE):
    profile_id = PROFILE_ALIASES.get(profile_id, profile_id)
    require(isinstance(profile_id, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', profile_id),
            'Invalid profile ID. Use only letters, numbers, periods, underscores or hyphens.')
    for directory in PROFILE_DIRECTORIES:
        path = ROOT / directory / (profile_id + '.json')
        if path.exists():
            break
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError as error:
        raise RuntimeError(f"Unknown profile '{profile_id}'. Run `python3 patch.py profiles` to see supported profiles.") from error
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Profile '{profile_id}' contains invalid JSON: {error}") from error
    try:
        if data['bridge']['backend'] in ('unity-input-system-v1', 'unity-legacy-v1'):
            for name in RETIRED_ADDRESSES:
                data['bridge']['addresses'].pop(name, None)
        return validate(data, profile_id)
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"Profile '{profile_id}' is incomplete or invalid: {error}") from error


def match_app(profile, info):
    return all(info.get(key) == profile[field] for key, field in (
        ('CFBundleIdentifier', 'bundle_id'), ('CFBundleShortVersionString', 'version'),
        ('CFBundleExecutable', 'executable')))


class NoMatchingProfile(RuntimeError):
    """The app identity has no eligible exact profile."""


def select_profile(info, profile_id=None):
    test_only = False
    if profile_id:
        profile = load_profile(profile_id)
        if match_app(profile, info):
            return profile
        if (profile_id not in AUTO_ALIASES or profile['bundle_id'] != info.get('CFBundleIdentifier') or
                profile['executable'] != info.get('CFBundleExecutable')):
            raise RuntimeError(f"This app does not match profile {profile['id']}. Check the game version or choose another profile.")
        test_only = profile.get('test_only', False)
    matches = [p for p in (load_profile(path.stem) for path in profile_paths())
               if p.get('test_only', False) == test_only and match_app(p, info)]
    reviewed = [p for p in matches if not p.get('resolution')]
    matches = reviewed or matches
    # A cached HSR mapping may predate Luau discovery, even when it is the only candidate.
    hsr = info.get('CFBundleIdentifier') == 'com.HoYoverse.hkrpgoversea'
    if not reviewed and matches and (hsr or test_only or len(matches) > 1):
        contract = ROOT / 'signatures' / (info.get('CFBundleIdentifier', '') + '.json')
        if contract.is_file():
            expected = contract_sha256(json.loads(contract.read_text()))
            matches = [p for p in matches if p.get('resolution', {}).get('contract_sha256') == expected]
    identity = f"{info.get('CFBundleIdentifier', '?')} {info.get('CFBundleShortVersionString', '?')}"
    if not matches:
        raise NoMatchingProfile(f"No matching profile for {identity}. Run `python3 patch.py profiles` to see supported game versions.")
    require(len(matches) == 1, f'Ambiguous profiles for {identity}; select --profile explicitly')
    return matches[0]


def profile_paths(root=None):
    root = ROOT if root is None else root
    paths = [path for directory in PROFILE_DIRECTORIES for path in (root / directory).glob('*.json')]
    require(len({p.stem for p in paths}) == len(paths),
            'Duplicate profile IDs. Keep saved backups and inspect profiles, profiles/archive and .local/profiles.')
    return sorted(paths)


def instruction_patches(profile):
    return [(hex_number(p['file_offset']), bytes.fromhex(p['expected']), bytes.fromhex(p['replacement']))
            for p in profile['patches'] if p.get('enabled', True)]


def generate_header(profile, playcover_plugin=False):
    bridge = profile['bridge']
    lines = ['// Generated from ' + profile['id'] + '.json; do not edit.', '#pragma once']
    for name, value in (('ProfileID', profile['id']), ('BundleID', profile['bundle_id']),
                        ('Version', profile['version'])):
        lines.append(f'#define Game{name} {json.dumps(value)}')
    addresses = bridge['addresses']
    if bridge['backend'] == 'unreal-ios-v1':
        lines.append(f'#define GameExecutable {json.dumps(profile["executable"])}')
        lines.append(f'#define GameUUID {json.dumps(bridge["uuid"])}')
    else:
        lines.extend(unity_settings(bridge))
        addresses = {**dict.fromkeys(OPTIONAL_ADDRESSES, '0x0'), **addresses}
    constants = [(prefix + name, hex_number(value))
                 for prefix, group in (('Game', addresses), ('GameField', bridge['fields']))
                 for name, value in sorted(group.items())]
    if playcover_plugin:
        from plugins.zzz.generate import generate_bindings
        require(profile['id'] == DEFAULT_PROFILE, 'The standalone plugin requires the regular ZZZ profile')
        lines.extend(generate_bindings(constants))
    else:
        lines.extend(f'#define {name} {value:#x}ULL' for name, value in constants)
    return '\n'.join(lines) + '\n'


def unity_settings(bridge):
    lines = []
    lines.append(f'#define GameImageSuffix {json.dumps(bridge["image_suffix"])}')
    lines.append(f'#define GameLegacyBackend {int(bridge["backend"] == "unity-legacy-v1")}')
    lines.append(f'#define GameLegacySupplement {int(bridge.get("legacy_input", False))}')
    lines.append(f'#define GameNativeMenuButtons {int(bridge.get("native_menu_buttons", False))}')
    lines.append(f'#define GameLegacyButtons {int(bridge.get("legacy_buttons", True))}')
    lines.append(f'#define GameTypeStatics {int(bridge.get("static_storage") == "il2cpp-types")}')
    if bridge['backend'] != 'unity-legacy-v1' and bridge.get('static_storage', 'flat') == 'flat':
        for name in ('InputSystemType', 'KeyboardType', 'MouseType'):
            lines.append(f'#define Game{name} GameStatics')
    lines.append(f'#define GameMouseStateBytes {bridge["mouse_state_bytes"]}')
    if bridge['backend'] == 'unity-legacy-v1' or bridge.get('legacy_input', False):
        lines.append(f'#define GameLegacyScrollUnitsPerStep {bridge["scroll_units_per_step"]}')
        for role, default in (('x', 'Mouse X'), ('y', 'Mouse Y'), ('scroll', 'Mouse ScrollWheel')):
            label=bridge.get('legacy_axes', {}).get(role, default)
            lines.append(f'#define GameLegacyAxis{role.title()}Name {json.dumps(label)}')
    return lines


if __name__ == '__main__':
    try:
        profile = load_profile(sys.argv[1])
        plugin = sys.argv[3:] == ['--playcover-plugin']
        output = Path(sys.argv[2])
        output.write_text(generate_header(profile, plugin))
        if plugin:
            from plugins.zzz.generate import write_contract
            write_contract(ROOT / 'signatures' / (profile['bundle_id'] + '.json'), output)
    except (RuntimeError, OSError, IndexError) as error:
        raise SystemExit(f'Could not prepare the profile settings: {error}')
