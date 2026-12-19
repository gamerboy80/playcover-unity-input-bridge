"""Build the native iOS path-prefix edit for reviewed arm64 Unreal builds."""
import struct


def prefix_code(pc, literal, length, string_arg):
    # ADRP/ADD x1, keep the original FString argument in x0, MOV w2, length.
    pages = (literal >> 12) - (pc >> 12)
    if not -(1 << 20) <= pages < (1 << 20):
        raise RuntimeError('Unreal path prefix outside ADRP range')
    return struct.pack('<4I', 0x90000001 | ((pages & 3) << 29) | (((pages >> 2) & 0x7ffff) << 5),
                       0x91000021 | ((literal & 4095) << 10), string_arg, 0x52800002 | (length << 5))


def path_edit(image, offset, ios_prefix, mac_prefix, copy_string, starts_with):
    """Reuse the native FString copy helper to fit another test before the iOS checks."""
    pc = image.vm(offset)
    for address, prefix in ((ios_prefix, '/var/'), (mac_prefix, '/Users/')):
        data = prefix.encode('utf-16le')
        start = image.file(address, len(data), '__TEXT')
        if image.data[start:start + len(data)] != data:
            raise RuntimeError('Unexpected Unreal path prefix')

    def call(site, target):
        delta = target - site
        if target not in image.function_set or delta % 4 or not -(1 << 27) <= delta < (1 << 27):
            raise RuntimeError('Invalid Unreal path helper')
        return 0x94000000 | ((delta >> 2) & 0x3ffffff)

    # This layout keeps the local FString at sp+0x60. Verify the original
    # /var/ test, its comparison helper and the adjacent success block.
    arg = 0x910183e0  # add x0, sp, #0x60
    ios = prefix_code(pc + 0x64, ios_prefix, 5, arg)
    ios += struct.pack('<4I', 0x52800023, call(pc + 0x78, starts_with), 0x340002e0, 0xf94033e8)
    if image.data[offset + 0x64:offset + 0x84] != ios:
        raise RuntimeError('Unexpected Unreal iOS prefix check')

    # On a match, transfer the copy to the result (+0x80). Otherwise
    # resume the original on-demand and /var/ checks (+0x3c).
    code = struct.pack('<II', arg, call(pc + 4, copy_string))
    code += prefix_code(pc + 8, mac_prefix, 7, arg)
    code += struct.pack('<4I', 0x52800023, call(pc + 0x1c, starts_with), 0x35000300, 0x14000006)
    return image.data[offset:offset + len(code)], code
