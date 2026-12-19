"""Byte-pattern scanning and ARM64 instruction decoding helpers."""
import struct

from ..profiles import require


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


def is_adrp(word):
    return word & 0x9f000000 == 0x90000000


def adrp_page(pc, word):
    return (pc & ~4095) + signed((((word >> 5) & 0x7ffff) << 2) | ((word >> 29) & 3), 21) * 4096


def writable_slot(image, address, size=8):
    return (address % 8 == 0 and
            any(segment == '__DATA' and vm <= address and address + size <= vm + length
                for segment, vm, length, _, _ in image.segments))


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


