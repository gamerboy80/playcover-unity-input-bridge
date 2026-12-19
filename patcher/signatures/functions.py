"""Native and managed function signature matching and verification."""
import struct

from ..profiles import require
from .metadata import HsrMethods
from .scan import (branch_target, direct_call_target, instruction_sites, matches,
                   rule_bytes, scan, static_load_offsets, unique)
from .slots import cached_callback_slot, callback_slot, resolver_for


def verify_function(image, address, rule, functions=None):
    body = image.body(address)
    require(rule.get('abi') in (None, 'callback', 'cached-callback'),
            'Unsupported function ABI check')
    if 'verify' in rule:
        require(len(instruction_sites(body, rule['verify'])) == 1,
                'method found, but required instructions changed')
    if rule.get('abi') == 'callback':
        callback_slot(image, address, rule.get('arguments', 0))
    elif rule.get('abi') == 'cached-callback':
        cached_callback_slot(image, address, rule.get('arguments', 0), resolver_for(rule, functions))


def _native_candidate_ok(image, body, address, site_offset, rule):
    if 'call_prefixes' in rule:
        target = branch_target(body, address, site_offset + rule['prefix_calls_target_at'])
        if target not in image.function_set:
            return False
        for prefix in rule['call_prefixes']:
            pattern, mask = rule_bytes(prefix)
            start = site_offset - len(pattern)
            if (start >= 0 and matches(body[start:site_offset], pattern, mask)
                    and direct_call_target(body, address, start) == target):
                break
        else:
            return False
    distinct = rule.get('distinct_targets')
    if distinct is not None:
        targets = [branch_target(body, address, site_offset + at) for at in distinct]
        if any(t is None or t not in image.function_set or t == address for t in targets) or len(set(targets)) != len(targets):
            return False
    for check in rule.get('target_verify', ()):
        target = branch_target(body, address, site_offset + check['at'])
        if target is None or target not in image.function_set:
            return False
        target_body = image.body(target)
        if check.get('static_deref'):
            if len(list(static_load_offsets(target_body, dereference=True))) != 1:
                return False
            continue
        pattern, mask = rule_bytes(check)
        if check.get('search', True):
            if len(list(scan(target_body, pattern, mask))) != 1:
                return False
        else:
            offset = check.get('offset', 0)
            if not matches(target_body[offset:offset + len(pattern)], pattern, mask):
                return False
    return True


def resolve_functions(image, metadata, rules):
    resolved, modules, dependent, errors = {}, {}, {}, []
    matched_sites = {}
    for name, rule in rules.items():
        if 'method' in rule:
            if metadata is None:
                errors.append(f'{name}: managed method resolution requires supported metadata')
                continue
            try:
                if isinstance(metadata, HsrMethods):
                    resolved[name] = metadata.address(rule)
                    continue
                token = metadata.method(rule)
            except RuntimeError as error:
                errors.append(f'{name}: {error}')
                continue
            modules.setdefault(rule['module'], []).append((name, rule, token))
        elif 'from_function' in rule or 'thunk_of' in rule:
            if 'from_function' in rule and 'thunk_of' in rule:
                errors.append(f'{name}: cannot combine from_function and thunk_of')
                continue
            dependent[name] = rule
        else:
            try:
                pattern, mask = rule_bytes(rule)
                _, count, start = image.sections['__TEXT', '__text']
                positions = list(scan(image.data, pattern, mask, start, start + count))
                filtered = any(k in rule for k in ('distinct_targets', 'target_verify', 'call_prefixes'))
                if rule.get('function_start') or filtered:
                    matched = []
                    for pos in positions:
                        vm = image.vm(pos)
                        address = image.function_of(vm) if rule.get('function_start') else vm - rule.get('offset', 0)
                        if address not in image.function_set:
                            continue
                        body = image.body(address)
                        offset = vm - address
                        if 0 <= offset <= len(body) - len(pattern) and _native_candidate_ok(image, body, address, offset, rule):
                            matched.append((address, offset))
                    if len(matched) != 1:
                        errors.append(f'{name}: expected one verified match, found {len(matched)}')
                        continue
                    resolved[name], matched_sites[name] = matched[0]
                else:
                    if len(positions) != 1:
                        errors.append(f'{name}: expected one verified match, found {len(positions)}')
                        continue
                    address = image.vm(positions[0]) - rule.get('offset', 0)
                    image.body(address)
                    resolved[name] = address
            except RuntimeError as error:
                errors.append(f'{name}: {error}')
    for module, members in modules.items():
        try:
            require(any('registration_anchor' in rule for _, rule, _ in members),
                    'At least one independent registration anchor is required')
            needle = b'\0' + module.encode() + b'\0'
            strings = [vm + pos + 1 - start for _, vm, _, start, size in image.segments
                       for pos in scan(image.data, needle, b'\xff' * len(needle), start, start + size, alignment=1)]
            require(strings, f'{module}: module name was not found')
        except RuntimeError as error:
            errors.append(f'{module} method table: {error}')
            continue
        candidates = []
        refs = set()
        for string in strings:
            low = struct.pack('<I', string & 0xffffffff)
            for segment, _, _, start, size in image.segments:
                if segment != '__TEXT':
                    refs.update(pos for pos in scan(image.data, low, b'\xff' * 4, start, start + size, alignment=8)
                                if pos + 8 <= start + size and
                                struct.unpack_from('<Q', image.data, pos)[0] & 0xfffffffff == string)
        for ref in refs:
            for delta in range(-80, 81, 8):
                if ref + delta < 0 or ref + delta + 8 > len(image.data):
                    continue
                pointer = struct.unpack_from('<Q', image.data, ref + delta)[0] & 0xfffffffff
                biases = ((metadata.module_bias,) if hasattr(metadata, 'module_bias')
                          else (-1, -2))
                for bias in biases:
                    found = {}
                    try:
                        for name, rule, token in members:
                            entry = image.file(pointer + (token + bias) * 8, 8)
                            address = struct.unpack_from('<Q', image.data, entry)[0] & 0xfffffffff
                            body = image.body(address)
                            anchor = rule.get('registration_anchor')
                            if anchor is not None and anchor.get('abi') == 'callback':
                                callback_slot(image, address, anchor.get('arguments', 0))
                            elif anchor is not None and anchor.get('abi') == 'cached-callback':
                                cached_callback_slot(image, address,
                                                     anchor.get('arguments', rule.get('arguments', 0)),
                                                     resolver_for(anchor, resolved, rule.get('resolver')))
                            elif anchor is not None and len(instruction_sites(body, anchor)) != 1:
                                break
                            found[name] = address
                        else:
                            candidates.append(tuple(sorted(found.items())))
                    except RuntimeError:
                        continue
        try:
            resolved.update(dict(unique(candidates, f'{module} native method table')))
        except RuntimeError as error:
            errors.append(f'{module} method table: {error}')
    for name, rule in dependent.items():
        parent_name = rule.get('from_function', rule.get('thunk_of'))
        if parent_name not in resolved:
            errors.append(f'{name}: base function {parent_name} was not resolved')
            continue
        try:
            parent = resolved[parent_name]
            if 'thunk_of' in rule:
                # A thunk is a single-instruction function holding only `B parent`.
                thunks = []
                for function in image.functions:
                    if function == parent or not image.code(function):
                        continue
                    body = image.body(function)
                    if (len(body) == 4 and struct.unpack('<I', body)[0] & 0xfc000000 == 0x14000000 and
                            branch_target(body, function, 0) == parent):
                        thunks.append(function)
                target = unique(thunks, name)
            else:
                body = image.body(parent)
                if 'pattern' in rule:
                    pos = unique(scan(body, *rule_bytes(rule)), name)
                else:
                    require(parent_name in matched_sites, f'{name}: base function has no verified instruction site')
                    pos = matched_sites[parent_name]
                target = branch_target(body, parent, pos + rule.get('call_at', 0))
                require(target is not None, f'{name}: expected direct branch target')
                image.body(target)
            resolved[name] = target
        except RuntimeError as error:
            errors.append(f'{name}: {error}')
    for name, address in resolved.items():
        try:
            verify_function(image, address, rules[name], resolved)
        except RuntimeError as error:
            errors.append(f'{name} validation: {error}')
    if errors:
        raise RuntimeError('Function signature checks failed:\n' + '\n'.join(f'- {error}' for error in errors))
    return resolved


