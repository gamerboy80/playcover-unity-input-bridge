"""Resolve HSR graphics menu edits from a LuaV manifest and Luau v4 bytecode."""
import hashlib
import struct

from .profiles import require

PANEL_ID = 0xfccc5f9b7b511fbe


class Reader:
    def __init__(self, data):
        self.data = memoryview(data)
        self.pos = 0

    def take(self, n):
        start = self.pos
        self.pos += n
        require(self.pos <= len(self.data), 'Truncated Luau data')
        return self.data[start:self.pos]

    def byte(self):
        return self.take(1)[0]

    def varint(self):
        value = 0
        for shift in range(0, 35, 7):
            octet = self.byte()
            value |= (octet & 127) << shift
            if octet < 128:
                return value
        raise RuntimeError('Invalid Luau varint')


def panel_entry(directory):
    index = directory / 'M_LuaV.bytes'
    require(index.is_file() and not index.is_symlink(), 'Missing or linked LuaV index')
    header = index.read_bytes()
    require(len(header) == 66 and header[:8] == b'SRMI\x00\x03\x00\x01'
            and int.from_bytes(header[8:12], 'little') == len(header), 'Unsupported LuaV index')
    # The index stores the content ID as four little-endian uint32 words.
    manifest_id = struct.pack('>4I', *struct.unpack_from('<4I', header, 28)).hex()
    manifest = directory / ('LuaV_' + manifest_id + '.bytes')
    require(manifest.is_file() and not manifest.is_symlink(), 'Missing or linked active LuaV manifest')
    data = manifest.read_bytes()
    require(manifest.stem == 'LuaV_' + hashlib.md5(data).hexdigest(), 'LuaV manifest hash mismatch')
    reader = Reader(data)
    magic, version, groups, total = struct.unpack('>4I', reader.take(16))
    require((magic, version) == (255, 4), 'Unsupported LuaV manifest')
    matches = []
    for _ in range(groups):
        _, name, size, count = struct.unpack('>Q16sQI', reader.take(36))
        total -= count
        for key, length, start in struct.iter_unpack('>QII', reader.take(16 * count)):
            if key == PANEL_ID:
                require(0 < length <= 2**20 and start + length <= size, 'Invalid graphics module extent')
                matches.append((name.hex() + '.bytes', size, start, length))
        reader.take(3)
    require(reader.pos == len(data) and total == 0 and len(matches) == 1,
            'Missing or ambiguous graphics module in LuaV manifest')
    return matches[0]


def panel_function(module):
    r = Reader(module)
    require(r.take(2) == b'\x04\x01', 'Unsupported graphics panel bytecode version')
    strings = [b''] + [bytes(r.take(r.varint())) for _ in range(r.varint())]
    require(b'Ui.Settings.Graphics.GraphicsPanelBinder' in strings, 'Unexpected graphics module imports')
    matches = []
    for _ in range(r.varint()):
        r.take(5)
        r.take(r.varint())
        count = r.varint()
        start = r.pos
        code = [w for w, in struct.iter_unpack('<I', r.take(4 * count))]
        constants = []
        for _ in range(r.varint()):
            tag = r.byte()
            value = None
            if tag == 3:
                value = strings[r.varint()]
            elif tag == 4:
                word, = struct.unpack('<I', r.take(4))
                parts = [constants[(word >> shift) & 1023] for shift in (20, 10, 0)[:word >> 30]]
                require(parts and all(isinstance(p, bytes) for p in parts), 'Invalid graphics panel import')
                value = (b'.'.join(parts), word)
            elif tag == 5:
                for _ in range(r.varint()):
                    r.varint()
            elif tag in (0, 1, 2):
                r.take((0, 1, 8)[tag])
            elif tag == 6:
                r.varint()
            else:
                raise RuntimeError('Unsupported graphics panel constant')
            constants.append(value)
        for _ in range(r.varint()):
            r.varint()
        r.varint()
        name = strings[r.varint()]
        if name in (b'', b'_init_data_list') and b'UIText_Setting_Rendering_Precision_Title' in constants:
            matches.append((start, code, constants))
        if r.byte():
            gap = r.byte()
            r.take(count + 4 * (((count - 1) >> gap) + 1))
        if r.byte():
            for _ in range(r.varint()):
                r.varint()
                r.varint()
                r.varint()
                r.byte()
            for _ in range(r.varint()):
                r.varint()
    r.varint()  # Main prototype index.
    require(r.pos == len(module) and len(matches) == 1, 'Missing or ambiguous graphics list function')
    return matches[0]


def menu_edits(module, base, test_only):
    try:
        start, code, constants = panel_function(module)
        return branch_edits(code, constants, base + start, test_only)
    except (IndexError, struct.error) as error:
        raise RuntimeError('Invalid graphics panel bytecode') from error


def branch_edits(code, constants, base, test_only):
    # Match complete straight-line blocks. GETIMPORT's AUX must agree with
    # its resolved import constant. Register allocation may move as a unit.
    def imported(pc, reg, name):
        w = code[pc]
        return (w & 65535 == 12 + (reg << 8) and
                constants[w >> 16] == (name.encode(), code[pc + 1]))

    def field(pc, op, value, table, name):
        return (code[pc] & 0xffffff == op + (value << 8) + (table << 16)
                and constants[code[pc+1]] == name.encode())

    def word(op, a, b=0, c=0):
        return op | a << 8 | b << 16 | c << 24

    def edit(pc, replacement):
        return dict(offset=hex(base + pc*4), expected=code[pc].to_bytes(4, 'little').hex(),
                    replacement=replacement.to_bytes(4, 'little').hex())

    mobile, precision = [], []
    for pc, w in enumerate(code):
        if w & 255 != 12 or pc + 14 >= len(code):
            continue
        reg = (w >> 8) & 255
        if code[pc+2] != word(21, reg, 1, 2):
            continue
        if imported(pc, reg, 'G.Utils.is_mobile_platform') and code[pc+3] == word(26, reg, 5):
            row = (code[pc+6] >> 16) & 255
            if (imported(pc+4, reg, 'GraphicsSettingType.ResolutionQuality')
                    and field(pc+6, 16, reg, row, 'setting_type') and code[pc+8] == word(23, 0, 4)
                    and imported(pc+9, reg, 'GraphicsSettingType.PCResolution')
                    and field(pc+11, 16, reg, row, 'setting_type') and code[pc+13] & 65535 == word(5, reg)
                    and constants[code[pc+13] >> 16] == b'UIText_Setting_Event_DisplayMode'):
                mobile.append(edit(pc+3, 0))
        if pc + 25 >= len(code) or not imported(pc, reg, 'G.Utils.is_pc_mode'):
            continue
        row = (code[pc+4] >> 8) & 255
        if (code[pc+3] == word(26, reg, 21) and code[pc+4] == word(57, row) and code[pc+5] == 0
                and imported(pc+6, reg, 'SettingItemType.Common') and field(pc+8, 16, reg, row, 'show_type')
                and imported(pc+10, reg, 'GraphicsSettingType.RenderingPrecision')
                and field(pc+12, 16, reg, row, 'setting_type') and code[pc+14] & 65535 == word(5, reg)
                and constants[code[pc+14] >> 16] == b'UIText_Setting_Rendering_Precision_Title'
                and field(pc+15, 16, reg, row, 'title_text_id') and field(pc+17, 15, reg+1, 0, 'data_list')
                and code[pc+19:pc+22] == [word(78, 52, reg+1, 4), row, word(6, reg+2, row)]
                and imported(pc+22, reg, 'table.insert') and code[pc+24] == word(21, reg, 3, 1)):
            precision.append(edit(pc+3, word(23, 0, 21)))
    require(len(mobile) == len(precision) == 1, 'Missing or ambiguous Luau menu branches')
    return sorted((mobile if test_only else []) + precision, key=lambda e: int(e['offset'], 16))
