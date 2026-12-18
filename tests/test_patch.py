import contextlib
import io
from pathlib import Path
import struct
import unittest
import copy
import json
import plistlib
import shutil
import tempfile
from unittest.mock import patch

import patch as module
from macho import add_dylib
from profiles import ROOT, load_profile


class PatchTests(unittest.TestCase):
    def test_profiles_list_copyable_commands_regular_before_test(self):
        with patch('sys.argv', ['patch.py', 'profiles']), contextlib.redirect_stdout(io.StringIO()) as out:
            module.main()
        output = out.getvalue()
        self.assertIn('python3 patch.py apply --profile hsr\n', output)
        self.assertIn('python3 patch.py apply --profile hsr-test\n', output)
        self.assertLess(output.index('--profile hsr\n'), output.index('--profile hsr-test\n'))

    def test_apply_alias_invokes_install(self):
        profile = load_profile('hsr')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app, _ = self.fake_app(root, profile)
            local = root / '.local' / profile['id']
            with patch.object(module, 'select_profile', return_value=profile), \
                    patch.object(module, 'local_directory', return_value=local), \
                    patch.object(module, 'install') as install, \
                    patch('sys.argv', ['patch.py', 'apply', '--profile', 'hsr', '--app', str(app)]):
                module.main()
            install.assert_called_once_with(app.resolve(), profile, local)

    def test_unknown_version_resolution_keeps_explicit_version_selection_strict(self):
        for game in ('zzz', 'hsr', 'hsr-test', 'endfield'):
            source = load_profile(game)
            detected = copy.deepcopy(source)
            detected.update(id=source['bundle_id'] + '-9.9.9-auto', version='9.9.9')
            with tempfile.TemporaryDirectory() as tmp:
                app, _ = self.fake_app(Path(tmp), copy.deepcopy(detected))
                for alias, automatic in [(game, True), (source['id'], False)]:
                    with self.subTest(alias=alias), \
                            patch.object(module, 'resolve_app_profile', return_value=detected) as resolve, \
                            patch.object(module, 'install') as install, \
                            patch('sys.argv', ['patch.py', 'apply', '--profile', alias, '--app', str(app)]):
                        if automatic:
                            module.main()
                            resolve.assert_called_once_with(app.resolve(), module.read_app_info(app), source)
                            self.assertEqual(install.call_args.args[1], detected)
                        else:
                            with self.assertRaisesRegex(RuntimeError, 'does not match'):
                                module.main()
                            resolve.assert_not_called()
                            install.assert_not_called()

    def test_auto_profile_naming_for_test_only_signature_template(self):
        source = load_profile('endfield')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app, _ = self.fake_app(root, copy.deepcopy(source))
            metadata = app / 'Data/Managed/Metadata/global-metadata.dat'
            metadata.parent.mkdir(parents=True)
            metadata.write_bytes(b'metadata')
            contracts = root / 'signatures'
            contracts.mkdir()
            (contracts / (source['bundle_id'] + '.json')).write_text('{}')
            resolved = copy.deepcopy(source)
            resolved['resolution'] = {'contract_sha256': 'b' * 64}
            with patch.object(module, 'ROOT', root), \
                    patch.object(module, 'applied_profile', return_value=None), \
                    patch('signatures.resolve_profile', return_value=resolved) as resolve:
                profile = module.resolve_app_profile(app, module.read_app_info(app), source)
            revision = 'b' * 12
            expected_id = f'{source["bundle_id"]}-{source["version"]}-platform-pc-settings-auto-{revision}-test'
            self.assertEqual(profile['id'], expected_id)
            saved = root / '.local/profiles' / (expected_id + '.json')
            self.assertTrue(saved.is_file())
            self.assertEqual(json.loads(saved.read_text())['id'], expected_id)
            resolve.assert_called_once()

    def test_apply_alias_uses_the_reviewed_variant_for_an_older_version(self):
        for alias in ('zzz', 'zzz-test', 'hsr', 'hsr-test'):
            template = load_profile(alias)
            version = '3.3.0' if alias.startswith('zzz') else '4.6.0'
            suffix = '-platform-pc-settings-test' if template.get('test_only') else ''
            expected = load_profile(f'{template["bundle_id"]}-{version}{suffix}')
            with self.subTest(alias=alias), tempfile.TemporaryDirectory() as tmp:
                app, _ = self.fake_app(Path(tmp), copy.deepcopy(expected))
                with patch.object(module, 'resolve_app_profile') as resolve, patch.object(module, 'install') as install, \
                        patch('sys.argv', ['patch.py', 'apply', '--profile', alias, '--app', str(app)]):
                    module.main()
                resolve.assert_not_called()
                self.assertEqual(install.call_args.args[1], expected)

    def test_restore_with_app_uses_detected_active_profile(self):
        profile = load_profile('hsr')
        test_profile = load_profile('hsr-test')
        with tempfile.TemporaryDirectory() as tmp:
            app, _ = self.fake_app(Path(tmp), profile)
            local = Path(tmp) / '.local' / test_profile['id']
            state = {'profile': test_profile['id'], 'app': str(app), 'status': 'installed'}
            with patch.object(module, 'select_profile', side_effect=AssertionError('active profile already known')), \
                    patch.object(module, 'applied_profile', return_value=(test_profile, state, local, 'installed')), \
                    patch.object(module, 'restore') as restore, \
                    patch('sys.argv', ['patch.py', 'restore', '--app', str(app)]):
                module.main()
            restore.assert_called_once_with(app.resolve(), state, test_profile, local)

    def test_apply_reuses_verified_backup_after_restore(self):
        profile = load_profile()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app, _ = self.fake_app(root, profile)
            local = root / '.local' / profile['id']
            backup = local / 'original'
            binary, framework, main = module.app_paths(profile)
            backup.mkdir(parents=True)
            shutil.copytree(app / framework, backup / framework, symlinks=True)
            shutil.copy2(app / main, backup / main)
            shutil.copytree(app / '_CodeSignature', backup / '_CodeSignature')
            original = {path: module.digest(backup / path) for path in (binary, main)}
            original.update(module.signature_hashes(backup))
            (local / 'state.json').write_text(json.dumps({
                'profile': profile['id'], 'app': str(app), 'original': original,
                'installed': {}, 'status': 'restored',
            }))
            backup_hash = module.digest(backup / binary)
            with patch.object(module, 'ROOT', root), patch.object(module, 'closed'), \
                    patch.object(module, 'build'), patch.object(module, 'run'), \
                    patch.object(module, 'clone_app', side_effect=lambda source, target: shutil.copytree(source, target, symlinks=True)):
                module.install(app, profile, local)
            state = json.loads((local / 'state.json').read_text())
            self.assertEqual(state['status'], 'installed')
            self.assertEqual({p: state['original'][p] for p in original}, original)
            self.assertEqual({p: state['original'][p] for p in module.signature_hashes(backup)},
                             module.signature_hashes(backup))
            self.assertFalse((backup / binary).exists())
            self.assertEqual(module.hashlib.sha256(module.original_framework(app, profile, local)).hexdigest(), backup_hash)

    def test_status_labels(self):
        for name in ('zzz', 'hsr', 'zzz-test', 'hsr-test'):
            profile = load_profile(name)
            for status, expected in [('installed', f'Patched ({name})'),
                                     ('restored', 'Unpatched'), ('unpatched', 'Unpatched')]:
                with self.subTest(profile=name, status=status), contextlib.redirect_stdout(io.StringIO()) as out:
                    module.print_status({'status': status}, profile, Path('/unused'))
                    self.assertIn(f'Status: {expected}\n', out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            module.print_status({'status': 'prepared'}, load_profile(), Path('/unused'))
            self.assertNotIn('Status: Unpatched', out.getvalue())

    def test_status_without_saved_installation(self):
        profile = load_profile()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app, _ = self.fake_app(root, profile)
            with patch.object(module, 'select_profile', return_value=profile), \
                    patch.object(module, 'local_directory', return_value=root / '.local'), \
                    patch('sys.argv', ['patch.py', 'status', '--app', str(app)]):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    module.main()
                self.assertIn('Status: Unpatched\n', out.getvalue())
                (app / profile['framework_binary']).write_bytes(b'changed')
                with self.assertRaisesRegex(RuntimeError, 'Cannot determine patch status safely'):
                    module.main()

    def test_instruction_changes_are_exact_and_reject_wrong_bytes(self):
        profile = {'patches': [
            {'file_offset': '0x4', 'expected': '61626364', 'replacement': '5758595a'},
            {'file_offset': '0x14', 'expected': '65666768', 'replacement': '31323334'},
        ]}
        source = bytearray(b'----abcd------------efgh----')
        result = module.patch_instructions(source, profile)
        self.assertEqual(source, b'----abcd------------efgh----')
        self.assertEqual(result, b'----WXYZ------------1234----')
        source[20] = 0
        with self.assertRaisesRegex(RuntimeError, 'Unexpected instructions'):
            module.patch_instructions(source, profile)
        self.assertEqual(source[4:8], b'abcd')

    def executable(self):
        binary = bytearray(1024)
        struct.pack_into('<II', binary, 0, 0xfeedfacf, 0x100000c)
        struct.pack_into('<II', binary, 16, 1, 152)
        struct.pack_into('<II', binary, 32, 0x19, 152)
        struct.pack_into('<I', binary, 32 + 64, 1)
        struct.pack_into('<I', binary, 32 + 72 + 48, 512)
        binary[512:] = b'x' * 512
        return binary

    def test_load_command_uses_only_unused_header(self):
        source = self.executable()
        result = add_dylib(source.copy(), module.LOAD_PATH)
        self.assertEqual(result[512:], source[512:])
        count, size = struct.unpack_from('<II', result, 16)
        self.assertEqual(count, 2)
        cmd, length, name_offset = struct.unpack_from('<III', result, 184)
        self.assertEqual((cmd, name_offset), (0xc, 24))
        self.assertEqual(size, 152 + length)
        self.assertEqual(length % 8, 0)
        self.assertIn(b'@executable_path/Frameworks/NativeInputBridge.dylib\0', result[184:512])
        add_dylib(result, 'other.dylib')
        struct.pack_into('<I', result, 184 + length + 8, 0)
        with self.assertRaisesRegex(RuntimeError, 'name offset'):
            module.has_dylib(result, module.LOAD_PATH)

    def signed_executable(self, signature):
        binary = self.executable()
        struct.pack_into('<II', binary, 16, 3, 240)
        struct.pack_into('<II16s4Q4I', binary, 184, 0x19, 72, b'__LINKEDIT',
                         4096, 4096, 1024, len(signature), 1, 1, 0, 0)
        struct.pack_into('<4I', binary, 256, 0x1d, 16, 1024, len(signature))
        return binary + signature

    def test_registered_resigning_comparison_preserves_code_checks(self):
        a = self.signed_executable(b'a' * 32)
        b = self.signed_executable(b'b' * 64)
        self.assertEqual(module.executable_content(a), module.executable_content(b))
        b[600] ^= 1
        self.assertNotEqual(module.executable_content(a), module.executable_content(b))
        with self.assertRaisesRegex(RuntimeError, 'end of the file'):
            module.executable_content(a + b'unsigned appended data')

    def test_rejects_nonzero_padding_truncated_commands_and_no_space(self):
        source = self.executable()
        source[190] = 1
        with self.assertRaisesRegex(RuntimeError, 'padding'):
            add_dylib(source, module.LOAD_PATH)
        source = self.executable()
        struct.pack_into('<I', source, 36, 8)
        with self.assertRaisesRegex(RuntimeError, 'Truncated segment'):
            add_dylib(source, module.LOAD_PATH)
        source = self.executable()
        struct.pack_into('<I', source, 32 + 72 + 48, 192)
        with self.assertRaisesRegex(RuntimeError, 'padding'):
            add_dylib(source, module.LOAD_PATH)

    def fake_app(self, root, profile):
        app = root / 'game.app'
        binary, framework, main = module.app_paths(profile)
        (app / framework / '_CodeSignature').mkdir(parents=True)
        (app / '_CodeSignature').mkdir()
        (app / binary).write_bytes(b'----abcd----')
        (app / main).write_bytes(self.executable())
        (app / main).chmod(0o755)
        for relative in (framework + '/_CodeSignature/CodeResources', '_CodeSignature/CodeResources'):
            (app / relative).write_bytes(b'original signature')
        (app / 'Info.plist').write_bytes(plistlib.dumps({
            'CFBundleIdentifier': profile['bundle_id'],
            'CFBundleShortVersionString': profile['version'], 'CFBundleExecutable': main,
        }))
        profile['original_sha256'] = module.digest(app / binary)
        profile['patches'] = [{'file_offset': '0x4', 'expected': '61626364', 'replacement': '5758595a'}]
        bridge = root / 'build' / profile['id'] / 'NativeInputBridge.dylib'
        bridge.parent.mkdir(parents=True)
        bridge.write_bytes(b'bridge-v1')
        return app, bridge

    def test_profile_install_update_rollback_and_restore(self):
        profile = load_profile()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app, bridge = self.fake_app(root, profile)
            local = root / '.local' / profile['id']
            binary, framework, main = module.app_paths(profile)
            original_main = (app / main).read_bytes()
            with patch.object(module, 'ROOT', root), patch.object(module, 'closed'), \
                    patch.object(module, 'build'), patch.object(module, 'run'), \
                    patch.object(module, 'clone_app', side_effect=lambda source, target: shutil.copytree(source, target, symlinks=True)):
                module.install(app, profile, local)
                state = json.loads((local / 'state.json').read_text())
                self.assertEqual(state['profile'], profile['id'])
                self.assertEqual((app / binary).read_bytes(), b'----WXYZ----')
                self.assertTrue((app / main).stat().st_mode & 0o111)
                self.assertEqual((app / module.LIBRARY).read_bytes(), b'bridge-v1')
                bridge.write_bytes(b'bridge-v2')
                module.update(app, state, profile, local)
                self.assertEqual((app / module.LIBRARY).read_bytes(), b'bridge-v2')
                state = json.loads((local / 'state.json').read_text())
                bridge.write_bytes(b'bad-build')

                def fail_app_sign(*args):
                    if '--force' in args and args[-1].endswith(app.name):
                        (Path(args[-1]) / '_CodeSignature/CodeResources').write_bytes(b'failed signature')
                        raise RuntimeError('signing failed')

                with patch.object(module, 'run', side_effect=fail_app_sign):
                    with self.assertRaisesRegex(RuntimeError, 'signing failed'):
                        module.update(app, state, profile, local)
                self.assertEqual((app / module.LIBRARY).read_bytes(), b'bridge-v2')
                self.assertEqual((app / '_CodeSignature/CodeResources').read_bytes(), b'original signature')
                self.assertEqual(json.loads((local / 'state.json').read_text()), state)
                module.restore(app, state, profile, local)
                self.assertEqual((app / binary).read_bytes(), b'----abcd----')
                self.assertEqual((app / main).read_bytes(), original_main)
                self.assertFalse((app / module.LIBRARY).exists())

    def test_rejects_wrong_architecture(self):
        source = self.executable()
        struct.pack_into('<I', source, 4, 0x1000007)
        with self.assertRaisesRegex(RuntimeError, 'arm64'):
            add_dylib(source, module.LOAD_PATH)

    def test_corrupt_state_raises_readable_error(self):
        profile = load_profile()
        with tempfile.TemporaryDirectory() as tmp, patch.object(module, 'ROOT', Path(tmp)):
            state_dir = Path(tmp) / '.local' / profile['id']
            state_dir.mkdir(parents=True)
            state_path = state_dir / 'state.json'
            state_path.write_text('{not valid json')
            with self.assertRaisesRegex(RuntimeError, "Couldn't read saved patch information"):
                module.read_state(state_path)
            state_path.write_text('[]')
            with self.assertRaisesRegex(RuntimeError, 'unexpected format'):
                module.read_state(state_path)
            with self.assertRaisesRegex(RuntimeError, 'Profile does not match'):
                module.check_installed(Path('/unused'), {'original': {}}, profile)

    def test_applied_profile_rejects_installed_plus_changed_conflict(self):
        primary = load_profile('zzz')
        secondary = load_profile('zzz-test')
        with tempfile.TemporaryDirectory() as tmp, patch.object(module, 'ROOT', Path(tmp)), \
                patch.object(module, 'profile_paths', return_value=[
                    ROOT / 'profiles' / f"{primary['id']}.json",
                    ROOT / 'profiles' / f"{secondary['id']}.json",
                ]):
            app, _ = self.fake_app(Path(tmp), primary)
            _, _, main = module.app_paths(primary)
            (app / main).write_bytes(add_dylib(bytearray((app / main).read_bytes()), module.LOAD_PATH))
            (app / module.LIBRARY).write_bytes(b'input bridge')
            module.bridge_registry.load(app, primary['bundle_id'], primary['version'], main)
            primary_dir = Path(tmp) / '.local' / primary['id']
            primary_dir.mkdir(parents=True)
            primary_state = {
                'profile': primary['id'],
                'app': str(app),
                'status': 'installed',
                'installed': {**module.signature_hashes(app),
                              main: module.digest(app / main),
                              module.LIBRARY: module.digest(app / module.LIBRARY)},
                'original': {primary['framework_binary']: primary['original_sha256']},
            }
            (primary_dir / 'state.json').write_text(json.dumps(primary_state))
            secondary_dir = Path(tmp) / '.local' / secondary['id']
            secondary_dir.mkdir(parents=True)
            (secondary_dir / 'state.json').write_text(json.dumps({
                'profile': secondary['id'],
                'app': str(app),
                'status': 'prepared',
                'original': {secondary['framework_binary']: secondary['original_sha256']},
            }))
            info = plistlib.loads((app / 'Info.plist').read_bytes())
            with self.assertRaisesRegex(RuntimeError, 'More than one profile matches'):
                module.applied_profile(app, info)


if __name__ == '__main__':
    unittest.main()
