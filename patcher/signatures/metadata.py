"""IL2CPP and MHY metadata parsers for ZZZ, Endfield, and HSR."""
import struct

from ..profiles import require
from .scan import decode, instruction_sites, rule_bytes, scan, signed, unique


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


class HsrMethods:
    """Resolve managed names through the verified MHY tables and native index."""

    def __init__(self, image, data, contract, wanted):
        require(data.startswith(b'MHY\0'), 'Unsupported HSR metadata header')
        from .functions import resolve_functions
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
            from .slots import callback_slot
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
                    from .slots import callback_slot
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


