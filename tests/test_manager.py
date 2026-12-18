import json
from pathlib import Path
import plistlib
import shutil
import tempfile
import unittest
from unittest.mock import patch

import manager
import patch as installer
import profiles
import test_patch as fixtures


class ManagerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.profile = profiles.load_profile('zzz')
        self.app, _ = fixtures.PatchTests().fake_app(self.root, self.profile)
        self.profile["patches"][0].update(name="fixture", reason="Test file")
        directory = self.root / 'profiles'
        directory.mkdir()
        test = dict(self.profile, id=self.profile['id'] + '-test', test_only=True)
        for profile in (self.profile, test):
            (directory / (profile['id'] + '.json')).write_text(json.dumps(profile))
        for module, name in ((profiles, 'ROOT'), (installer, 'ROOT'), (installer, 'PLAYCOVER_APPS')):
            override = patch.object(module, name, self.root)
            override.start()
            self.addCleanup(override.stop)

    def game(self):
        game, = manager.inventory([str(self.app)])
        return game

    def test_inventory_checks_files_and_filters_other_apps(self):
        other = self.root / 'Other.app'
        other.mkdir()
        (other / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'other'}))
        game = self.game()
        self.assertEqual(game['status'], 'unpatched')
        self.assertEqual([p['test'] for p in game['profiles']], [False, True])
        (self.app / self.profile['framework_binary']).write_bytes(b'changed')
        self.assertEqual(self.game()['status'], 'error')
        self.assertEqual(len(manager.inventory([other])), 2)

    def test_unknown_version_and_test_only(self):
        (self.root / 'profiles' / (self.profile['id'] + '.json')).unlink()
        self.assertEqual([p['test'] for p in self.game()['profiles']], [True])
        info = installer.read_app_info(self.app)
        info['CFBundleShortVersionString'] = '99'
        (self.app / 'Info.plist').write_bytes(plistlib.dumps(info))
        self.assertEqual(self.game()['status'], 'unsupported')
        self.assertFalse(self.game()['canResolve'])

    def test_plugin_blocks_install_even_after_scan(self):
        self.assertFalse(self.game()['plugin'])
        plugin = self.app / installer.ZZZ_PLUGIN
        plugin.parent.mkdir()
        plugin.touch()
        self.assertTrue(self.game()['plugin'])
        for action in ('install', 'update'):
            with patch('sys.argv', ['patch.py', action, '--app', str(self.app)]), \
                    self.assertRaisesRegex(RuntimeError, 'Custom Plugins'):
                installer.main()

    def test_lifecycle_and_local_update_detection(self):
        with patch.object(installer, 'closed'), patch.object(installer, 'build'), \
                patch.object(installer, 'run'), patch.object(installer, 'clone_app', side_effect=shutil.copytree):
            def run(action):
                with patch('sys.argv', ['patch.py', action, '--app', str(self.app), '--profile', self.profile['id']]):
                    installer.main()

            run('install')
            game = self.game()
            self.assertEqual(game['status'], 'installed')
            self.assertEqual(game['update'], 'current')
            self.assertEqual(len(game['profiles']), 1)
            local = Path(game['profiles'][0]['backup'])
            state = installer.read_state(local / 'state.json')
            state.pop('revision')
            installer.save_state(state, local)
            self.assertEqual(self.game()['update'], 'unknown')
            run('update')
            with patch.object(installer, 'patch_revision', return_value='new revision'):
                self.assertEqual(self.game()['update'], 'changed')
                run('update')
                self.assertEqual(self.game()['update'], 'current')
            run('restore')
            self.assertEqual(self.game()['status'], 'unpatched')

    def test_downloaded_menu_pack_refresh(self):
        profile = dict(self.profile, luau_discovery=True)
        pack = self.root / ('a' * 32 + '.bytes')
        pack.write_bytes(b'patched')
        record = {'patched': installer.digest(pack)}
        state = {'revision': installer.patch_revision(profile)}
        with patch.object(manager.luau, 'directory', return_value=self.root), \
                patch.object(manager.luau, 'panel_entry', return_value=(pack.name,)), \
                patch.object(manager.luau, 'saved_packs', return_value=[('download', pack, {}, record)]):
            self.assertEqual(manager.update_status(self.app, profile, state), 'current')
            pack.write_bytes(b'refreshed')
            self.assertEqual(manager.update_status(self.app, profile, state), 'scripts')

    def test_second_operation_rejected(self):
        with installer.installer_lock(), self.assertRaisesRegex(RuntimeError, 'Another patch operation'):
            with installer.installer_lock():
                self.fail('Overlapping install allowed')
