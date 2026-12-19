"""Read-only, fail-closed ARM64/IL2CPP profile resolution. No runtime dependencies."""
import copy
import hashlib
import struct

from ..macho import Image
from ..profiles import contract_sha256, require, validate
from .functions import resolve_functions, verify_function
from .metadata import EndfieldMetadata, HsrMethods, Metadata
from .scan import (adrp_page, branch_target, decode, direct_call_target,
                   instruction_sites, is_adrp, matches, rule_bytes, scan,
                   signed, static_load_offsets, unique, writable_slot)
from .slots import (cached_callback_slot, callback_slot, resolver_for,
                    typed_static_chains, typed_static_value)


def resolve_profile(binary, metadata_bytes, template, contract, version):
    require(contract['schema_version'] == 1 and contract['bundle_id'] == template['bundle_id'], 'Invalid signature contract')
    for group in ('addresses', 'fields'):
        missing = template['bridge'][group].keys() - contract[group].keys()
        require(not missing, f'No signature rule for template {group}: {", ".join(sorted(missing))}')
    image = Image(binary)
    mode = contract.get('metadata', 'zzz')
    require(mode in ('zzz', 'none', 'endfield', 'hsr'), 'Unsupported metadata resolution mode')
    metadata = (EndfieldMetadata(metadata_bytes) if mode == 'endfield'
                else Metadata(metadata_bytes) if mode == 'zzz' else None)
    patch_rules = contract['patches']
    patch_functions = {patch_rules[edit['name']]['function'] for edit in template['patches']
                       if edit['name'] in patch_rules}
    function_rules = {name: rule for name, rule in contract['functions'].items()
                      if not rule.get('test_only') or (template.get('test_only') and name in patch_functions)}
    framework_hash = hashlib.sha256(binary).hexdigest()
    if mode == 'hsr':
        # Resolve only what this template uses; HSR names come from its encrypted tables.
        needed = set(contract['addresses'].values())
        needed.update(rule['function'] for rule in contract['extract'].values())
        for patch in template['patches']:
            rule = patch_rules[patch['name']]
            needed.update(rule[key] for key in ('function', 'calls', 'call_to') if key in rule)
        function_rules = {name: rule for name, rule in function_rules.items() if name in needed}
        wanted = {}
        for rule in function_rules.values():
            if 'method' in rule:
                names = wanted.setdefault(rule['class'], set())
                names.add(rule['method'])
                if 'shares_callback_with' in rule:
                    names.add(rule['shares_callback_with'])
        metadata = HsrMethods(image, metadata_bytes, contract, wanted)
    functions = resolve_functions(image, metadata, function_rules)
    values, evidence, errors = {}, {}, []
    for name, rule in contract['extract'].items():
        try:
            at = functions[rule['function']]
            if rule['kind'] == 'callback-slot':
                if rule.get('abi') == 'cached-callback':
                    value = cached_callback_slot(image, at, rule['arguments'], resolver_for(rule, functions))
                else:
                    value = callback_slot(image, at, rule['arguments'])
            elif rule['kind'] == 'typed-static':
                value = typed_static_value(image, at, rule['select'])
            else:
                body = image.body(at)
                if rule.get('static_load'):
                    offsets = static_load_offsets(body, rule.get('result_register'), rule.get('static_deref', False))
                else:
                    offsets = scan(body, *rule_bytes(rule))
                offset = unique(offsets, name)
                at += offset + rule.get('offset', 0)
                value = decode(image, at, rule['kind'])
            require(rule.get('minimum', 0) <= value <= rule.get('maximum', 2**64 - 1), f'{name}: implausible resolved value')
            require(value % rule.get('alignment', 1) == 0, f'{name}: misaligned resolved value')
            values[name] = value
            evidence[name] = {'function': rule['function'], 'instruction': hex(at), 'value': hex(value)}
        except RuntimeError as error:
            errors.append(f'{name} extraction: {error}')
    for left, right in contract['equal']:
        if left in values and right in values and values[left] != values[right]:
            errors.append(f'Cross-check failed: {left} differs from {right}')
    if errors:
        raise RuntimeError('Field and callback checks failed:\n' + '\n'.join(f'- {error}' for error in errors))
    result = copy.deepcopy(template)
    if framework_hash != template['original_sha256']:
        result.pop('luau', None)
    suffix = '-platform-pc-settings-test' if template.get('test_only') else ''
    result.update(id=f'{template["bundle_id"]}-{version}{suffix}', version=version,
                  original_sha256=framework_hash)
    writable_names = {'Statics', 'InputSystemType', 'KeyboardType', 'MouseType', 'CameraManagerType'}
    for name, source in contract['addresses'].items():
        if source is None:
            value = 0
        else:
            require(source in functions or source in values,
                    f'{name}: signature source {source} was not resolved')
            value = functions[source] if source in functions else values[source]
        if value == 0:
            pass
        elif name in writable_names or name.endswith('Slot'):
            require(writable_slot(image, value), f'{name} is misaligned or outside writable data')
        elif name == 'CameraStaticOffset':
            require(value > 0, f'{name} must be a positive offset')
        else:
            require(image.code(value), f'{name} is outside executable code')
        result['bridge']['addresses'][name] = hex(value)
    for name, source in contract['fields'].items():
        require(source in values, f'{name}: signature source {source} was not resolved')
        result['bridge']['fields'][name] = hex(values[source])
    errors = []
    for patch in result['patches']:
        try:
            rule = patch_rules[patch['name']]
            function = functions[rule['function']]
            body = image.body(function)
            pattern, mask = rule_bytes(rule)
            if 'calls' in rule:
                target = functions[rule['calls']]
                candidates = (pos for pos in range(0, len(body) - len(pattern) + 1, 4)
                              if direct_call_target(body, function, pos + rule['call_at']) == target
                              and matches(body[pos:pos + len(pattern)], pattern, mask))
            elif rule.get('entry'):
                candidates = [0] if matches(body[:len(pattern)], pattern, mask) else []
            else:
                candidates = scan(body, pattern, mask)
            found = unique(candidates, patch['name'])
            expected = bytes.fromhex(rule['expected'])
            site = found + rule.get('offset', 0)
            require(0 <= site <= len(body) - len(expected), 'Patch extends outside its verified function')
            offset = image.file(function + site, len(expected))
            actual = binary[offset:offset + len(expected)]
            require(matches(actual, expected, bytes.fromhex(rule.get('expected_mask', 'ff' * len(expected)))),
                    f'{patch["name"]}: replacement ABI changed')
            replacement = bytes.fromhex(rule['replacement'])
            if 'call_to' in rule:
                require(len(actual) == 4 and struct.unpack('<I', actual)[0] & 0xfc000000 == 0x94000000, 'Expected direct BL for redirected call')
                delta = functions[rule['call_to']] - image.vm(offset)
                require(delta % 4 == 0 and -(1 << 27) <= delta < (1 << 27), 'Redirected call is out of range')
                replacement = struct.pack('<I', 0x94000000 | ((delta // 4) & 0x3ffffff))
            if 'branch_to' in rule:
                target_pattern, target_mask = rule_bytes(rule['branch_to'])
                target = unique(scan(body, target_pattern, target_mask), patch['name'] + ' return path')
                delta = function + target - (image.vm(offset) + len(replacement) - 4)
                require(delta % 4 == 0 and -(1 << 27) <= delta < (1 << 27), 'Patch branch target is out of range')
                replacement = replacement[:-4] + struct.pack('<I', 0x14000000 | ((delta // 4) & 0x3ffffff))
            patch.update(file_offset=hex(offset), expected=actual.hex(), replacement=replacement.hex())
        except RuntimeError as error:
            errors.append(f'{patch["name"]}: {error}')
    if errors:
        raise RuntimeError('Patch instruction checks failed:\n' + '\n'.join(f'- {error}' for error in errors))
    result['resolution'] = {'contract': contract['id'],
                            'contract_sha256': contract_sha256(contract),
                            'metadata_sha256': hashlib.sha256(metadata_bytes).hexdigest(),
                            'functions': {k: hex(v) for k, v in functions.items()}, 'extractions': evidence,
                            'runtime_validated': False}
    result['validation']['keyboard_mouse'] = 'Resolved from verified native signatures and backend layout checks. Physical gameplay verification pending.'
    result['validation']['trackpad'] = 'Shared trackpad conversion retained. Physical verification pending on this build.'
    return validate(result, result['id'])
