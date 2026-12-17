"""Read-only, fail-closed ARM64/IL2CPP profile resolution. No runtime dependencies."""
import bisect
import copy
import hashlib
import json
import struct

from macho import _commands
from profiles import contract_sha256, require, validate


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


class EndfieldMetadata:
    """Strict IL2CPP v29 reader for standard metadata headers and tables."""
    type_stride = 92
    method_stride = 32
    image_stride = 40
    module_bias = -1

    def __init__(self, data):
        self.data = data
        require(len(data) >= 0x110, 'Truncated IL2CPP v29 metadata header')
        magic, version = struct.unpack_from('<Ii', data, 0)
        require(magic == 0xfab11baf and version == 29, 'Unsupported IL2CPP metadata header')
        literal_offset, literal_size = struct.unpack_from('<II', data, 8)
        require(literal_offset >= 0x110 and literal_offset + literal_size <= len(data),
                'Invalid IL2CPP string-literal table bounds')
        self.strings, self.string_size = struct.unpack_from('<II', data, 24)
        require(self.strings >= 0x110 and self.string_size > 0 and
                self.strings + self.string_size <= len(data) and
                data[self.strings + self.string_size - 1] == 0,
                'Invalid IL2CPP string table bounds')

        def table(label, offset, size, stride):
            require(offset >= 0x110 and size > 0 and size % stride == 0 and
                    offset + size <= len(data), f'Invalid IL2CPP {label} table bounds')
            return offset, size // stride

        self.methods_offset, self.method_count = table('method', *struct.unpack_from('<II', data, 48),
                                                       self.method_stride)
        self.types_offset, self.type_count = table('type', *struct.unpack_from('<II', data, 160),
                                                   self.type_stride)
        self.images_offset, self.image_count = table('image', *struct.unpack_from('<II', data, 168),
                                                     self.image_stride)
        self._cache = {}

        self._type_name = []
        self._type_namespace = []
        self._type_start = []
        self._type_count = []
        for index in range(self.type_count):
            base = self.types_offset + index * self.type_stride
            name, namespace = struct.unpack_from('<II', data, base)
            self._check_string(name)
            self._check_string(namespace)
            start = struct.unpack_from('<I', data, base + 36)[0]
            count = struct.unpack_from('<H', data, base + 68)[0]
            if start == 0xffffffff:
                require(count == 0, f'Invalid IL2CPP type method range at type {index}')
            else:
                require(count > 0 and start + count <= self.method_count,
                        f'Invalid IL2CPP type method range at type {index}')
            self._type_name.append(name)
            self._type_namespace.append(namespace)
            self._type_start.append(start)
            self._type_count.append(count)

        ranges = sorted((start, count, index) for index, (start, count) in
                        enumerate(zip(self._type_start, self._type_count)) if start != 0xffffffff)
        cursor = 0
        for start, count, _ in ranges:
            require(start == cursor, 'IL2CPP type method ranges are not contiguous')
            cursor += count
        require(cursor == self.method_count, 'IL2CPP type method ranges do not cover every method')

        self.image_names = []
        self.image_of_type = [None] * self.type_count
        image_types = []
        intervals = []
        for index in range(self.image_count):
            base = self.images_offset + index * self.image_stride
            name = struct.unpack_from('<I', data, base)[0]
            type_start, type_count = struct.unpack_from('<II', data, base + 8)
            self._check_string(name)
            require(type_count > 0 and type_start + type_count <= self.type_count,
                    f'Invalid IL2CPP image type range at image {index}')
            self.image_names.append(self.text(name))
            image_types.append((type_start, type_count))
            intervals.append((type_start, type_start + type_count, index))
        cursor = 0
        for start, end, index in sorted(intervals):
            require(start == cursor, 'IL2CPP image type ranges are not contiguous')
            for type_index in range(start, end):
                self.image_of_type[type_index] = index
            cursor = end
        require(cursor == self.type_count, 'IL2CPP image type ranges do not cover every type')

        self._image_method_start = [None] * self.image_count
        method_intervals = []
        for index, (type_start, type_count) in enumerate(image_types):
            starts = [self._type_start[type_index]
                      for type_index in range(type_start, type_start + type_count)
                      if self._type_start[type_index] != 0xffffffff]
            if not starts:
                continue
            first = min(starts)
            end = max(start + self._type_count[type_index]
                      for type_index in range(type_start, type_start + type_count)
                      for start in (self._type_start[type_index],)
                      if start != 0xffffffff)
            total = sum(self._type_count[type_index]
                        for type_index in range(type_start, type_start + type_count)
                        if self._type_start[type_index] != 0xffffffff)
            require(end - first == total, 'Invalid IL2CPP image method range')
            self._image_method_start[index] = first
            method_intervals.append((first, end, index))
        cursor = 0
        for first, end, index in sorted(method_intervals):
            require(first == cursor, 'IL2CPP image method ranges are not contiguous')
            cursor = end
        require(cursor == self.method_count, 'IL2CPP image method ranges do not cover every method')

        for start, count, type_index in ranges:
            image = self.image_of_type[type_index]
            origin = self._image_method_start[image]
            require(origin is not None, 'IL2CPP method has no owning image')
            for row in range(start, start + count):
                base = self.methods_offset + row * self.method_stride
                name, declaring = struct.unpack_from('<II', data, base)
                self._check_string(name)
                require(declaring == type_index, 'IL2CPP method declaring type is inconsistent')
                token = struct.unpack_from('<I', data, base + 20)[0]
                require(token >> 24 == 6 and (token & 0xffffff) == row - origin + 1,
                        'Invalid IL2CPP method token')

        self.classes = {}
        for type_index in range(self.type_count):
            key = (self.text(self._type_namespace[type_index]), self.text(self._type_name[type_index]))
            self.classes.setdefault(key, []).append(type_index)

    def _check_string(self, index):
        if index == 0xffffffff:
            return
        require(index < self.string_size, 'Invalid IL2CPP metadata string index')
        start = self.strings + index
        require(self.data.find(b'\0', start, self.strings + self.string_size) >= 0,
                'Unterminated IL2CPP metadata name')

    def text(self, index):
        if index == 0xffffffff:
            return ''
        if index in self._cache:
            return self._cache[index]
        require(index < self.string_size, 'Invalid IL2CPP metadata string index')
        start = self.strings + index
        end = self.data.find(b'\0', start, self.strings + self.string_size)
        require(end >= 0, 'Unterminated IL2CPP metadata name')
        try:
            value = self.data[start:end].decode('utf-8')
        except UnicodeDecodeError as error:
            raise RuntimeError('IL2CPP metadata names use an unsupported encoding') from error
        self._cache[index] = value
        return value

    def method(self, spec):
        require(0 <= spec['parameters'] < 65536, 'Unsupported method parameter count')
        namespace, name = spec['namespace'], spec['class']
        results = []
        for type_index in self.classes.get((namespace, name), []):
            if 'module' in spec and self.image_names[self.image_of_type[type_index]] != spec['module']:
                continue
            start = self._type_start[type_index]
            if start == 0xffffffff:
                continue
            for row in range(start, start + self._type_count[type_index]):
                base = self.methods_offset + row * self.method_stride
                string = struct.unpack_from('<I', self.data, base)[0]
                if (self.text(string) == spec['method'] and
                        struct.unpack_from('<H', self.data, base + 30)[0] == spec['parameters']):
                    token = struct.unpack_from('<I', self.data, base + 20)[0]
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


def is_adrp(word):
    return word & 0x9f000000 == 0x90000000


def adrp_page(pc, word):
    return (pc & ~4095) + signed((((word >> 5) & 0x7ffff) << 2) | ((word >> 29) & 3), 21) * 4096


def writable_slot(image, address, size=8):
    return (address % 8 == 0 and
            any(segment == '__DATA' and vm <= address and address + size <= vm + length
                for segment, vm, length, _, _ in image.segments))


def resolver_for(rule, functions, fallback=None):
    """Return the resolved address of a cached-callback rule's resolver, if it names one."""
    name = rule.get('resolver', fallback)
    if name is None:
        return None
    require(functions is not None and name in functions, f'resolver {name} was not resolved')
    return functions[name]


def callback_slot(image, address, arguments=0):
    body = image.body(address)
    require(len(body) >= 12, 'Truncated callback wrapper')
    words = [word for word, in struct.iter_unpack('<I', body[:24])]
    page = words[0]
    require(is_adrp(page), 'Expected ADRP in callback wrapper')
    slot = adrp_page(address, page)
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
    require(writable_slot(image, slot), 'Callback slot is misaligned or outside writable data')
    return slot


def _cached_instruction(word):
    """Decode the small ARM64 subset used by Endfield cached callback wrappers."""
    if is_adrp(word):
        return ('adrp', word & 31, word)
    if (word & 0xff800000) == 0x91000000:
        imm = (word >> 10) & 4095
        if word & (1 << 22):
            imm <<= 12
        return ('add', word & 31, (word >> 5) & 31, imm)
    if (word & 0xff800000) == 0xd1000000:
        imm = (word >> 10) & 4095
        if word & (1 << 22):
            imm <<= 12
        return ('sub', word & 31, (word >> 5) & 31, imm)
    if (word & 0xffe0ffe0) == 0xaa0003e0:
        return ('mov', word & 31, (word >> 16) & 31)
    if word >> 30 == 2 and (word >> 27) & 7 == 5 and not (word >> 26) & 1:
        mode = (word >> 23) & 7
        if mode in (1, 2, 3):
            return ('pair', 'load' if (word >> 22) & 1 else 'store', mode,
                    signed((word >> 15) & 127, 7) * 8, (word >> 5) & 31, word & 31,
                    (word >> 10) & 31)
    if (word & 0xffc00000) == 0xf9400000:
        return ('ldr', word & 31, (word >> 5) & 31, ((word >> 10) & 4095) * 8)
    if (word & 0xffc00000) == 0xf9000000:
        return ('str', word & 31, (word >> 5) & 31, ((word >> 10) & 4095) * 8)
    if (word & 0xff000000) == 0xb5000000:
        return ('cbnz', word & 31, signed((word >> 5) & 0x7ffff, 19) * 4)
    if (word & 0xfc000000) == 0x94000000:
        return ('bl', signed(word & 0x3ffffff, 26) * 4)
    if (word & 0xfffffc1f) == 0xd61f0000:
        return ('br', (word >> 5) & 31)
    if (word & 0xfc000000) == 0x14000000:
        return ('b', signed(word & 0x3ffffff, 26) * 4)
    return ('other', word)


def _cached_base(state, register):
    if register == 31:
        return ('sp', state['sp'])
    return state['regs'][register]


def _cached_address(base, offset):
    if base is None:
        raise RuntimeError('Unknown base register in cached callback wrapper')
    if base[0] == 'sp':
        return ('sp', base[1] + offset)
    if base[0] == 'addr':
        return ('mem', base[1] + offset)
    raise RuntimeError('Unsupported base register in cached callback wrapper')


def _cached_read(state, register):
    if register == 31:
        return ('zero',)
    return state['regs'][register]


def _cached_write(state, register, value):
    if register == 31:
        return
    state['regs'][register] = value


def _cached_initial_state():
    regs = [('arg', i) if i < 8 else ('initial', i) for i in range(31)]
    return {'regs': regs, 'sp': 0, 'memory': {}, 'slots': [], 'stores': [],
            'bls': [], 'guards': [], 'branch': None}


def _cached_step(image, state, instruction, pc, resolver=None):
    kind = instruction[0]
    if kind == 'adrp':
        _, rd, word = instruction
        _cached_write(state, rd, ('addr', adrp_page(pc, word)))
        return
    if kind in ('add', 'sub'):
        _, rd, rn, imm = instruction
        if kind == 'sub':
            imm = -imm
        if rn == 31:
            base = ('sp', state['sp'])
        else:
            base = state['regs'][rn]
        if base and base[0] == 'sp':
            result = ('sp', base[1] + imm)
            if rd == 31:
                state['sp'] = result[1]
            else:
                state['regs'][rd] = result
        elif base and base[0] == 'addr':
            if rd == 31:
                raise RuntimeError('SP writeback from non-stack base in cached callback wrapper')
            state['regs'][rd] = ('addr', base[1] + imm)
        else:
            if rd == 31:
                raise RuntimeError('Unknown stack update in cached callback wrapper')
            state['regs'][rd] = ('unknown',)
        return
    if kind == 'mov':
        _, rd, rm = instruction
        _cached_write(state, rd, _cached_read(state, rm))
        return
    if kind == 'pair':
        _, operation, mode, imm, rn, rt, rt2 = instruction
        base = _cached_base(state, rn)
        if mode == 3:
            effective = _cached_address(base, imm)
            writeback = effective
        elif mode == 2:
            effective = _cached_address(base, imm)
            writeback = None
        else:
            effective = _cached_address(base, 0)
            writeback = _cached_address(base, imm)
        if effective[0] == 'sp':
            first_key, second_key = effective, ('sp', effective[1] + 8)
        else:
            first_key, second_key = effective, ('mem', effective[1] + 8)
        if operation == 'store':
            state['memory'][first_key] = _cached_read(state, rt)
            state['memory'][second_key] = _cached_read(state, rt2)
        else:
            _cached_write(state, rt, state['memory'].get(first_key, ('unknown',)))
            _cached_write(state, rt2, state['memory'].get(second_key, ('unknown',)))
        if writeback is not None:
            if rn == 31:
                state['sp'] = writeback[1]
            else:
                state['regs'][rn] = writeback
        return
    if kind in ('ldr', 'str'):
        _, rt, rn, imm = instruction
        base = _cached_base(state, rn)
        key = _cached_address(base, imm)
        if kind == 'ldr':
            if key[0] == 'mem' and writable_slot(image, key[1]):
                value = ('slot', key[1])
                state['slots'].append((key[1], rt, pc))
            elif key[0] == 'sp':
                value = state['memory'].get(key, ('unknown',))
            else:
                value = ('load', key)
            _cached_write(state, rt, value)
        else:
            value = _cached_read(state, rt)
            if key[0] == 'mem':
                if not writable_slot(image, key[1]):
                    raise RuntimeError('Cached callback wrapper writes outside writable data')
                state['stores'].append((key[1], value, pc))
            else:
                state['memory'][key] = value
        return
    if kind == 'bl':
        offset = instruction[1]
        target = pc + offset
        require(target in image.function_set, 'Cached callback wrapper call is not a function entry')
        if resolver is not None:
            require(target == resolver, 'Cached callback wrapper calls an unexpected resolver')
        argument = _cached_read(state, 0)
        require(argument[0] == 'addr', 'Cached callback resolver argument is not a literal address')
        try:
            image.file(argument[1], 1)
        except RuntimeError as error:
            raise RuntimeError('Cached callback resolver argument is outside mapped data') from error
        state['bls'].append(target)
        for register in range(1, 19):
            state['regs'][register] = ('clobber',)
        state['regs'][0] = ('resolved',)
        state['regs'][30] = ('clobber', 'lr')
        return
    if kind == 'cbnz':
        state['guards'].append((instruction[1], _cached_read(state, instruction[1])))
        return
    if kind == 'br':
        state['branch'] = instruction[1]
        return
    raise RuntimeError('Unsupported instruction in cached callback wrapper')


def _cached_run(image, decoded, indices, address, resolver=None):
    state = _cached_initial_state()
    for index in indices:
        instruction = decoded[index][1]
        pc = address + index * 4
        _cached_step(image, state, instruction, pc, resolver)
        if instruction[0] == 'br':
            break
    return state


def cached_callback_slot(image, address, arguments=0, resolver=None):
    require(0 <= arguments <= 4, 'Unsupported cached callback argument count')
    body = image.body(address)
    require(len(body) >= 32 and len(body) % 4 == 0, 'Truncated cached callback wrapper')
    decoded = [(address + offset, _cached_instruction(word))
               for offset, (word,) in zip(range(0, len(body), 4), struct.iter_unpack('<I', body))]
    branches = [index for index, (_, ins) in enumerate(decoded) if ins[0] in ('b', 'cbnz', 'br')]
    require(len(branches) == 2 and branches[-1] == len(decoded) - 1 and
            decoded[-1][1][0] == 'br' and decoded[branches[0]][1][0] == 'cbnz',
            'Unexpected control flow in cached callback wrapper')
    conditional = branches[0]
    _, condition_register, displacement = decoded[conditional][1]
    target_pc = decoded[conditional][0] + displacement
    merge = (target_pc - address) // 4
    require(target_pc == address + merge * 4 and conditional + 1 < merge < len(decoded) - 1,
            'Cached callback resolver block is not a straight-line skip')
    for _, ins in decoded[conditional + 1:merge]:
        require(ins[0] not in ('b', 'cbnz', 'br'), 'Unexpected branch inside cached callback resolver block')

    taken_indices = list(range(0, conditional + 1)) + list(range(merge, len(decoded)))
    full_indices = list(range(0, len(decoded)))
    taken = _cached_run(image, decoded, taken_indices, address, resolver)
    full = _cached_run(image, decoded, full_indices, address, resolver)
    require(len(taken['slots']) == 1 and len(full['slots']) == 1 and
            taken['slots'][0][0] == full['slots'][0][0],
            'Cached callback slot load was not unique')
    slot = taken['slots'][0][0]
    require(taken['slots'][0][1:] == full['slots'][0][1:] and
            condition_register != 31 and
            taken['guards'] == [(condition_register, ('slot', slot))] and
            full['guards'] == [(condition_register, ('slot', slot))],
            'Cached callback guard does not test the loaded callback')
    require(not taken['stores'] and not taken['bls'], 'Cached callback cache-hit path resolves or writes the slot')
    require(len(full['bls']) == 1, 'Cached callback does not have one resolver call')
    require(len(full['stores']) == 1 and full['stores'][0][0] == slot and
            full['stores'][0][1] == ('resolved',),
            'Cached callback does not cache the resolver result in its slot')
    require(taken['branch'] is not None and full['branch'] is not None, 'Missing tail branch in cached callback wrapper')
    require(taken['branch'] != 31 and full['branch'] != 31 and taken['branch'] == full['branch'],
            'Cached callback tail branch differs between paths')
    require(taken['regs'][taken['branch']] == ('slot', slot),
            'Cached callback tail branch does not use the cached slot value')
    require(full['regs'][full['branch']] == ('resolved',),
            'Cached callback tail branch does not use the resolver result')
    for state in (taken, full):
        require(state['sp'] == 0, 'Cached callback wrapper does not restore the stack')
        for register in range(arguments):
            require(state['regs'][register] == ('arg', register),
                    'Cached callback wrapper does not preserve an argument register')
        for register in range(19, 31):
            require(state['regs'][register] == ('initial', register),
                    'Cached callback wrapper does not preserve a callee-saved register')
    return slot


def _clear_typed_registers(registers, register):
    for mapping in registers:
        mapping.pop(register, None)


def typed_static_chains(image, address):
    """Follow IL2CPP type-slot -> static-fields -> member load sequences."""
    body = image.body(address)
    address_register, class_register, static_register = {}, {}, {}
    chains = []
    for offset in range(0, len(body), 4):
        word, = struct.unpack_from('<I', body, offset)
        pc = address + offset
        if is_adrp(word):
            register = word & 31
            value = adrp_page(pc, word)
            _clear_typed_registers((class_register, static_register), register)
            address_register[register] = value
            continue
        if (word & 0xff800000) in (0x91000000, 0xd1000000):
            register, base = word & 31, (word >> 5) & 31
            delta = (word >> 10) & 4095
            if word & (1 << 22):
                delta <<= 12
            if word & 0xff800000 == 0xd1000000:
                delta = -delta
            if base in address_register or base in class_register or base in static_register:
                if base in address_register:
                    value = ('addr', address_register[base] + delta)
                elif base in class_register:
                    value = ('class', class_register[base])
                else:
                    value = ('static', static_register[base])
                _clear_typed_registers((class_register, static_register), register)
                if value[0] == 'addr':
                    address_register[register] = value[1]
                else:
                    address_register.pop(register, None)
                    (class_register if value[0] == 'class' else static_register)[register] = value[1]
            else:
                address_register.pop(register, None)
                _clear_typed_registers((class_register, static_register), register)
            continue
        if (word & 0xffe0ffe0) == 0xaa0003e0:
            destination, source = word & 31, (word >> 16) & 31
            address_register.pop(destination, None)
            _clear_typed_registers((class_register, static_register), destination)
            if source in address_register:
                address_register[destination] = address_register[source]
            elif source in class_register:
                class_register[destination] = class_register[source]
            elif source in static_register:
                static_register[destination] = static_register[source]
            continue
        if (word & 0xffc00000) == 0xf9400000:
            destination, base = word & 31, (word >> 5) & 31
            displacement = ((word >> 10) & 4095) * 8
            base_address = address_register.get(base)
            base_class = class_register.get(base)
            base_static = static_register.get(base)
            address_register.pop(destination, None)
            _clear_typed_registers((class_register, static_register), destination)
            slot = None if base_address is None else base_address + displacement
            if slot is not None and writable_slot(image, slot):
                class_register[destination] = slot
            elif base_class is not None:
                static_register[destination] = (base_class, displacement)
            elif base_static is not None:
                origin, static_offset = base_static
                chains.append((origin, static_offset, displacement, pc))
            continue
        if (word & 0xffc00000) == 0xb9400000:
            destination = word & 31
            address_register.pop(destination, None)
            _clear_typed_registers((class_register, static_register), destination)
            continue
        if (word & 0xffc00000) in (0x39400000, 0x79400000):
            destination = word & 31
            address_register.pop(destination, None)
            _clear_typed_registers((class_register, static_register), destination)
            continue
        if (word & 0xffc00000) in (0xb9000000, 0x39000000, 0x79000000):
            continue
        if word >> 30 == 2 and (word >> 27) & 7 == 5 and not (word >> 26) & 1:
            if (word >> 22) & 1:
                destination, destination2 = word & 31, (word >> 10) & 31
                address_register.pop(destination, None)
                address_register.pop(destination2, None)
                _clear_typed_registers((class_register, static_register), destination)
                _clear_typed_registers((class_register, static_register), destination2)
            continue
        if (word & 0xfc000000) == 0x94000000:
            for register in range(19):
                address_register.pop(register, None)
                _clear_typed_registers((class_register, static_register), register)
            address_register.pop(30, None)
            _clear_typed_registers((class_register, static_register), 30)
            continue
        if (word & 0xffe00000) == 0x52800000 or (word & 0xffe00000) == 0x72800000:
            destination = word & 31
            address_register.pop(destination, None)
            _clear_typed_registers((class_register, static_register), destination)
            continue
        if (word & 0xff000000) in (0xb4000000, 0xb5000000, 0x34000000, 0x35000000):
            continue
        if (word & 0x7f000000) in (0x36000000, 0x37000000):
            continue
        # Any unrecognized instruction could rebind registers; stop trusting provenance.
        address_register.clear()
        class_register.clear()
        static_register.clear()
    return chains


def typed_static_value(image, address, selector):
    chains = typed_static_chains(image, address)
    index = {'slot': 0, 'static': 1, 'member': 2}[selector]
    require(chains, 'Typed static access chain was not found')
    values = [chain[index] for chain in chains]
    return unique(values, 'Typed static ' + selector)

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
        if (not is_adrp(page) or add & 0xffc00000 != 0x91000000 or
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
        require(is_adrp(a) and b & 0xffc00000 == 0x91000000 and
                31 not in (a & 31, b & 31) and (a & 31) == ((b >> 5) & 31), 'Invalid ADRP/ADD register chain')
        value = adrp_page(address, a) + ((b >> 10) & 4095)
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
