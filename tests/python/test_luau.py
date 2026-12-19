import hashlib
import os
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch

from patcher import luau
from patcher.luau_resolver import PANEL_ID, branch_edits, menu_edits, panel_entry, panel_function
from patcher.profiles import load_profile


def publish(folder, pack, start, length, copies=1):
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.md5(pack).digest()
    path = folder / (name.hex() + '.bytes')
    path.write_bytes(pack)
    table = (struct.pack('>4I', 255, 4, 1, copies) + struct.pack('>Q16sQI', PANEL_ID, name, len(pack), copies)
             + struct.pack('>QII', PANEL_ID, length, start) * copies + bytes(3))
    digest = hashlib.md5(table).digest()
    (folder / ('LuaV_' + digest.hex() + '.bytes')).write_bytes(table)
    index = bytearray(66)
    index[:12] = b'SRMI\x00\x03\x00\x01' + struct.pack('<I', 66)
    struct.pack_into('<4I', index, 28, *struct.unpack('>4I', digest))
    (folder / 'M_LuaV.bytes').write_bytes(index)
    return path


class LuauTests(unittest.TestCase):
    def test_active_manifest_and_duplicate_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            publish(folder, b'first', 0, 5)
            second = publish(folder, b'second', 2, 4)
            self.assertEqual(panel_entry(folder), (second.name, 6, 2, 4))
            publish(folder, b'second', 2, 4, copies=2)
            with self.assertRaisesRegex(RuntimeError, 'ambiguous'):
                panel_entry(folder)

    def test_truncated_or_unsupported_module_is_rejected(self):
        for module in (b'\x04\x01\xff', b'\x05\x01', b'\x04\x01\x01\x20short'):
            with self.subTest(module=module), self.assertRaises(RuntimeError):
                menu_edits(module, 0, False)

    @unittest.skipUnless(os.environ.get('HSR_47_APP'), 'Optional local Luau packs')
    def test_relocated_graphics_module_and_cache_rotation(self):
        original = load_profile('hsr')
        live = Path(os.environ['HSR_47_APP'])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            app, staged = root / 'game.app', root / 'staged.app'
            profile = dict(original, luau={})  # New native build without reviewed pack offsets.
            bundle = luau.directory(app, profile, 'bundle')
            source = luau.directory(live, profile, 'bundle')
            name, _, start, length = panel_entry(source)
            data = bytearray((source / name).read_bytes())
            for e in original['luau']['bundle']['edits']:
                pos = int(e['offset'], 16)
                data[pos:pos+4] = bytes.fromhex(e['expected'])
            self.assertEqual(hashlib.sha256(data).hexdigest(), original['luau']['bundle']['sha256'])
            module = data[start:start+length]
            del data
            with patch.object(Path, 'home', return_value=root):
                download = luau.directory(app, profile, 'download')
                bundled = publish(bundle, b'pad' + module, 3, length)
                first = publish(download, module, 0, length)
                (staged / bundled.relative_to(app).parent).mkdir(parents=True)
                state = {}
                for variant in ('hsr', 'hsr-test'):
                    profile['test_only'] = variant.endswith('test')
                    plans = list(luau.plans(app, profile, {}))
                    reviewed = load_profile(variant)['luau']['bundle']['edits']
                    for scope, _, rule, _ in plans:
                        offset = 3 if scope == 'bundle' else 0
                        self.assertEqual(rule['edits'], [dict(e, offset=hex(int(e['offset'], 16)-start+offset))
                                                         for e in reviewed])
                def apply():
                    files, state['luau'] = luau.stage(app, staged, root, profile, state)
                    for src, dest in files:
                        shutil.copy2(src, dest)
                apply()
                second = publish(download, b'moved' + module, 5, length)
                apply()
                self.assertIn('download:' + first.name, state['luau'])
                files, _ = luau.stage(app, staged, root, profile, state, restoring=True)
                for src, dest in files:
                    self.assertEqual(hashlib.md5(src.read_bytes()).hexdigest(), dest.stem)
                self.assertEqual({dest for _, dest in files}, {bundled, first, second})

                code_start, code, constants = panel_function(module)
                with self.assertRaisesRegex(RuntimeError, 'ambiguous'):
                    branch_edits(code * 2, constants, 0, True)
                pc = (int(reviewed[-1]['offset'], 16) - start - code_start) // 4
                code[pc] += 1 << 16  # Same predicate, different skip destination.
                with self.assertRaisesRegex(RuntimeError, 'Missing'):
                    branch_edits(code, constants, 0, False)
