import contextlib
import copy
import io
import json
import plistlib
import struct
import uuid
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import shutil

import fixtures
from fixtures import fixture_image
from patcher import backups, bridge_registry, cli, installer, recovery
from patcher.macho import Image, add_dylib, executable_content, has_dylib
from patcher.profiles import load_profile, validate, verify_unreal_image


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.profile = load_profile()
        self.app, self.bridge = fixtures.fake_app(self.root, self.profile)
        self.local = self.root / '.local' / self.profile['id']
        for target, name in ((recovery, 'ROOT'), (installer, 'closed'), (installer, 'build'), (installer, 'run')):
            mocked = patch.object(target, name, self.root) if name == 'ROOT' else patch.object(target, name)
            mocked.start()
            self.addCleanup(mocked.stop)
        clone = patch.object(installer, 'clone_app',
                             side_effect=lambda source, target: shutil.copytree(source, target, symlinks=True))
        clone.start()
        self.addCleanup(clone.stop)
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def state(self):
        return json.loads((self.local / 'state.json').read_text())

    def install(self):
        installer.install(self.app, self.profile, self.local)

    def test_executable_only_profile_update_and_restore(self):
        profile = load_profile('silver-palace')
        main = self.app / profile['executable']
        (self.app / self.profile['executable']).rename(main)
        original = fixture_image()
        struct.pack_into('<II', original, 16, 5, 336)
        struct.pack_into('<16s', original, 192, b'__DATA_CONST')
        struct.pack_into('<II16s', original, 272, 0x1b, 24, uuid.UUID(profile['bridge']['uuid']).bytes)
        struct.pack_into('<II16s4Q4I', original, 296, 0x19, 72, b'__DATA',
                         0x30000000, 4096, 0, 0, 3, 3, 0, 0)
        main.write_bytes(original)
        addresses = profile['bridge']['addresses']
        for key in addresses:
            addresses[key] = '0x20000100' if key in ('PollSlot', 'InputVTable') else '0x10000220'
        addresses['EngineSlot'] = '0x30000010'
        profile['original_sha256'] = backups.digest(main)
        profile['patches'] = [dict(file_offset='0x204', expected='00000000', replacement='01020304')]
        info = dict(CFBundleIdentifier=profile['bundle_id'], CFBundleShortVersionString=profile['version'],
                    CFBundleExecutable=main.name)
        (self.app / 'Info.plist').write_bytes(plistlib.dumps(info))
        bridge = self.bridge.parent.with_name(profile['id']) / self.bridge.name
        bridge.parent.mkdir()
        self.bridge.rename(bridge)
        self.profile = profile
        self.local = self.local.with_name(profile['id'])
        image = Image(original)
        for field, value in (('PollSlot', '0x10000220'), ('DispatchEvent', '0x10000224'),
                             ('EngineSlot', '0x20000100')):
            with patch.dict(addresses, {field: value}), self.assertRaises(RuntimeError):
                verify_unreal_image(image, profile)
        with patch.dict(profile['bridge'], uuid='incorrect'), self.assertRaisesRegex(RuntimeError, 'UUID'):
            verify_unreal_image(image, profile)
        with patch.dict(profile['patches'][0], file_offset='0x20'), self.assertRaisesRegex(RuntimeError, 'outside'):
            verify_unreal_image(image, profile)
        self.install()
        self.assertEqual((self.local / 'original' / main.name).read_bytes(), original)
        self.assertEqual(main.read_bytes()[516:520], bytes([1, 2, 3, 4]))
        self.assertTrue(has_dylib(main.read_bytes(), bridge_registry.LOAD_PATH))
        installer.update(self.app, self.state(), profile, self.local)
        installed = main.read_bytes()
        # A re-signed executable retaining just the load command has lost the input patch.
        main.write_bytes(add_dylib(original.copy(), bridge_registry.LOAD_PATH))
        with patch.object(recovery.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)), \
                self.assertRaises(RuntimeError):
            installer.restore(self.app, self.state(), profile, self.local)
        main.write_bytes(installed)
        installer.restore(self.app, self.state(), profile, self.local)
        self.assertEqual(main.read_bytes(), original)
        self.assertFalse((self.app / recovery.LIBRARY).exists())

    def test_luau_upgrade_and_restore(self):
        self.install()  # Upgrade an existing install without Luau state.
        pack = 'a' * 32 + '.bytes'
        bundled = self.app / 'Data/Raw/Lua/iOS' / pack
        downloaded = self.root / 'Library/Containers' / self.profile['bundle_id'] / 'Data/Documents/Lua/iOS' / pack
        for path in (bundled, downloaded):
            path.parent.mkdir(parents=True)
            path.write_bytes(b'!abcd')
        rule = dict(name=pack, sha256=backups.digest(bundled),
                    edits=[dict(offset='0x1', expected='61626364', replacement='31323334')])
        self.profile['luau'] = dict(bundle=rule, download=rule)
        with patch.object(Path, 'home', return_value=self.root):
            for _ in range(2):
                installer.update(self.app, self.state(), self.profile, self.local)
                self.assertEqual([p.read_bytes() for p in (bundled, downloaded)], [b'!1234'] * 2)
            with patch.object(installer, 'sign_app', side_effect=lambda _: downloaded.write_bytes(b'changed')):
                with self.assertRaisesRegex(RuntimeError, 'changed while'):
                    installer.update(self.app, self.state(), self.profile, self.local)
            self.assertEqual(downloaded.read_bytes(), b'changed')
            with self.assertRaisesRegex(RuntimeError, 'changed Luau'):
                installer.restore(self.app, self.state(), self.profile, self.local)
            self.assertEqual(bundled.read_bytes(), b'!1234')
            downloaded.write_bytes(b'!abcd')  # Interrupted restore of one pack.
            installer.restore(self.app, self.state(), self.profile, self.local)
            self.assertEqual([p.read_bytes() for p in (bundled, downloaded)], [b'!abcd'] * 2)

    def test_reinstall_detected_from_live_files_and_reapplied(self):
        main = self.app / self.profile['executable']
        main.write_bytes(fixtures.signed_executable(b'first signature'))
        clean = self.root / 'clean.app'
        shutil.copytree(self.app, clean)
        self.install()
        shutil.rmtree(self.app)
        clean.rename(self.app)
        main.write_bytes(fixtures.signed_executable(b'new PlayCover signature'))
        (self.app / '_CodeSignature/CodeResources').write_bytes(b'new seal')
        info = recovery.read_app_info(self.app)
        path = self.root / 'profiles' / (self.profile['id'] + '.json')
        with patch.object(recovery, 'profile_paths', return_value=[path]), \
                patch.object(recovery, 'load_profile', return_value=self.profile), \
                patch.object(cli, 'select_profile', return_value=self.profile), \
                patch.object(recovery.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as verify:
            clean_main = main.read_bytes()
            changed = bytearray(clean_main)
            changed[600] ^= 1
            main.write_bytes(changed)
            self.assertEqual(recovery.applied_profile(self.app, info)[3], 'changed')
            main.write_bytes(clean_main)
            verify.return_value.returncode = 1
            self.assertEqual(recovery.applied_profile(self.app, info)[3], 'changed')
            verify.return_value.returncode = 0
            with patch.object(bridge_registry, 'load', side_effect=AssertionError), \
                    patch('sys.argv', ['patch.py', 'status', '--app', str(self.app), '--json']), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                cli.main()
                self.assertEqual(json.loads(out.getvalue())['status'], 'unpatched')
            with patch('sys.argv', ['patch.py', 'restore', '--profile', self.profile['id'], '--app', str(self.app)]):
                with self.assertRaisesRegex(RuntimeError, 'No patched profile'):
                    cli.main()
            self.install()
            recovery.check_installed(self.app, self.state(), self.profile)
            installer.restore(self.app, self.state(), self.profile, self.local)
            self.assertEqual(executable_content(main.read_bytes()), executable_content(clean_main))
            self.assertFalse((self.app / recovery.LIBRARY).exists())

    def test_reinstall_then_apply_another_variant(self):
        other = dict(self.profile, id=self.profile['id'] + '-other', test_only=True)
        profiles = {p['id']: p for p in (self.profile, other)}
        paths = [self.root / (name + '.json') for name in profiles]
        other_bridge = self.root / 'build' / other['id'] / self.bridge.name
        other_bridge.parent.mkdir()
        other_bridge.write_bytes(b'other bridge')
        info = recovery.read_app_info(self.app)
        clean = self.root / 'original.app'
        shutil.copytree(self.app, clean)
        with patch.object(recovery, 'profile_paths', return_value=paths), \
                patch.object(recovery, 'load_profile', side_effect=profiles.__getitem__), \
                patch.object(recovery.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            self.install()
            (self.app / recovery.LIBRARY).unlink()
            self.assertEqual(recovery.applied_profile(self.app, info)[3], 'changed')
            shutil.copytree(clean, self.app, dirs_exist_ok=True)
            installer.install(self.app, other, self.local.parent / other['id'])
            active = recovery.applied_profile(self.app, info)
            self.assertEqual(active[0]['id'], other['id'])
            self.assertEqual(active[3], 'installed')

    def test_confirmed_profile_switch_restores_then_installs_and_can_switch_back(self):
        requested = copy.deepcopy(self.profile)
        requested['id'] += '-switch-test'
        requested['test_only'] = True
        requested['patches'][0]['replacement'] = '31323334'
        profiles = {p['id']: p for p in (self.profile, requested)}
        (self.root / 'profiles').mkdir()
        for name in profiles:
            (self.root / 'profiles' / (name + '.json')).write_text('{}')
        new_bridge = self.root / 'build' / requested['id'] / 'NativeInputBridge.dylib'
        new_bridge.parent.mkdir(parents=True)
        new_bridge.write_bytes(b'test profile bridge')
        new_local = self.root / '.local' / requested['id']
        binary = self.app / self.profile['framework_binary']
        original = binary.read_bytes()
        with patch.object(recovery, 'load_profile', side_effect=profiles.__getitem__), \
                patch('builtins.input', return_value=' YES ') as confirm:
            self.install()
            confirm.assert_not_called()
            installer.install(self.app, requested, new_local)
            self.assertEqual(self.state()['status'], 'restored')
            switched = json.loads((new_local / 'state.json').read_text())
            self.assertEqual(switched['status'], 'installed')
            self.assertEqual(switched['profile'], requested['id'])
            self.assertEqual(binary.read_bytes(), b'----1234----')
            self.assertEqual((self.app / recovery.LIBRARY).read_bytes(), b'test profile bridge')
            self.assertEqual(recovery.original_binary(self.app, requested, new_local), original)
            prompt = confirm.call_args.args[0]
            self.assertIn(recovery.profile_name(self.profile), prompt)
            self.assertIn(requested['id'], prompt)
            self.assertIn('[y/N]', prompt)
            confirm.return_value = 'y'
            self.install()
            self.assertEqual(confirm.call_count, 2)
        self.assertEqual(self.state()['status'], 'installed')
        self.assertEqual(json.loads((new_local / 'state.json').read_text())['status'], 'restored')
        self.assertEqual(binary.read_bytes(), b'----WXYZ----')

    def test_declined_or_interrupted_profile_switch_does_not_change_files(self):
        requested = dict(self.profile, id=self.profile['id'] + '-switch-test')
        before = {str(p.relative_to(self.root)): backups.digest(p)
                  for p in self.root.rglob('*') if p.is_file()}
        for answer in ('', 'n', 'no', 'maybe', EOFError(), KeyboardInterrupt()):
            with self.subTest(answer=answer), \
                    patch.object(recovery, 'applied_profile', return_value=(self.profile, {}, self.local, 'installed')), \
                    patch.object(installer, 'restore') as restore, \
                    patch('builtins.input', return_value=answer if isinstance(answer, str) else None,
                          side_effect=None if isinstance(answer, str) else answer):
                installer.install(self.app, requested, self.root / '.local' / requested['id'])
                restore.assert_not_called()
                installer.build.assert_not_called()
                self.assertEqual({str(p.relative_to(self.root)): backups.digest(p)
                                  for p in self.root.rglob('*') if p.is_file()}, before)

    def test_profile_switch_keeps_same_profile_and_recovery_guards(self):
        for status, requested, error in (
                ('installed', self.profile, 'already applied'),
                ('changed', dict(self.profile, id='other'), 'needs attention'),
                ('prepared', dict(self.profile, id='other'), 'needs attention'),
                ('restoring', dict(self.profile, id='other'), 'needs attention'),
                ('installed', dict(self.profile, id='other', original_sha256='0' * 64), 'different game binary')):
            with self.subTest(status=status, requested=requested['id']), \
                    patch.object(recovery, 'applied_profile', return_value=(self.profile, {}, self.local, status)), \
                    patch('builtins.input') as confirm, patch.object(installer, 'restore') as restore:
                with self.assertRaisesRegex(RuntimeError, error):
                    installer.install(self.app, requested, self.root / '.local' / requested['id'])
                confirm.assert_not_called()
                restore.assert_not_called()

    def test_framework_diff_survives_resigning_update_and_restore(self):
        binary = self.app / self.profile['framework_binary']
        original = b'----abcd----' + bytes(range(256)) * 2048
        binary.write_bytes(original)
        self.profile['original_sha256'] = backups.digest(binary)
        signature_byte = [1]

        def sign_framework(*args):
            target = Path(args[-1])
            if '--force' in args and target.suffix == '.framework':
                framework_binary = target / binary.name
                data = bytearray(framework_binary.read_bytes())
                # Signing can change headers, signature location and file length.
                data[signature_byte[0] * backups.BLOCK_SIZE + 50] ^= 1
                framework_binary.write_bytes(data + bytes(signature_byte) * 100)

        with patch.object(installer, 'run', side_effect=sign_framework):
            self.install()
            backup = self.local / 'original' / self.profile['framework_binary']
            self.assertFalse(backup.exists())
            self.assertLess(backups.diff_path(backup).stat().st_size, len(original) // 10)
            self.assertEqual(recovery.original_binary(self.app, self.profile, self.local), original)
            signature_byte[0] = 3
            installer.update(self.app, self.state(), self.profile, self.local)
            self.assertEqual(recovery.original_binary(self.app, self.profile, self.local), original)
            signature_byte[0] = 5
            real_replace = installer.replace_file

            def fail_main(source, target):
                if target == self.app / self.profile['executable']:
                    raise OSError('interrupted update')
                real_replace(source, target)

            with patch.object(installer, 'replace_file', side_effect=fail_main), \
                    patch.object(installer, 'restore', side_effect=OSError('rollback interrupted')):
                with self.assertRaises(OSError):
                    installer.update(self.app, self.state(), self.profile, self.local)
            self.assertEqual(self.state()['status'], 'prepared')
            self.assertEqual(recovery.original_binary(self.app, self.profile, self.local), original)
            installer.restore(self.app, self.state(), self.profile, self.local)
            self.assertEqual(binary.read_bytes(), original)
            self.install()
            installer.restore(self.app, self.state(), self.profile, self.local)
            self.assertEqual(binary.read_bytes(), original)

    def test_damaged_framework_diff_is_rejected_before_restore(self):
        self.install()
        binary = self.app / self.profile['framework_binary']
        before = binary.read_bytes()
        backup = self.local / 'original' / self.profile['framework_binary']
        backups.diff_path(backup).write_bytes(b'damaged diff')
        with self.assertRaisesRegex(RuntimeError, 'Original backup changed'):
            installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertEqual(binary.read_bytes(), before)
        self.assertEqual(self.state()['status'], 'installed')

    def test_resolver_reads_the_reconstructed_original_framework(self):
        original = (self.app / self.profile['framework_binary']).read_bytes()
        self.install()
        metadata = self.app / 'Data/Managed/Metadata/global-metadata.dat'
        metadata.parent.mkdir(parents=True)
        metadata.write_bytes(b'metadata')
        contracts = self.root / 'signatures'
        contracts.mkdir()
        (contracts / (self.profile['bundle_id'] + '.json')).write_text('{}')
        resolved = copy.deepcopy(self.profile)
        resolved['resolution'] = {'contract_sha256': 'a' * 64}
        with patch.object(recovery, 'applied_profile', return_value=(self.profile, self.state(), self.local, 'installed')), \
                patch('patcher.signatures.resolve_profile', return_value=resolved) as resolve:
            installer.resolve_app_profile(self.app, recovery.read_app_info(self.app), self.profile)
        self.assertEqual(resolve.call_args.args[0], original)

    def test_framework_staging_rejects_link_to_live_binary(self):
        staged = self.root / 'staged.app'
        binary = self.profile['framework_binary']
        (staged / binary).parent.mkdir(parents=True)
        (staged / binary).symlink_to(self.app / binary)
        with self.assertRaisesRegex(RuntimeError, 'Unexpected link'):
            installer.stage_framework(staged, self.profile, self.local, (self.app / binary).read_bytes())

    def test_staging_failure_can_retry_with_saved_backup(self):
        with patch.object(installer, 'stage_framework', side_effect=RuntimeError('signing failed')):
            with self.assertRaisesRegex(RuntimeError, 'signing failed'):
                self.install()
        self.assertEqual(self.state()['status'], 'restored')
        self.install()
        self.assertEqual(self.state()['status'], 'installed')

    def test_interrupted_backup_can_retry(self):
        with patch.object(installer.shutil, 'copytree', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                self.install()
        self.assertFalse(self.local.exists())
        self.install()
        self.assertEqual(self.state()['status'], 'installed')

    def test_reapply_rejects_changed_backup_signatures(self):
        self.install()
        installer.restore(self.app, self.state(), self.profile, self.local)
        before = self.state()
        signature = self.local / 'original/_CodeSignature/CodeResources'
        signature.write_bytes(b'damaged backup')
        with self.assertRaisesRegex(RuntimeError, 'saved original file.*has changed'):
            self.install()
        self.assertEqual(self.state(), before)
        self.assertFalse((self.app / recovery.LIBRARY).exists())

    def test_restore_rejects_extra_backup_signature_and_reapply_rejects_live_changes(self):
        self.install()
        extra = self.local / 'original/_CodeSignature/extra'
        extra.write_bytes(b'independent data')
        with self.assertRaisesRegex(RuntimeError, 'backup signatures changed'):
            installer.restore(self.app, self.state(), self.profile, self.local)
        extra.unlink()
        installer.restore(self.app, self.state(), self.profile, self.local)
        live = self.app / '_CodeSignature/CodeResources'
        live.write_bytes(b'independent change')
        with self.assertRaisesRegex(RuntimeError, 'game signatures differ'):
            self.install()
        self.assertEqual(live.read_bytes(), b'independent change')

    def test_restore_and_update_reject_unrecorded_signature_files(self):
        self.install()
        before = backups.digest(self.app / self.profile['framework_binary'])
        _, framework, _ = recovery.app_paths(self.profile)
        for directory in ('_CodeSignature', framework + '/_CodeSignature'):
            with self.subTest(directory=directory):
                extra = self.app / directory / 'independent-resource'
                extra.write_bytes(b'independent data')
                with self.assertRaisesRegex(RuntimeError, 'Unrecognized signature'):
                    installer.restore(self.app, self.state(), self.profile, self.local)
                with self.assertRaisesRegex(RuntimeError, 'Unrecognized signature'):
                    installer.update(self.app, self.state(), self.profile, self.local)
                self.assertEqual(extra.read_bytes(), b'independent data')
                self.assertEqual(backups.digest(self.app / self.profile['framework_binary']), before)
                extra.unlink()

    def test_installed_status_rejects_missing_executable_permission(self):
        self.install()
        (self.app / self.profile['executable']).chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, 'cannot be run'):
            recovery.check_installed(self.app, self.state(), self.profile)
        (self.root / 'profiles').mkdir()
        (self.root / 'profiles' / (self.profile['id'] + '.json')).write_text('{}')
        with patch.object(cli, 'select_profile', return_value=self.profile), \
                patch.object(recovery, 'load_profile', return_value=self.profile), \
                patch('sys.argv', ['patch.py', 'status', '--app', str(self.app)]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            cli.main()
        self.assertIn('Needs attention', out.getvalue())

    def test_signing_failure_does_not_touch_the_live_app(self):
        before = {str(path.relative_to(self.app)): backups.digest(path)
                  for path in self.app.rglob('*') if path.is_file()}
        def fail_sign(*args):
            if '--force' in args and args[-1].endswith(self.app.name):
                raise RuntimeError('signing failed')
        with patch.object(installer, 'run', side_effect=fail_sign):
            with self.assertRaisesRegex(RuntimeError, 'signing failed'):
                self.install()
        after = {str(path.relative_to(self.app)): backups.digest(path)
                 for path in self.app.rglob('*') if path.is_file()}
        self.assertEqual(after, before)
        self.assertEqual(self.state()['status'], 'restored')

    def test_damaged_signature_backup_is_rejected_before_restore(self):
        self.install()
        backup_signature = self.local / 'original/_CodeSignature/CodeResources'
        backup_signature.unlink()
        executable = self.app / self.profile['executable']
        before = backups.digest(executable)
        with self.assertRaisesRegex(RuntimeError, 'Original backup changed'):
            installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertEqual(backups.digest(executable), before)
        self.assertTrue((self.app / '_CodeSignature/CodeResources').exists())

    def test_missing_registry_requires_exact_install_before_migration(self):
        self.install()
        main = self.app / self.profile['executable']
        registry = bridge_registry._root(self.app, self.profile['bundle_id'], self.profile['version'])
        registry.rename(self.root / 'old-registry')
        original = main.read_bytes()
        changed = bytearray(original)
        changed[600] ^= 1
        main.write_bytes(changed)
        with self.assertRaises(RuntimeError):
            installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertEqual(main.read_bytes(), changed)
        self.assertFalse(registry.exists())
        main.write_bytes(original)
        installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertEqual(self.state()['status'], 'restored')

    def test_recovery_rechecks_pending_executable_before_adopting_it(self):
        self.install()
        main = self.profile['executable']
        registry = bridge_registry.load(self.app, self.profile['bundle_id'], self.profile['version'], main)
        staged = self.root / 'staged.app'
        shutil.copytree(self.app, staged)
        bridge_registry.begin(registry, registry['owners'], staged)
        record = Path(registry['root']) / 'state.json'
        before = record.read_bytes()
        (self.app / main).write_bytes(b'changed after validation')
        with self.assertRaisesRegex(RuntimeError, 'changed during recovery'):
            bridge_registry.recover(registry, self.app)
        self.assertEqual(record.read_bytes(), before)

    def test_update_rejects_missing_installed_hashes(self):
        self.install()
        for path in (recovery.LIBRARY, self.profile['framework_binary'], self.profile['executable']):
            state = self.state()
            del state['installed'][path]
            with self.subTest(path=path), self.assertRaisesRegex(RuntimeError, 'incomplete'):
                installer.update(self.app, state, self.profile, self.local)

    def test_update_and_restore_preserve_changes_during_signing(self):
        self.install()
        state = self.state()
        for operation, relative in ((installer.update, self.profile['framework_binary']),
                                    (installer.restore, recovery.LIBRARY)):
            path = self.app / relative
            original = path.read_bytes()
            with self.subTest(operation=operation.__name__), \
                    patch.object(installer, 'sign_app', side_effect=lambda _: path.write_bytes(b'changed')):
                with self.assertRaisesRegex(RuntimeError, 'changed while'):
                    operation(self.app, dict(state), self.profile, self.local)
                self.assertEqual(path.read_bytes(), b'changed')
            path.write_bytes(original)
        installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertEqual(self.state()['status'], 'restored')

    def test_install_does_not_record_unplanned_bridge_contents(self):
        replace = installer.replace_file

        def change_bridge(source, target):
            replace(source, target)
            if target == self.app / recovery.LIBRARY:
                target.write_bytes(b'independent change')

        with patch.object(installer, 'replace_file', side_effect=change_bridge):
            with self.assertRaises(RuntimeError):
                self.install()
        self.assertEqual(self.state()['status'], 'prepared')
        self.assertEqual((self.app / recovery.LIBRARY).read_bytes(), b'independent change')

    def test_restore_rejects_framework_link_before_staging(self):
        self.install()
        binary = self.app / self.profile['framework_binary']
        other = self.root / 'other-framework'
        binary.rename(other)
        binary.symlink_to(other)
        before = other.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'link'):
            installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertEqual(other.read_bytes(), before)
        self.assertEqual(self.state()['status'], 'installed')

    def test_changed_live_signature_is_rejected(self):
        self.install()
        signature = self.app / '_CodeSignature/CodeResources'
        signature.write_bytes(b'independent change')
        with self.assertRaisesRegex(RuntimeError, 'file changed after patching'):
            recovery.check_installed(self.app, self.state(), self.profile)
        with self.assertRaisesRegex(RuntimeError, 'does not match a recorded'):
            installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertEqual(signature.read_bytes(), b'independent change')

    def resign_with_plugin(self):
        main = self.app / self.profile['executable']
        main.write_bytes(fixtures.signed_executable(b'original signature'))
        self.install()
        plugin = self.app / 'Frameworks/UserPlugins/Example.dylib'
        plugin.parent.mkdir()
        plugin.write_bytes(b'custom plugin')
        main.write_bytes(add_dylib(
            fixtures.signed_executable(b'new plugin signature, different size'), bridge_registry.LOAD_PATH))
        (self.app / '_CodeSignature/CodeResources').write_bytes(b'plugin resource seal')
        return plugin

    def test_plugin_resigning_allows_status_update_restore_and_reapply(self):
        plugin = self.resign_with_plugin()
        main = self.profile['executable']
        registry_root = bridge_registry._root(self.app, self.profile['bundle_id'], self.profile['version'])
        with patch.object(bridge_registry.subprocess, 'run',
                          return_value=subprocess.CompletedProcess([], 0)) as verify:
            recovery.check_installed(self.app, self.state(), self.profile)
            verify.assert_called_once_with(
                ['/usr/bin/codesign', '--verify', '--strict', '--ignore-resources', str(self.app)],
                capture_output=True)
            registry = json.loads((registry_root / 'state.json').read_text())
            self.assertEqual(registry['current']['main_sha256'], backups.digest(self.app / main))
            self.bridge.write_bytes(b'bridge-v2')
            installer.update(self.app, self.state(), self.profile, self.local)
            installer.restore(self.app, self.state(), self.profile, self.local)
            self.assertEqual(plugin.read_bytes(), b'custom plugin')
            self.assertFalse(has_dylib((self.app / main).read_bytes(), bridge_registry.LOAD_PATH))
            self.install()
            recovery.check_installed(self.app, self.state(), self.profile)
        self.assertEqual(plugin.read_bytes(), b'custom plugin')

    def test_restore_after_plugin_removal_reseals_the_staged_app(self):
        plugin = self.resign_with_plugin()
        plugin.unlink()
        shutil.rmtree(plugin.parent)
        with patch.object(bridge_registry.subprocess, 'run',
                          return_value=subprocess.CompletedProcess([], 0)):
            installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertFalse(plugin.exists())
        signs = [call.args for call in installer.run.call_args_list if '--force' in call.args]
        self.assertEqual(Path(signs[-1][-1]).name, self.app.name)
        self.assertNotEqual(Path(signs[-1][-1]), self.app)
        self.assertEqual(self.state()['status'], 'restored')

    def test_resigning_does_not_accept_changed_code_load_commands_or_invalid_signature(self):
        self.resign_with_plugin()
        main = self.app / self.profile['executable']
        resigned = main.read_bytes()
        registry_root = bridge_registry._root(self.app, self.profile['bundle_id'], self.profile['version'])
        record = (registry_root / 'state.json').read_bytes()
        changed_code = bytearray(resigned)
        changed_code[600] ^= 1
        changed_loads = add_dylib(bytearray(resigned), '@executable_path/unknown.dylib')
        for contents, valid_signature in ((changed_code, True), (changed_loads, True), (resigned, False)):
            with self.subTest(valid_signature=valid_signature, contents=contents[:32]):
                main.write_bytes(contents)
                with patch.object(bridge_registry.subprocess, 'run',
                                  return_value=subprocess.CompletedProcess([], 0 if valid_signature else 1)):
                    with self.assertRaises(RuntimeError):
                        installer.restore(self.app, self.state(), self.profile, self.local)
                self.assertEqual(main.read_bytes(), contents)
                self.assertEqual((registry_root / 'state.json').read_bytes(), record)
                self.assertEqual(self.state()['status'], 'installed')

    def test_partial_restore_can_resume_but_rejects_unrelated_changes(self):
        self.install()
        real_replace = installer.replace_file
        def fail_main(source, target):
            if target == self.app / self.profile['executable']:
                raise OSError('write failed')
            real_replace(source, target)
        with patch.object(installer, 'replace_file', side_effect=fail_main):
            with self.assertRaises(OSError):
                installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertEqual(self.state()['status'], 'restoring')
        main = self.app / self.profile['executable']
        saved = main.read_bytes()
        main.write_bytes(b'unrelated change')
        with self.assertRaisesRegex(RuntimeError, 'does not match a recorded'):
            installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertEqual(main.read_bytes(), b'unrelated change')
        main.write_bytes(saved)
        installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertEqual(self.state()['status'], 'restored')

    def test_interrupted_install_can_restore_planned_files(self):
        real_replace = installer.replace_file
        def fail_main(source, target):
            if target == self.app / self.profile['executable']:
                raise OSError('interrupted')
            real_replace(source, target)
        with patch.object(installer, 'replace_file', side_effect=fail_main), \
                patch.object(installer, 'restore', side_effect=OSError('rollback interrupted')):
            with self.assertRaises(OSError):
                self.install()
        self.assertEqual(self.state()['status'], 'prepared')
        installer.restore(self.app, self.state(), self.profile, self.local)
        self.assertEqual(self.state()['status'], 'restored')

    def test_update_signing_failure_keeps_the_current_install(self):
        self.install()
        self.bridge.write_bytes(b'bridge-v2')
        def fail_sign(*args):
            if '--force' in args and args[-1].endswith(self.app.name):
                raise RuntimeError('signing interrupted')
        before = {str(path.relative_to(self.app)): backups.digest(path)
                  for path in self.app.rglob('*') if path.is_file()}
        with patch.object(installer, 'run', side_effect=fail_sign):
            with self.assertRaisesRegex(RuntimeError, 'signing interrupted'):
                installer.update(self.app, self.state(), self.profile, self.local)
        after = {str(path.relative_to(self.app)): backups.digest(path)
                 for path in self.app.rglob('*') if path.is_file()}
        self.assertEqual(after, before)
        self.assertEqual(self.state()['status'], 'installed')

    def test_cli_allows_restore_of_prepared_operation(self):
        state = {'status': 'prepared'}
        with patch.object(cli, 'select_profile', return_value=self.profile), \
                patch.object(recovery, 'applied_profile', return_value=(self.profile, state, self.local, 'prepared')), \
                patch.object(installer, 'restore') as restore, \
                patch('sys.argv', ['patch.py', 'restore', '--app', str(self.app)]):
            cli.main()
        restore.assert_called_once_with(self.app, state, self.profile, self.local)

    def test_modified_saved_main_is_not_reported_unpatched(self):
        self.install()
        installer.restore(self.app, self.state(), self.profile, self.local)
        (self.app / self.profile['executable']).write_bytes(b'modified executable')
        with patch.object(cli, 'select_profile', return_value=self.profile), \
                patch('sys.argv', ['patch.py', 'status', '--app', str(self.app)]):
            with self.assertRaisesRegex(RuntimeError, 'differs from its saved original'):
                cli.main()

    def test_missing_main_is_not_reported_unpatched(self):
        (self.app / self.profile['executable']).unlink()
        with patch.object(cli, 'select_profile', return_value=self.profile), \
                patch('sys.argv', ['patch.py', 'status', '--app', str(self.app)]):
            with self.assertRaisesRegex(RuntimeError, 'executable is missing'):
                cli.main()

    def test_bad_evidence_path_is_rejected(self):
        profile = load_profile()
        profile['validation']['evidence'] = 'docs/missing.md'
        with self.assertRaisesRegex(RuntimeError, 'evidence'):
            validate(profile, profile['id'])


class ProcessCheckTests(unittest.TestCase):
    def test_process_errors_are_distinct_from_running_game(self):
        with patch.object(installer.subprocess, 'run') as run:
            run.return_value = subprocess.CompletedProcess([], 3, b'', b'process service unavailable')
            with self.assertRaisesRegex(RuntimeError, 'Could not check.*process service unavailable'):
                installer.closed(load_profile())
            run.return_value = subprocess.CompletedProcess([], 0, b'123', b'')
            with self.assertRaisesRegex(RuntimeError, 'Quit'):
                installer.closed(load_profile())
            run.return_value = subprocess.CompletedProcess([], 1, b'', b'')
            installer.closed(load_profile())

    def test_long_executable_name_matches_basename(self):
        profile = dict(load_profile(), executable='ZenlessZoneZeroBeta')
        with patch.object(installer.subprocess, 'run') as run:
            run.side_effect = [
                subprocess.CompletedProcess([], 0, b'101 102\n', b''),
                subprocess.CompletedProcess([], 0, b'/Applications/Other.app/ZenlessZoneZeroOther\n', b''),
            ]
            installer.closed(profile)
            self.assertEqual(run.call_args_list[0].args[0], ['/usr/bin/pgrep', '-x', 'ZenlessZoneZero'])
            self.assertEqual(run.call_args_list[1].args[0], ['/bin/ps', '-p', '101,102', '-o', 'comm='])

            run.reset_mock()
            run.side_effect = [
                subprocess.CompletedProcess([], 0, b'205\n', b''),
                subprocess.CompletedProcess([], 0, b'/Applications/ZZZ.app/ZenlessZoneZeroBeta\n', b''),
            ]
            with self.assertRaisesRegex(RuntimeError, 'Quit'):
                installer.closed(profile)
