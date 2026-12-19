"""Shared synthetic app bundle and Mach-O fixtures for Python unit tests."""
import plistlib
import struct

from patcher import backups, recovery


def uleb(value):
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return result


def executable():
    binary = bytearray(1024)
    struct.pack_into('<II', binary, 0, 0xfeedfacf, 0x100000c)
    struct.pack_into('<II', binary, 16, 1, 152)
    struct.pack_into('<II', binary, 32, 0x19, 152)
    struct.pack_into('<I', binary, 32 + 64, 1)
    struct.pack_into('<I', binary, 32 + 72 + 48, 512)
    binary[512:] = b'x' * 512
    return binary


def signed_executable(signature):
    binary = executable()
    struct.pack_into('<II', binary, 16, 3, 240)
    struct.pack_into('<II16s4Q4I', binary, 184, 0x19, 72, b'__LINKEDIT',
                     4096, 4096, 1024, len(signature), 1, 1, 0, 0)
    struct.pack_into('<4I', binary, 256, 0x1d, 16, 1024, len(signature))
    return binary + signature


def fake_app(root, profile):
    app = root / 'game.app'
    binary, framework, main = recovery.app_paths(profile)
    (app / framework / '_CodeSignature').mkdir(parents=True)
    (app / '_CodeSignature').mkdir()
    (app / binary).write_bytes(b'----abcd----')
    (app / main).write_bytes(executable())
    (app / main).chmod(0o755)
    for relative in (framework + '/_CodeSignature/CodeResources', '_CodeSignature/CodeResources'):
        (app / relative).write_bytes(b'original signature')
    (app / 'Info.plist').write_bytes(plistlib.dumps({
        'CFBundleIdentifier': profile['bundle_id'],
        'CFBundleShortVersionString': profile['version'], 'CFBundleExecutable': main,
    }))
    profile['original_sha256'] = backups.digest(app / binary)
    profile['patches'] = [{'file_offset': '0x4', 'expected': '61626364', 'replacement': '5758595a'}]
    bridge = root / 'build' / profile['id'] / 'NativeInputBridge.dylib'
    bridge.parent.mkdir(parents=True)
    bridge.write_bytes(b'bridge-v1')
    return app, bridge


def fixture_image(field=0x154):
    data = bytearray(8192)
    struct.pack_into('<6I', data, 0, 0xfeedfacf, 0x100000c, 0, 6, 3, 240)
    struct.pack_into('<II16s4Q4I', data, 32, 0x19, 152, b'__TEXT',
                     0x10000000, 4096, 0, 4096, 7, 5, 1, 0)
    struct.pack_into('<16s16sQQI', data, 104, b'__text', b'__TEXT', 0x10000200, 256, 512)
    struct.pack_into('<II16s4Q4I', data, 184, 0x19, 72, b'__DATA',
                     0x20000000, 8192, 4096, 4096, 3, 3, 0, 0)
    deltas = uleb(512) + uleb(32) + uleb(32) + uleb(64) + b'\0'
    struct.pack_into('<4I', data, 256, 0x26, 16, 0x1800, len(deltas))
    data[0x1800:0x1800 + len(deltas)] = deltas
    struct.pack_into('<II', data, 0x220, 0xb9400000 | (field // 4) << 10, 0xd65f03c0)
    struct.pack_into('<II', data, 0x240, 0x52800020, 0xd65f03c0)
    data[0x800:0x80a] = b'\0Test.dll\0'
    struct.pack_into('<Q', data, 0x1100, 0x10000801)
    struct.pack_into('<Q', data, 0x1100 - 24, 0x20000200)
    struct.pack_into('<QQ', data, 0x1200 + 16, 0x10000220, 0x10000240)
    return data
