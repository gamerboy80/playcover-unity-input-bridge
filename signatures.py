"""Read-only, fail-closed ARM64/IL2CPP profile resolution. No runtime dependencies."""
import bisect
import copy
import hashlib
import json
import struct

from macho import _commands
from profiles import require, validate


def unique(values, label):
    values = list(dict.fromkeys(values))
    require(len(values) == 1, f'{label}: expected one verified match, found {len(values)}. This build needs review.')
    return values[0]


def matches(data, pattern, mask):
    return len(data) == len(pattern) and all((a & m) == (b & m) for a, b, m in zip(data, pattern, mask))


def scan(data, pattern, mask, start=0, end=None, alignment=4):
    require(len(pattern) == len(mask) and len(pattern) > 0, 'Invalid signature length')
    end = len(data) if end is None else end
    runs, begin = [], None
    for i, value in enumerate(mask + b'\0'):
        if value == 255 and begin is None:
            begin = i
        elif value != 255 and begin is not None:
            runs.append((begin, i))
            begin = None
    require(runs, 'A signature needs fixed bytes')
    lo, hi = max(runs, key=lambda pair: pair[1] - pair[0])
    require(hi - lo >= 2, 'A signature needs at least two consecutive fixed bytes')
    cursor = start + lo
    while cursor < end:
        found = data.find(pattern[lo:hi], cursor, end)
        if found < 0:
            break
        cursor = found + 1
        pos = found - lo
        if pos >= start and pos % alignment == 0 and pos + len(pattern) <= end and matches(data[pos:pos + len(pattern)], pattern, mask):
            yield pos


class Image:
    def __init__(self, data):
        self.data = data
        self.segments, self.sections, self.functions = [], {}, []
        for pos, cmd, size in _commands(data)[0]:
            if cmd == 0x19:
                name = data[pos + 8:pos + 24].rstrip(b'\0').decode()
                vm, length, offset, stored = struct.unpack_from('<4Q', data, pos + 24)
                require(offset + stored <= len(data), 'Truncated Mach-O segment')
                self.segments.append((name, vm, length, offset, stored))
                for i in range(struct.unpack_from('<I', data, pos + 64)[0]):
                    q = pos + 72 + i * 80
                    section = data[q:q + 16].rstrip(b'\0').decode()
                    addr, count, file_offset = struct.unpack_from('<QQI', data, q + 32)
                    self.sections[(name, section)] = (addr, count, file_offset)
            elif cmd == 0x26:
                offset, length = struct.unpack_from('<II', data, pos + 8)
                require(offset + length <= len(data), 'Truncated function-start table')
                address, value, shift = 0, 0, 0
                for byte in data[offset:offset + length]:
                    value |= (byte & 127) << shift
                    require(shift <= 63, 'Invalid function-start delta')
                    if byte & 128:
                        shift += 7
                    else:
                        if value == 0:
                            break
                        address += value
                        self.functions.append(address)
                        value, shift = 0, 0
            elif cmd == 0x2c:
                require(struct.unpack_from('<I', data, pos + 16)[0] == 0, 'Encrypted frameworks cannot be resolved')
        require(('__TEXT', '__text') in self.sections and self.functions, 'Missing executable sections or function boundaries')
        base = next(vm for name, vm, _, _, _ in self.segments if name == '__TEXT')
        self.functions = [base + value for value in self.functions]
        self.function_set = set(self.functions)

    def file(self, address, size=1, segment=None):
        for name, vm, _, offset, stored in self.segments:
            if vm <= address and address + size <= vm + stored and (segment is None or name == segment):
                return offset + address - vm
        raise RuntimeError(f'Address {address:#x} is outside the required file-backed segment')

    def vm(self, offset):
        for _, vm, _, start, stored in self.segments:
            if start <= offset < start + stored:
                return vm + offset - start
        raise RuntimeError('File offset is outside Mach-O segments')

    def code(self, address):
        start, count, _ = self.sections['__TEXT', '__text']
        return address % 4 == 0 and start <= address < start + count

    def function_of(self, address):
        require(self.code(address), f'{address:#x} is outside executable code')
        index = bisect.bisect_right(self.functions, address) - 1
        return self.functions[index] if index >= 0 else None

    def body(self, address):
        require(self.code(address) and address in self.function_set, f'{address:#x} is not a function entry')
        index = bisect.bisect_right(self.functions, address)
        start, count, _ = self.sections['__TEXT', '__text']
        end = start + count
        if index < len(self.functions):
            end = min(end, self.functions[index])
        pos = self.file(address, end - address)
        return self.data[pos:pos + end - address]


class Metadata:
    """Detect the examined unencrypted record layout by independent sentinel records."""
    def __init__(self, data):
        self.data = data
        sentinel = b'mscorlib\0\0mscorlib.dll\0'
        self.strings = unique(scan(data, sentinel, b'\xff' * len(sentinel), alignment=1), 'Metadata string pool')
        empty_s = sentinel.index(b'\0\0') + 1
        (self.type_tok0, self.type_stride, self.d_type_name,
         self.d_type_ns, self.d_type_mstart) = self._detect_types(data, empty_s)

        (self.method_tok0, self.method_stride, self.d_meth_decl,
         self.d_meth_name, self.d_meth_param, self.meth_lo, self.meth_hi) = self._detect_methods(data)

        self.classes = {}
        max_col = max(0, self.d_type_name, self.d_type_ns, self.d_type_mstart)
        for index in range(min(200000, (len(data) - self.type_tok0) // self.type_stride)):
            base = self.type_tok0 + index * self.type_stride
            if base + max_col + 4 > len(data):
                break
            if struct.unpack_from('<I', data, base)[0] >> 24 != 2:
                break
            name = self.text(struct.unpack_from('<I', data, base + self.d_type_name)[0])
            namespace = self.text(struct.unpack_from('<I', data, base + self.d_type_ns)[0])
            mstart = struct.unpack_from('<I', data, base + self.d_type_mstart)[0]
            self.classes.setdefault((namespace, name), []).append((index, mstart))
        require(len(self.classes) > 100, 'Metadata type table is incomplete')

    def _names_at(self, column, stride, names):
        for row, name in enumerate(names):
            index = struct.unpack_from('<I', self.data, column + row * stride)[0]
            start = self.strings + index
            if index >= 32 * 1024 * 1024 or not self.data.startswith(b'\0' + name + b'\0', start - 1):
                return False
        return True

    def _detect_types(self, data, empty_s):
        candidates = []
        for tok0 in scan(data, struct.pack('<I', 0x02000001), b'\xff' * 4, alignment=4):
            for stride in range(64, 129, 4):
                if tok0 + 3 * stride + 4 > len(data):
                    continue
                if (struct.unpack_from('<I', data, tok0 + stride)[0] != 0x02000002 or
                        struct.unpack_from('<I', data, tok0 + 2 * stride)[0] != 0x02000003):
                    continue
                offsets = [d for d in range(-(stride - 4), stride, 4)
                           if 0 <= tok0 + d and tok0 + 2 * stride + d + 4 <= len(data)]
                name_cols = [d for d in offsets
                             if self._names_at(tok0 + d, stride, (b'<Module>', b'Locale'))]
                mstart_cols = [d for d in offsets
                               if struct.unpack_from('<I', data, tok0 + d)[0] == 0xffffffff
                               and struct.unpack_from('<I', data, tok0 + stride + d)[0] == 0
                               and 1 <= struct.unpack_from('<I', data, tok0 + 2 * stride + d)[0] <= 20]
                ns_cols = [d for d in offsets
                           if struct.unpack_from('<I', data, tok0 + d)[0] == empty_s
                           and struct.unpack_from('<I', data, tok0 + stride + d)[0] == empty_s]
                for d_name in name_cols:
                    for d_mstart in mstart_cols:
                        for d_ns in ns_cols:
                            cols = (0, d_name, d_mstart, d_ns)
                            if len(set(cols)) != 4 or max(cols) - min(cols) >= stride:
                                continue
                            module_s = struct.unpack_from('<I', data, tok0 + d_name)[0]
                            if self._valid_type_table(data, tok0, stride, d_name, d_ns, max(cols), empty_s, module_s):
                                candidates.append((tok0, stride, d_name, d_ns, d_mstart))
        return unique(candidates, 'IL2CPP type records')

    def _valid_type_table(self, data, tok0, stride, d_name, d_ns, max_col, empty_s, module_s):
        for r in range(100):
            base = tok0 + r * stride
            if base + max_col + 4 > len(data) or struct.unpack_from('<I', data, base)[0] >> 24 != 2:
                return False
            try:
                self.text(struct.unpack_from('<I', data, base + d_name)[0])
                self.text(struct.unpack_from('<I', data, base + d_ns)[0])
            except RuntimeError:
                return False
        # Another assembly can distinguish the namespace column from a neighboring row's.
        for r in range(min(200000, (len(data) - tok0) // stride)):
            base = tok0 + r * stride
            if base + max_col + 4 > len(data):
                break
            tok = struct.unpack_from('<I', data, base)[0]
            if tok >> 24 != 2:
                break
            if tok == 0x02000001 and struct.unpack_from('<I', data, base + d_name)[0] == module_s:
                ns = struct.unpack_from('<I', data, base + d_ns)[0]
                if ns != empty_s and ns != 0xffffffff:
                    return False
        return True

    def _detect_methods(self, data):
        candidates = []
        for tok0 in scan(data, struct.pack('<I', 0x06000001), b'\xff' * 4, alignment=2):
            for stride in range(24, 65, 2):
                if tok0 + 3 * stride + 4 > len(data):
                    continue
                if (struct.unpack_from('<I', data, tok0 + stride)[0] != 0x06000002 or
                        struct.unpack_from('<I', data, tok0 + 2 * stride)[0] != 0x06000003):
                    continue
                word_offsets = [d for d in range(-(stride - 4), stride - 3, 2)
                                if 0 <= tok0 + d and tok0 + 2 * stride + d + 4 <= len(data)]
                decl_cols = [d for d in word_offsets
                             if all(struct.unpack_from('<I', data, tok0 + r * stride + d)[0] == 1 for r in range(3))]
                name_cols = [d for d in word_offsets
                             if self._names_at(tok0 + d, stride, (b'.ctor', b'GetText', b'GetText'))]
                param_cols = [d for d in range(-(stride - 1), stride)
                              if 0 <= tok0 + d and tok0 + 2 * stride + d < len(data)
                              and data[tok0 + d] == 0 and data[tok0 + stride + d] == 1 and data[tok0 + 2 * stride + d] == 2]
                for d_decl in decl_cols:
                    for d_name in name_cols:
                        if abs(d_decl) < 4 or abs(d_name) < 4 or abs(d_decl - d_name) < 4:
                            continue
                        for d_param in param_cols:
                            if any(a <= d_param < a + 4 for a in (0, d_decl, d_name)):
                                continue
                            lo = min(0, d_decl, d_name, d_param)
                            hi = max(4, d_decl + 4, d_name + 4, d_param + 1)
                            if hi - lo <= stride:
                                candidates.append((tok0, stride, d_decl, d_name, d_param, lo, hi))
        return unique(candidates, 'IL2CPP method records')

    def text(self, offset):
        if offset == 0xffffffff:
            return ''
        require(offset < 32 * 1024 * 1024 and self.strings + offset < len(self.data), 'Invalid metadata string index')
        start = self.strings + offset
        end = self.data.find(b'\0', start, start + 4096)
        require(end >= 0, 'Unterminated metadata name')
        try:
            return self.data[start:end].decode('utf-8')
        except UnicodeDecodeError as error:
            raise RuntimeError('Metadata names use an unsupported encoding') from error

    def method(self, spec):
        require(0 <= spec['parameters'] < 256, 'Unsupported method parameter count')
        namespace, name = spec['namespace'], spec['class']
        results = []
        for index, first in self.classes.get((namespace, name), []):
            if first == 0xffffffff:
                continue
            for j in range(first, first + 20000):
                base = self.method_tok0 + j * self.method_stride
                require(base + self.meth_lo >= 0 and base + self.meth_hi <= len(self.data), 'Truncated method table')
                decl = struct.unpack_from('<I', self.data, base + self.d_meth_decl)[0]
                if decl != index:
                    break
                string = struct.unpack_from('<I', self.data, base + self.d_meth_name)[0]
                if self.text(string) == spec['method'] and self.data[base + self.d_meth_param] == spec['parameters']:
                    token = struct.unpack_from('<I', self.data, base)[0]
                    require(token >> 24 == 6, 'Invalid method token')
                    results.append(token & 0xffffff)
        return unique(results, f'{namespace}.{name}.{spec["method"]}')


def rule_bytes(rule):
    pattern = bytes.fromhex(rule['pattern'])
    mask = bytes.fromhex(rule.get('mask', 'ff' * len(pattern)))
    require(len(pattern) == len(mask) and 4 <= len(pattern) <= 4096 and len(pattern) % 4 == 0, 'Invalid ARM64 signature')
    return pattern, mask


def instruction_sites(body, rule):
    pattern, mask = rule_bytes(rule)
    if rule.get('search'):
        return list(scan(body, pattern, mask))
    offset = rule.get('offset', 0)
    return [offset] if matches(body[offset:offset + len(pattern)], pattern, mask) else []


class HsrMethods:
    """Resolve managed names through the verified MHY tables and native index."""

    def __init__(self, image, data, contract, wanted):
        require(data.startswith(b'MHY\0'), 'Unsupported HSR metadata header')
        helpers = resolve_functions(image, None, contract['helpers'])
        locations = {}
        for name, rule in contract['locations'].items():
            function = helpers[rule['function']]
            offset = unique(scan(image.body(function), *rule_bytes(rule)), f'HSR {name} table reference')
            locations[name] = decode(image, function + offset, 'adrp-add')

        def table(name, stride):
            pos = image.file(locations[name], 8)
            start, size = struct.unpack_from('<II', image.data, pos)
            start += 0x208
            require(size >= stride and start + size <= len(data), f'Invalid HSR {name} table bounds')
            return start, size // stride

        types, type_count = table('types', 70)
        methods, method_count = table('methods', 26)
        strings = 0x208 + struct.unpack_from('<I', image.data, image.file(locations['strings'], 4))[0]
        require(strings < len(data), 'Invalid HSR string table bounds')
        pointers = struct.unpack_from('<Q', image.data, image.file(locations['pointers'], 8))[0]
        self.image, self.index, self.classes, self.class_methods = image, {}, {}, {}

        def name(token):
            if token == 0xffffffff:
                return ''
            if token & 0x80000000:
                length, offset = (token >> 23) & 255, token & 0x7fffff
            else:
                length, offset = token >> 25, token & 0x1ffffff
            start = strings + offset
            size = (length + 7) & ~7
            require(start + size <= len(data), 'Invalid HSR metadata name offset')
            mask = (1 << 64) - 1
            key = ((offset * 0x2b223d8800a99250 + 0x7fe5c12e5e83991b) & mask) ^ 0x1116ec07046b892f
            decoded = bytearray()
            for (block,) in struct.iter_unpack('<Q', data[start:start + size]):
                decoded.extend((block ^ key).to_bytes(8, 'little'))
                key = (key + 0x603a0ce018305482) & mask
            return decoded[:length].decode('utf-8', errors='replace')

        for i in range(type_count):
            row = types + i * 70
            cls = name(struct.unpack_from('<I', data, row)[0] ^ 0x6aec8c0d)
            if cls not in wanted:
                continue
            self.classes.setdefault(cls, []).append(i)
            first = struct.unpack_from('<I', data, row + 0x24)[0] ^ 0x37105e01
            count = (struct.unpack_from('<H', data, row + 0x36)[0] - 0x4abf) & 0xffff
            require(not count or first + count <= method_count, f'Invalid HSR method range for {cls}')
            for j in range(first, first + count):
                key = (((j * 0x4fbdb37d09) >> 14) * 0xa417dd) ^ 0x4f09b4
                raw = struct.unpack_from('<I', data, methods + j * 26 + 4)[0]
                method = name(((raw ^ 0x6677ebb1) - key) & 0xffffffff)
                if method in wanted[cls]:
                    entry = image.file(pointers + j * 8, 8, '__DATA_CONST')
                    address = struct.unpack_from('<Q', image.data, entry)[0]
                    self.index.setdefault((cls, method), []).append(address)
                    self.class_methods.setdefault(i, {}).setdefault(method, []).append(address)

    def type_index(self, rule, functions):
        candidates = self.classes.get(rule['class'], [])
        if 'method' in rule:
            candidates = [index for index in candidates
                          if functions[rule['function']] in self.class_methods.get(index, {}).get(rule['method'], [])]
        return unique(candidates, 'IL2CPP type ' + rule['class'])

    def address(self, rule):
        candidates = []
        overloads = self.index.get((rule['class'], rule['method']), ())
        sibling_method = rule.get('shares_callback_with')
        if sibling_method:
            owners = (idx for idx in self.classes.get(rule['class'], ())
                      if sibling_method in self.class_methods.get(idx, {}))
            methods = self.class_methods[unique(owners, f'{rule["class"]}.{sibling_method} declaring type')]
            sibling = unique(methods[sibling_method], sibling_method)
            sibling_slot = callback_slot(self.image, sibling, rule['arguments'])
            overloads = methods.get(rule['method'], ())
        for address in overloads:
            if not address:
                continue
            body = self.image.body(address)
            if sibling_method:
                if address == sibling:
                    continue
                try:
                    slot = callback_slot(self.image, address, rule['arguments'])
                except RuntimeError:
                    continue
                if slot != sibling_slot:
                    continue
            if 'verify' in rule and not instruction_sites(body, rule['verify']):
                continue
            if rule.get('tail_calls_overload'):
                if len(body) < 8:
                    continue
                branch = struct.unpack_from('<I', body, 4)[0]
                target = address + 4 + signed(branch & 0x3ffffff, 26) * 4
                if branch >> 26 != 5 or target == address or target not in overloads:
                    continue
            candidates.append(address)
        return unique(candidates, f'{rule["class"]}.{rule["method"]}')


def callback_slot(image, address, arguments=0):
    body = image.body(address)
    require(len(body) >= 12, 'Truncated callback wrapper')
    words = [word for word, in struct.iter_unpack('<I', body[:24])]
    page = words[0]
    require(page & 0x9f000000 == 0x90000000, 'Expected ADRP in callback wrapper')
    slot = (address & ~4095) + signed(((page >> 5) & 0x7ffff) * 4 + ((page >> 29) & 3), 21) * 4096
    base = page & 31
    scratch = [base]
    at = 1
    if words[at] & 0xffc00000 == 0x91000000:
        slot = decode(image, address, 'adrp-add')
        base = words[at] & 31
        scratch.append(base)
        at += 1
    if words[at] & 0xffe00000 == 0x52800000:
        index = words[at] & 31
        require(index != base, 'Callback index clobbers the slot base')
        scratch.append(index)
        displacement = (words[at] >> 5) & 65535
        at += 1
        require(at < len(words), 'Truncated indexed callback wrapper')
        if words[at] & 0xffe00000 == 0x72a00000:
            require(words[at] & 31 == index, 'Invalid callback index register chain')
            displacement |= ((words[at] >> 5) & 65535) << 16
            at += 1
        require(at + 1 < len(words), 'Truncated indexed callback wrapper')
        load = words[at]
        require(load & 0xffe0fc00 == 0xf8606800 and (load >> 16) & 31 == index,
                'Invalid indexed callback load')
        slot += displacement
    else:
        require(at + 1 < len(words), 'Truncated callback wrapper')
        load = words[at]
        require(load & 0xffc00000 == 0xf9400000, 'Expected 64-bit callback slot load')
        slot += ((load >> 10) & 4095) * 8
    require((load >> 5) & 31 == base, 'Invalid callback load base')
    scratch.append(load & 31)
    require(all(arguments <= reg <= 17 for reg in scratch),
            'Callback wrapper clobbers a reserved or argument register')
    require(words[at + 1] == (0xd61f0000 | ((load & 31) << 5)), 'Callback wrapper does not branch to its loaded pointer')
    require(slot % 8 == 0 and any(segment == '__DATA' and vm <= slot and slot + 8 <= vm + size
                                  for segment, vm, size, _, _ in image.segments),
            'Callback slot is misaligned or outside writable data')
    return slot


def verify_function(image, address, rule):
    body = image.body(address)
    require(rule.get('abi') in (None, 'callback'), 'Unsupported function ABI check')
    if 'verify' in rule:
        require(len(instruction_sites(body, rule['verify'])) == 1,
                'method found, but required instructions changed')
    if rule.get('abi') == 'callback':
        callback_slot(image, address, rule.get('arguments', 0))
    # Existing contracts can still request an explicit entry signature.
    if 'pattern' in rule and 'method' in rule:
        pattern, mask = rule_bytes(rule)
        offset = rule.get('offset', 0)
        require(matches(body[offset:offset + len(pattern)], pattern, mask),
                'method found, but legacy entry signature changed')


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
    same = rule.get('same_target')
    if same is not None:
        require(len(same) >= 2, 'same_target requires at least two offsets')
        targets = [branch_target(body, address, site_offset + at) for at in same]
        if any(t is None or t not in image.function_set for t in targets) or len(set(targets)) != 1:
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
        elif 'from_function' in rule:
            dependent[name] = rule
        else:
            try:
                pattern, mask = rule_bytes(rule)
                _, count, start = image.sections['__TEXT', '__text']
                positions = list(scan(image.data, pattern, mask, start, start + count))
                filtered = any(k in rule for k in ('same_target', 'distinct_targets', 'target_verify', 'call_prefixes'))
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
            require(any('registration_anchor' in rule or 'pattern' in rule for _, rule, _ in members),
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
                for bias in (-1, -2):
                    found = {}
                    try:
                        for name, rule, token in members:
                            entry = image.file(pointer + (token + bias) * 8, 8)
                            address = struct.unpack_from('<Q', image.data, entry)[0] & 0xfffffffff
                            body = image.body(address)
                            anchor = rule.get('registration_anchor', rule if 'pattern' in rule else None)
                            if anchor is not None and anchor.get('abi') == 'callback':
                                callback_slot(image, address, anchor.get('arguments', 0))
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
        parent_name = rule['from_function']
        if parent_name not in resolved:
            errors.append(f'{name}: base function {parent_name} was not resolved')
            continue
        try:
            parent = resolved[parent_name]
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
            verify_function(image, address, rules[name])
        except RuntimeError as error:
            errors.append(f'{name} validation: {error}')
    if errors:
        raise RuntimeError('Function signature checks failed:\n' + '\n'.join(f'- {error}' for error in errors))
    return resolved


def signed(value, bits):
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


def branch_target(body, function, offset, allow_branch=True):
    if offset % 4 == 0 and 0 <= offset <= len(body) - 4:
        instruction = struct.unpack_from('<I', body, offset)[0]
        opcode = instruction & 0xfc000000
        if opcode == 0x94000000 or (allow_branch and opcode == 0x14000000):
            return function + offset + signed(instruction & 0x3ffffff, 26) * 4


def direct_call_target(body, function, offset):
    return branch_target(body, function, offset, allow_branch=False)


def static_load_offsets(body, result_register=None, dereference=False):
    """Locate slot -> static storage -> member loads in a resolved ZZZ function."""
    for offset in range(0, len(body) - 19, 4):
        page, add, storage, member, load = struct.unpack_from('<5I', body, offset)
        if (page & 0x9f000000 != 0x90000000 or add & 0xffc00000 != 0x91000000 or
                storage & 0xffc00000 != 0xf9400000 or 31 in (page & 31, add & 31, storage & 31) or
                page & 31 != (add >> 5) & 31 or add & 31 != (storage >> 5) & 31):
            continue
        end = offset + 20
        if member & 0xff800000 == 0x91000000:
            if (load & 0xffc00000 != 0xf9400000 or member & 31 == 31 or
                    storage & 31 != (member >> 5) & 31 or member & 31 != (load >> 5) & 31):
                continue
        elif member & 0xffe00000 == 0x52800000 and load & 0xffe00000 == 0x72a00000:
            index = member & 31
            if index in (31, storage & 31) or load & 31 != index or end + 4 > len(body):
                continue
            load, = struct.unpack_from('<I', body, end)
            end += 4
            if (load & 0xffe0fc00 != 0xf8606800 or (load >> 16) & 31 != index or
                    (load >> 5) & 31 != storage & 31):
                continue
        else:
            continue
        if load & 31 == 31 or (result_register is not None and load & 31 != result_register):
            continue
        if dereference:
            if end + 12 > len(body):
                continue
            first, pointer, second = struct.unpack_from('<3I', body, end)
            if (first & 0xff00001f != 0xb4000000 | (load & 31) or
                    pointer & 0xffc00000 != 0xf9400000 or (pointer >> 5) & 31 != load & 31 or
                    pointer & 31 == 31 or second & 0xff00001f != 0xb4000000 | (pointer & 31)):
                continue
        yield offset


def decode(image, address, kind):
    if kind == 'return-pc':
        previous = struct.unpack_from('<I', image.data, image.file(address - 4, 4))[0]
        require(previous & 0xfffffc1f == 0xd63f0000, 'Expected BLR before input return address')
        return address
    def words(count):
        return struct.unpack_from(f'<{count}I', image.data, image.file(address, count * 4))

    if kind == 'static-field':
        first, = words(1)
        kind = 'mov32' if first & 0xffe00000 == 0x52800000 else 'add-load'
    if kind in ('adrp-add', 'adrp-add-load'):
        a, b, *remaining = words(3 if kind == 'adrp-add-load' else 2)
        require(a & 0x9f000000 == 0x90000000 and b & 0xffc00000 == 0x91000000 and
                31 not in (a & 31, b & 31) and (a & 31) == ((b >> 5) & 31), 'Invalid ADRP/ADD register chain')
        value = ((address & ~4095) + signed(((a >> 5) & 0x7ffff) * 4 + ((a >> 29) & 3), 21) * 4096 + ((b >> 10) & 4095))
        if kind == 'adrp-add-load':
            c = remaining[0]
            require(c & 0xffc00000 == 0xf9400000 and ((c >> 5) & 31) == (b & 31), 'Invalid global load chain')
            value += ((c >> 10) & 4095) * 8
        return value
    if kind == 'add-load':
        a, b = words(2)
        require(a & 0xff000000 == 0x91000000 and b & 0x3b400000 == 0x39400000 and
                (a & 31) == ((b >> 5) & 31), 'Invalid ADD/load register chain')
        return (((a >> 10) & 4095) << (12 if a & (1 << 22) else 0)) + (((b >> 10) & 4095) << (b >> 30))
    if kind == 'load':
        a, = words(1)
        require(a & 0x3b400000 == 0x39400000, 'Expected an unsigned load')
        return ((a >> 10) & 4095) << (a >> 30)
    if kind == 'pair-load':
        a, = words(1)
        require(a & 0xffc00000 == 0xa9400000, 'Expected a 64-bit pair load')
        value = signed((a >> 15) & 127, 7) * 8
        require(value >= 0, 'Negative object-field offset')
        return value
    if kind == 'mov32':
        a, b = words(2)
        require(a & 0xffe00000 == 0x52800000 and b & 0xffe00000 == 0x72a00000 and
                (a & 31) == (b & 31), 'Expected MOVZ/MOVK offset pair')
        return ((a >> 5) & 65535) | (((b >> 5) & 65535) << 16)
    raise RuntimeError(f'Unknown extraction: {kind}')


def resolve_profile(binary, metadata_bytes, template, contract, version):
    require(contract['schema_version'] == 1 and contract['bundle_id'] == template['bundle_id'], 'Invalid signature contract')
    for group in ('addresses', 'fields'):
        missing = template['bridge'][group].keys() - contract[group].keys()
        if group == 'addresses' and template['bridge']['backend'] == 'unity-input-system-v1':
            missing.discard('ReadVector2')  # The resolver disables this optional diagnostic.
        require(not missing, f'No signature rule for template {group}: {", ".join(sorted(missing))}')
    image = Image(binary)
    require(contract.get('metadata', 'zzz') in ('zzz', 'none'), 'Unsupported metadata resolution mode')
    metadata = Metadata(metadata_bytes) if contract.get('metadata', 'zzz') == 'zzz' else None
    patch_rules = contract['patches']
    patch_functions = {patch_rules[edit['name']]['function'] for edit in template['patches']
                       if edit['name'] in patch_rules}
    function_rules = {name: rule for name, rule in contract['functions'].items()
                      if not rule.get('test_only') or (template.get('test_only') and name in patch_functions)}
    framework_hash = hashlib.sha256(binary).hexdigest()
    managed = contract.get('managed')
    if managed and framework_hash != managed['legacy_sha256']:
        patch_rules = {**patch_rules, **managed['patches']}
        needed = set(contract['addresses'].values())
        needed.update(rule['function'] for rule in contract['extract'].values())
        for patch in template['patches']:
            rule = patch_rules[patch['name']]
            needed.update(rule[key] for key in ('function', 'calls', 'call_to') if key in rule)
        function_rules = {name: rule for name, rule in {**function_rules, **managed['functions']}.items()
                          if name in needed}
        wanted = {}
        for rule in function_rules.values():
            if 'method' in rule:
                names = wanted.setdefault(rule['class'], set())
                names.add(rule['method'])
                if 'shares_callback_with' in rule:
                    names.add(rule['shares_callback_with'])
        metadata = HsrMethods(image, metadata_bytes, managed, wanted)
    functions = resolve_functions(image, metadata, function_rules)
    values, evidence, errors = {}, {}, []
    for name, rule in contract['extract'].items():
        try:
            at = functions[rule['function']]
            if rule['kind'] == 'callback-slot':
                value = callback_slot(image, at, rule['arguments'])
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
    suffix = '-platform-pc-settings-test' if template.get('test_only') else ''
    result.update(id=f'{template["bundle_id"]}-{version}{suffix}', version=version,
                  original_sha256=framework_hash)
    for name, source in contract['addresses'].items():
        value = functions[source] if source in functions else values[source]
        if name == 'Statics' or name.endswith('Slot'):
            require(any(segment == '__DATA' and vm <= value and value + 8 <= vm + size
                        for segment, vm, size, _, _ in image.segments), f'{name} is outside writable data')
        else:
            require(image.code(value), f'{name} is outside executable code')
        result['bridge']['addresses'][name] = hex(value)
    for name, source in contract['fields'].items():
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
    if template['bridge']['backend'] == 'unity-input-system-v1':
        result['bridge']['addresses']['ReadVector2'] = '0x0'
    result['resolution'] = {'contract': contract['id'],
                            'contract_sha256': hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest(),
                            'metadata_sha256': hashlib.sha256(metadata_bytes).hexdigest(),
                            'functions': {k: hex(v) for k, v in functions.items()}, 'extractions': evidence,
                            'runtime_validated': False}
    result['validation']['keyboard_mouse'] = 'Resolved from verified native signatures and backend layout checks. Physical gameplay verification pending.'
    result['validation']['trackpad'] = 'Shared trackpad conversion retained. Physical verification pending on this build.'
    return validate(result, result['id'])
