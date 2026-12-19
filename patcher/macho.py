"""Minimal arm64 Mach-O dylib load-command editing for the patch installers."""
import bisect
import struct
from uuid import UUID

from .profiles import require


def _commands(binary):
    if len(binary) < 32 or struct.unpack_from('<I', binary)[0] != 0xfeedfacf:
        raise RuntimeError('Expected a thin 64-bit Mach-O executable')
    if struct.unpack_from('<I', binary, 4)[0] != 0x100000c:
        raise RuntimeError('Expected an arm64 executable')
    count, size = struct.unpack_from('<II', binary, 16)
    end = 32 + size
    if end > len(binary):
        raise RuntimeError('Invalid Mach-O header size')
    commands = []
    first_section = len(binary)
    pos = 32
    for _ in range(count):
        if pos + 8 > end:
            raise RuntimeError('Truncated load command')
        cmd, length = struct.unpack_from('<II', binary, pos)
        if length < 8 or length % 8 or pos + length > end:
            raise RuntimeError('Invalid load command size')
        if cmd == 0x19:
            if length < 72:
                raise RuntimeError('Truncated segment')
            sections = struct.unpack_from('<I', binary, pos + 64)[0]
            if 72 + sections * 80 > length:
                raise RuntimeError('Truncated section table')
            for index in range(sections):
                offset = struct.unpack_from('<I', binary, pos + 72 + index * 80 + 48)[0]
                if offset:
                    first_section = min(first_section, offset)
        commands.append((pos, cmd, length))
        pos += length
    if pos != end:
        raise RuntimeError('Load command count mismatch')
    return commands, end, first_section


class Image:
    def __init__(self, data):
        self.data = data
        self.uuid = None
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
            elif cmd == 0x1b:
                require(size == 24 and self.uuid is None, 'Invalid Mach-O UUID')
                self.uuid = str(UUID(bytes=bytes(data[pos + 8:pos + 24]))).upper()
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


def has_dylib(binary, path):
    found = False
    for pos, cmd, length in _commands(binary)[0]:
        if cmd not in (0xc, 0x80000018, 0x8000001f, 0x20, 0x80000023):
            continue
        if _dylib_name(binary, pos, length) == path:
            found = True
    return found


def _dylib_name(binary, pos, length):
    name_offset = struct.unpack_from('<I', binary, pos + 8)[0]
    if name_offset < 24 or name_offset >= length:
        raise RuntimeError('Invalid dylib load-command name offset')
    end = binary.find(b'\0', pos + name_offset, pos + length)
    if end < 0:
        raise RuntimeError('Unterminated dylib load-command name')
    try:
        return bytes(binary[pos + name_offset:end]).decode('utf-8')
    except UnicodeDecodeError as error:
        raise RuntimeError('Invalid dylib load-command name') from error


def executable_content(binary):
    """Compare code/load commands across registered ad-hoc re-signing operations."""
    commands = _commands(binary)[0]
    signatures = [(pos, size) for pos, cmd, size in commands if cmd == 0x1d]
    if not signatures:
        return bytes(binary)
    if len(signatures) != 1 or signatures[0][1] != 16:
        raise RuntimeError('Invalid executable code-signature command')
    pos = signatures[0][0]
    start, size = struct.unpack_from('<II', binary, pos + 8)
    if start < 32 + struct.unpack_from('<I', binary, 20)[0] or start + size != len(binary):
        raise RuntimeError('Executable signature must occupy the end of the file')
    result = bytearray(binary[:start])
    struct.pack_into('<I', result, pos + 12, 0)
    for offset, cmd, _ in commands:
        if cmd == 0x19 and binary[offset + 8:offset + 24].rstrip(b'\0') == b'__LINKEDIT':
            file_offset, file_size = struct.unpack_from('<QQ', binary, offset + 40)
            if file_offset > start or file_offset + file_size != len(binary):
                raise RuntimeError('Unexpected executable link-edit range')
            struct.pack_into('<Q', result, offset + 32, 0)
            struct.pack_into('<Q', result, offset + 48, start - file_offset)
    return bytes(result)


def add_dylib(binary, path):
    if has_dylib(binary, path):
        raise RuntimeError(f'Dylib load command already exists: {path}')
    commands, end, first_section = _commands(binary)
    encoded = path.encode('utf-8') + b'\0'
    cmdsize = (24 + len(encoded) + 7) & ~7
    if end + cmdsize > first_section or any(binary[end:end + cmdsize]):
        raise RuntimeError('Not enough unused header padding for the dylib load command')
    command = struct.pack('<6I', 0xc, cmdsize, 24, 0, 0, 0) + encoded
    binary[end:end + cmdsize] = command + bytes(cmdsize - len(command))
    struct.pack_into('<II', binary, 16, len(commands) + 1, end - 32 + cmdsize)
    return binary


def remove_dylib(binary, path):
    commands, end, _ = _commands(binary)
    matches = [(pos, length) for pos, cmd, length in commands
               if cmd == 0xc and _dylib_name(binary, pos, length) == path]
    if len(matches) != 1:
        raise RuntimeError(f'Expected one dylib load command for {path}, found {len(matches)}')
    pos, length = matches[0]
    remaining = end - (pos + length)
    binary[pos:pos + remaining] = binary[pos + length:end]
    binary[end - length:end] = bytes(length)
    struct.pack_into('<II', binary, 16, len(commands) - 1, end - 32 - length)
    return binary
