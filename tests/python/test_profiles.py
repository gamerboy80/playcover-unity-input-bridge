import copy
from pathlib import Path
import unittest
import json
import tempfile
from unittest.mock import patch
from patcher import profiles as module

from patcher.profiles import ROOT, generate_header, load_profile, validate, select_profile


class ProfileTests(unittest.TestCase):
    def test_unreal_path_toggle_only_changes_filename_edit(self):
        profile = load_profile('silver-palace')
        edit = next(p for p in profile['patches'] if p['name'] == 'mac-absolute-file-paths')
        edit['enabled'] = True
        enabled = module.instruction_patches(profile)
        edit['enabled'] = False
        validate(profile, profile['id'])
        enabled.remove((int(edit['file_offset'], 16), bytes.fromhex(edit['expected']),
                        bytes.fromhex(edit['replacement'])))
        self.assertEqual(module.instruction_patches(profile), enabled)
        edit['enabled'] = 'false'
        with self.assertRaisesRegex(RuntimeError, 'boolean enabled'):
            validate(profile, profile['id'])

    def test_unreal_path_literals_and_page_displacements(self):
        from patcher.unreal_paths import path_edit
        image = unittest.mock.Mock()
        image.vm.return_value = 0x100002010
        image.file.side_effect = lambda vm, size, segment: {0x100001100: 160, 0x100004200: 176}[vm]
        image.data = bytearray(200)
        image.function_set = {0x100002100, 0x100002200}
        image.data[160:170] = '/var/'.encode('utf-16le')
        image.data[176:190] = '/Users/'.encode('utf-16le')
        image.data[0x64:0x84] = bytes.fromhex(
            'e1fffff021000491e0830191a2008052 230080525e000094e0020034e83340f9')

        def plan():
            return path_edit(image, 0, 0x100001100, 0x100004200, 0x100002100, 0x100002200)

        old, new = plan()
        self.assertEqual(len(old), 40)
        self.assertEqual(new.hex(), 'e08301913b000094010000d021000891e0830191e2008052'
                                    '23008052750000940003003506000014')
        image.data[0x64] ^= 1
        with self.assertRaisesRegex(RuntimeError, 'iOS prefix check'):
            plan()
        image.data[0x64] ^= 1
        image.data[176] = 0
        with self.assertRaisesRegex(RuntimeError, 'path prefix'):
            plan()

    def test_all_profiles_validate_and_generate_named_constants(self):
        for path in (ROOT / 'profiles').rglob('*.json'):
            with self.subTest(profile=path.stem):
                profile = load_profile(path.stem)
                header = generate_header(profile)
                self.assertIn('#define GameProfileID "' + path.stem + '"', header)
                if profile['bridge']['backend']=='unity-input-system-v1':
                    self.assertIn('#define GameMouseMakeCurrent ', header)
                    self.assertIn('#define GameFieldMouseScroll ', header)
                elif profile['bridge']['backend']=='unreal-ios-v1':
                    self.assertIn('#define GamePollSlot ', header)
                    self.assertNotIn('GameStatics', header)
                else:
                    self.assertIn('#define GameKeySlot ', header)
                    self.assertIn('#define GameLegacyScrollUnitsPerStep ' +
                                  str(profile['bridge']['scroll_units_per_step']), header)
                    self.assertIn('#define GameLegacyBackend 1', header)
                self.assertEqual(header, generate_header(profile))

    def test_unreal_profile_requires_selection_and_exact_layout(self):
        p = load_profile('silver-palace')
        info = dict(CFBundleIdentifier=p['bundle_id'], CFBundleShortVersionString=p['version'],
                    CFBundleExecutable=p['executable'])
        with self.assertRaises(module.NoMatchingProfile):
            select_profile(info)
        self.assertEqual(select_profile(info, 'silver-palace'), p)
        for mutate in (lambda b: b.update(uuid='bad'),
                       lambda b: b['addresses'].pop('DispatchEvent'),
                       lambda b: b['addresses'].update(PollSlot='0x1004'),
                       lambda b: b['fields'].update(Wheel=b['fields']['MouseY'])):
            invalid = copy.deepcopy(p)
            mutate(invalid['bridge'])
            with self.assertRaises(RuntimeError):
                validate(invalid, invalid['id'])

    def test_app_selection_aliases_and_mismatches(self):
        for alias in ('hsr', 'zzz-3.3.0'):
            profile = load_profile(alias)
            self.assertEqual(profile['id'], profile['bundle_id'] + '-' + profile['version'])
            info = {'CFBundleIdentifier': profile['bundle_id'],
                    'CFBundleShortVersionString': profile['version'],
                    'CFBundleExecutable': profile['executable']}
            self.assertEqual(select_profile(info), profile)
            self.assertEqual(select_profile(info, alias), profile)
            for key in info:
                wrong = dict(info, **{key: 'unsupported'})
                with self.assertRaisesRegex(RuntimeError, 'No matching profile'):
                    select_profile(wrong)
                with self.assertRaisesRegex(RuntimeError, 'does not match|No matching profile'):
                    select_profile(wrong, alias)
        with tempfile.TemporaryDirectory() as tmp, patch.object(module, 'ROOT', Path(tmp)):
            directory = Path(tmp) / 'profiles'
            directory.mkdir()
            for name in ('build-a', 'build-b'):
                (directory / (name + '.json')).write_text(json.dumps(dict(profile, id=name)))
            with self.assertRaisesRegex(RuntimeError, 'Ambiguous'):
                select_profile(info)

    def test_legacy_scroll_units_require_a_bounded_integer(self):
        for value in (0, -1, 1201, True, '120', None):
            profile = load_profile('hsr')
            profile['bridge']['scroll_units_per_step'] = value
            with self.assertRaisesRegex(RuntimeError, 'scroll units'):
                validate(profile, profile['id'])

    def test_test_alias_skips_a_single_stale_generated_profile(self):
        template = load_profile('zzz-test')
        generated = dict(template, id='generated-test', version='99.0',
                         resolution={'contract_sha256': '0' * 64})
        info = {'CFBundleIdentifier': generated['bundle_id'],
                'CFBundleShortVersionString': generated['version'],
                'CFBundleExecutable': generated['executable']}
        with tempfile.TemporaryDirectory() as tmp, patch.object(module, 'ROOT', Path(tmp)):
            for directory in ('profiles', 'signatures', '.local/profiles'):
                (Path(tmp) / directory).mkdir(parents=True)
            (Path(tmp) / 'profiles' / (template['id'] + '.json')).write_text(json.dumps(template))
            (Path(tmp) / 'signatures' / (template['bundle_id'] + '.json')).write_text('{}')
            (Path(tmp) / '.local/profiles/generated-test.json').write_text(json.dumps(generated))
            with self.assertRaises(module.NoMatchingProfile):
                select_profile(info, 'zzz-test')
            self.assertEqual(select_profile(info, 'generated-test'), generated)

    def test_separate_type_statics_require_the_complete_layout(self):
        profile = load_profile('endfield')
        header = generate_header(profile)
        self.assertIn('#define GameTypeStatics 1', header)
        self.assertIn('#define GameFieldStaticKeyboard 0x0ULL', header)
        for group, name in (('addresses','KeyboardType'), ('fields','StaticFields')):
            incomplete = copy.deepcopy(profile)
            incomplete['bridge'][group].pop(name)
            with self.assertRaisesRegex(RuntimeError, 'missing bridge'):
                validate(incomplete, incomplete['id'])
        profile['bridge']['static_storage'] = 'unknown'
        with self.assertRaisesRegex(RuntimeError, 'static storage'):
            validate(profile, profile['id'])

    def test_legacy_supplement_requires_callbacks_and_scroll_scale(self):
        profile = load_profile('endfield')
        self.assertIn('#define GameLegacySupplement 1', generate_header(profile))
        self.assertIn('#define GameLegacyButtons 1', generate_header(profile))
        invalid = copy.deepcopy(profile)
        invalid['bridge']['legacy_buttons'] = 'false'
        with self.assertRaisesRegex(RuntimeError, 'legacy_buttons'):
            validate(invalid, invalid['id'])
        for group, name in (('addresses','AxisSlot'), ('addresses','FrameCount')):
            incomplete = copy.deepcopy(profile)
            incomplete['bridge'][group].pop(name)
            with self.assertRaisesRegex(RuntimeError, 'missing bridge'):
                validate(incomplete, incomplete['id'])
        profile['bridge']['scroll_units_per_step'] = 0
        with self.assertRaisesRegex(RuntimeError, 'scroll units'):
            validate(profile, profile['id'])
        profile = load_profile('hsr')
        profile['bridge']['legacy_input'] = True
        with self.assertRaisesRegex(RuntimeError, 'legacy_input'):
            validate(profile, profile['id'])

    def test_camera_mapping_must_be_complete(self):
        profile = load_profile('endfield')
        for name in ('CameraManagerType', 'CameraInput', 'CameraStaticOffset'):
            invalid = copy.deepcopy(profile)
            invalid['bridge']['addresses'].pop(name)
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'complete verified mapping'):
                validate(invalid, invalid['id'])

    def test_axis_aliases_reject_ambiguous_or_invalid_labels(self):
        profile = load_profile('endfield')
        self.assertIn('#define GameLegacyAxisXName "MouseAxis1"', generate_header(profile))
        for axes in ({'z':'MouseAxis1'}, {'x':''}, {'x':'a\nb'}, {'x':12},
                     {'x':'Mouse Y'}, {'x':'same','scroll':'SAME'}):
            invalid = copy.deepcopy(profile)
            invalid['bridge']['legacy_axes']=axes
            with self.subTest(axes=axes), self.assertRaises(RuntimeError):
                validate(invalid, invalid['id'])

    def test_a_new_profile_changes_generated_runtime_values(self):
        profile = load_profile()
        profile['id'] = 'another-game-1.0'
        profile['bridge']['addresses']['NativeTime'] = '0x123400'
        profile['bridge']['addresses']['EnableMouseProcessing'] = '0x0'
        header = generate_header(validate(profile, profile['id']))
        self.assertIn('#define GameNativeTime 0x123400ULL', header)
        self.assertIn('#define GameEnableMouseProcessing 0x0ULL', header)

    def test_optional_mouse_callbacks_default_off_and_require_pointer_alignment(self):
        profile = load_profile()
        from patcher.profiles import OPTIONAL_ADDRESSES
        for key in OPTIONAL_ADDRESSES:
            profile['bridge']['addresses'].pop(key, None)
        header = generate_header(validate(profile, profile['id']))
        self.assertIn('#define GameLegacyMousePresentSlot 0x0ULL', header)
        profile['bridge']['addresses']['LegacyMousePresentSlot'] = '0x1004'
        with self.assertRaisesRegex(RuntimeError, 'callback slot'):
            validate(profile, profile['id'])

    def test_rejects_unknown_backend_paths_missing_addresses_and_unsafe_patches(self):
        original = load_profile()
        mutations = [
            lambda p: p.update(schema_version=2),
            lambda p: p.update(framework_binary='../UnityFramework'),
            lambda p: p['bridge'].update(backend='guessed-engine'),
            lambda p: p['bridge']['addresses'].pop('NativeTime'),
            lambda p: p['bridge']['addresses'].update(NativeTime='0x3'),
            lambda p: p['bridge'].update(mouse_state_bytes=65),
            lambda p: p['patches'][0].update(replacement='ff'),
            lambda p: p['patches'].append(dict(p['patches'][0], name='overlaps')),
        ]
        for mutate in mutations:
            profile = copy.deepcopy(original)
            mutate(profile)
            with self.subTest(profile=profile), self.assertRaises(RuntimeError):
                validate(profile, original['id'])
        with self.assertRaisesRegex(RuntimeError, 'profile ID'):
            load_profile('../escape')


if __name__ == '__main__':
    unittest.main()
