import copy
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from profiles import ROOT, load_profile
from signatures import (HsrMethods, Image, Metadata, callback_slot, decode, resolve_functions,
                        resolve_profile, rule_bytes, scan, static_load_offsets, unique, verify_function)


def uleb(value):
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return result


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


def fixture_metadata(shuffled=False, reordered_strings=False):
    data = bytearray(65536)
    pool = bytearray(b'mscorlib\0\0mscorlib.dll\0')
    def string(value):
        index = len(pool)
        pool.extend(value.encode() + b'\0')
        return index
    names = ['<Module>', 'Locale', '.ctor', 'msg', 'GetText', 'fmt', 'args']
    if reordered_strings:
        string('padding' * 60)
        names.reverse()
    indices = {name: string(name) for name in names}
    foo, bar, other = string('Foo'), string('Bar'), string('Other')
    columns = (16, 4, 28, 12) if shuffled else (4, 8, 20, 40)
    for index in range(105):
        first = {1: 0, 2: 3}.get(index, 0xffffffff)
        namespace = other if shuffled and index == 101 else 9
        token = 0x02000001 + (index - 100 if shuffled and index >= 100 else index)
        name = indices['<Module>'] if token == 0x02000001 else indices['Locale'] if index == 1 else string(f'Class{index}')
        pos = 0x2000 + index * 80
        for column, value in zip(columns, (first, namespace, token, name)):
            struct.pack_into('<I', data, pos + column, value)
    data[0x1000:0x1000 + len(pool)] = pool
    methods = [(1, indices['.ctor'], 0), (1, indices['GetText'], 1), (1, indices['GetText'], 2),
               (2, foo, 0), (2, bar, 0)]
    for index, (declaring, name, parameters) in enumerate(methods):
        pos = 0x5000 + index * 30
        token = 0x06000001 + index
        if shuffled:
            struct.pack_into('<I8xII8xBB', data, pos, declaring, name, token, parameters, int(name == indices['.ctor']))
        else:
            struct.pack_into('<II', data, pos, declaring, name)
            struct.pack_into('<HI', data, pos + 20, parameters, token)
    return data


class SignatureTests(unittest.TestCase):
    def rules(self):
        base = {'namespace': '', 'class': 'Class2', 'module': 'Test.dll', 'parameters': 0}
        return {
            'Foo': dict(base, method='Foo', pattern='000040b9c0035fd6', mask='ff03c0ffffffffff'),
            'Bar': dict(base, method='Bar', pattern='20008052c0035fd6'),
        }

    def test_metadata_and_signatures_resolve_relocated_methods_and_changed_fields(self):
        metadata = Metadata(fixture_metadata())
        for field in (0x154, 0x1c0):
            with self.subTest(field=field):
                image = Image(fixture_image(field))
                functions = resolve_functions(image, metadata, self.rules())
                self.assertEqual(functions, {'Foo': 0x10000220, 'Bar': 0x10000240})
                self.assertEqual(decode(image, functions['Foo'], 'load'), field)
                self.assertEqual(image.file(0x20000200), 0x1200)
                with self.assertRaisesRegex(RuntimeError, 'file-backed'):
                    image.file(0x20001000)

    def test_wrong_code_missing_method_and_ambiguous_metadata_are_rejected(self):
        metadata = Metadata(fixture_metadata())
        rules = self.rules()
        rules['Bar']['pattern'] = '40008052c0035fd6'
        with self.assertRaisesRegex(RuntimeError, 'native method table.*found 0'):
            resolve_functions(Image(fixture_image()), metadata, rules)
        rules = self.rules()
        rules['Foo']['parameters'] = 3
        with self.assertRaisesRegex(RuntimeError, 'Foo.*found 0'):
            resolve_functions(Image(fixture_image()), metadata, rules)
        data = fixture_metadata()
        data[0x6000:0x6000 + 90] = data[0x5000:0x5000 + 90]
        with self.assertRaisesRegex(RuntimeError, 'method records.*found 2'):
            Metadata(data)

    def test_shuffled_metadata_disambiguates_namespaces_and_reads_byte_parameter_counts(self):
        data = fixture_metadata(shuffled=True)
        metadata = Metadata(data)
        self.assertEqual([index for index, _ in metadata.classes['', '<Module>']], [0, 100])
        self.assertIn(('Other', 'Class101'), metadata.classes)
        ctor = {'namespace': '', 'class': 'Locale', 'method': '.ctor', 'parameters': 0}
        self.assertEqual(metadata.method(ctor), 1)
        self.assertEqual(metadata.method(dict(ctor, method='GetText', parameters=2)), 3)
        self.assertEqual(resolve_functions(Image(fixture_image()), metadata, self.rules()),
                         {'Foo': 0x10000220, 'Bar': 0x10000240})
        data[0x8000:0x8000 + 105 * 80] = data[0x2000:0x2000 + 105 * 80]
        with self.assertRaisesRegex(RuntimeError, 'IL2CPP type records.*found 2'):
            Metadata(data)

    def test_reordered_string_pool_and_duplicate_module_literals(self):
        metadata = Metadata(fixture_metadata(shuffled=True, reordered_strings=True))
        data = fixture_image()
        data[0x900:0x90a] = b'\0Test.dll\0'
        self.assertEqual(resolve_functions(Image(data), metadata, self.rules()),
                         {'Foo': 0x10000220, 'Bar': 0x10000240})
        # A second literal only introduces ambiguity if a different table also verifies.
        struct.pack_into('<QQ', data, 0x1400, 0x10000901, 0x20000500)
        struct.pack_into('<QQ', data, 0x1510, 0x10000280, 0x10000240)
        data[0x280:0x288] = data[0x220:0x228]
        with self.assertRaisesRegex(RuntimeError, 'native method table.*found 2'):
            resolve_functions(Image(data), metadata, self.rules())

    def test_native_branch_constraints_resolve_containing_function_and_helper(self):
        data = fixture_image()
        struct.pack_into('<2I', data, 0x200, 0x52800040, 0xd65f03c0)

        def selector(pos, called=0x220, first=0x220, second=0x200):
            struct.pack_into('<4I', data, pos,
                             0x94000000 | ((called - pos) // 4 & 0x3ffffff),
                             0x14000000 | ((first - pos - 4) // 4 & 0x3ffffff),
                             0x14000000 | ((second - pos - 8) // 4 & 0x3ffffff),
                             0xd65f03c0)

        selector(0x244)
        selector(0x284, called=0x200)
        pattern = '000000940000001400000014c0035fd6'
        mask = '000000fc000000fc000000fcffffffff'
        rules = {
            'Helper': dict(from_function='Selector', pattern=pattern, mask=mask, call_at=8),
            'Selector': dict(pattern=pattern, mask=mask, function_start=True,
                             same_target=[0, 4], distinct_targets=[4, 8],
                             target_verify=[dict(at=8, pattern='40008052c0035fd6')]),
        }
        self.assertEqual(resolve_functions(Image(data), None, rules),
                         {'Selector': 0x10000240, 'Helper': 0x10000200})

        for changes in (dict(called=0x200), dict(second=0x220), dict(second=0x280)):
            with self.subTest(changes=changes):
                selector(0x244, **changes)
                with self.assertRaisesRegex(RuntimeError, 'Selector: expected one verified match, found 0'):
                    resolve_functions(Image(data), None, rules)

        selector(0x244)
        rules['Helper']['call_at'] = 12
        with self.assertRaisesRegex(RuntimeError, 'Helper: expected direct branch target'):
            resolve_functions(Image(data), None, rules)
        rules['Helper']['call_at'] = 8
        selector(0x284)
        with self.assertRaisesRegex(RuntimeError, 'Selector: expected one verified match, found 2'):
            resolve_functions(Image(data), None, rules)

    def test_native_function_start_requires_pattern_to_fit_inside_function(self):
        data = fixture_image()
        struct.pack_into('<I', data, 0x23c, 0xd503201f)
        rules = {'CrossesBoundary': dict(pattern=data[0x23c:0x244].hex(), function_start=True)}
        with self.assertRaisesRegex(RuntimeError, 'CrossesBoundary: expected one verified match, found 0'):
            resolve_functions(Image(data), None, rules)

    def test_selector_checks_call_prefix_inside_its_function(self):
        data = fixture_image()
        selector = {'pattern': '00000014c0035fd6', 'mask': '000000fcffffffff', 'function_start': True,
                    'call_prefixes': [{'pattern': '00000094', 'mask': '000000fc'},
                                      {'pattern': '000000941f2003d5', 'mask': '000000fcffffffff'}],
                    'prefix_calls_target_at': 0}
        rules = {'Selector': selector, 'Helper': {'from_function': 'Selector', 'call_at': 0}}
        for prefix in (0x248, 0x244):
            struct.pack_into('<I', data, 0x248, 0xd503201f)
            struct.pack_into('<I', data, prefix, 0x94000000 | ((0x220 - prefix) // 4 & 0x3ffffff))
            struct.pack_into('<2I', data, 0x24c, 0x14000000 | ((0x220 - 0x24c) // 4 & 0x3ffffff), 0xd65f03c0)
            self.assertEqual(resolve_functions(Image(data), None, rules),
                             {'Selector': 0x10000240, 'Helper': 0x10000220})
            struct.pack_into('<I', data, prefix, 0x94000000)
            with self.assertRaisesRegex(RuntimeError, 'Selector: expected one verified match, found 0'):
                resolve_functions(Image(data), None, rules)
        struct.pack_into('<3I', data, 0x23c, 0x97fffff9, 0x17fffff8, 0xd65f03c0)
        with self.assertRaisesRegex(RuntimeError, 'Selector: expected one verified match, found 0'):
            resolve_functions(Image(data), None, rules)

    def test_reports_all_missing_native_function_signatures(self):
        absent = {'pattern': 'f0f0f0f0f0f0f0f0'}
        with self.assertRaises(RuntimeError) as raised:
            resolve_functions(Image(fixture_image()), None,
                              {'FirstMissing': absent, 'SecondMissing': absent})
        message = str(raised.exception)
        self.assertIn('FirstMissing: expected one verified match, found 0', message)
        self.assertIn('SecondMissing: expected one verified match, found 0', message)

    def test_named_method_resolution_allows_changed_body_and_checks_after_lookup(self):
        metadata = Metadata(fixture_metadata())
        rules = self.rules()
        rules['Foo']['registration_anchor'] = {
            'pattern': rules['Foo'].pop('pattern'), 'mask': rules['Foo'].pop('mask')}
        del rules['Bar']['pattern']
        data = fixture_image()
        struct.pack_into('<II', data, 0x240, 0x52800040, 0xd65f03c0)
        functions = resolve_functions(Image(data), metadata, rules)
        self.assertEqual(functions['Bar'], 0x10000240)
        rules['Bar']['verify'] = {'pattern': '20008052c0035fd6'}
        with self.assertRaisesRegex(RuntimeError, 'Bar validation: method found'):
            resolve_functions(Image(data), metadata, rules)
        # An entry check must never choose between two otherwise valid tables.
        struct.pack_into('<Q', data, 0x1100 - 16, 0x20000300)
        struct.pack_into('<QQ', data, 0x1300 + 16, 0x10000220, 0x10000200)
        with self.assertRaisesRegex(RuntimeError, 'native method table.*found 2'):
            resolve_functions(Image(data), metadata, rules)

    def test_callback_check_allows_register_changes_but_requires_the_loaded_target(self):
        data = fixture_image()
        for register in (1, 4):
            struct.pack_into('<4I', data, 0x220, 0x90080008, 0x91000108,
                             0xf9401100 | register, 0xd61f0000 | (register << 5))
            verify_function(Image(data), 0x10000220, {'abi': 'callback'})
        struct.pack_into('<I', data, 0x22c, 0xd61f0000)
        with self.assertRaisesRegex(RuntimeError, 'loaded pointer'):
            verify_function(Image(data), 0x10000220, {'abi': 'callback'})

    def test_equivalent_callback_addressing_after_recompilation(self):
        data = fixture_image()
        image = Image(data)
        # All four wrappers tail-call the slot at page + 0x20, preserving x0-x3.
        page, add, branch = 0x90080009, 0x9100412a, 0xd61f0160
        forms = [(page, 0xf940112b, branch),
                 (page, add, 0xf940094b, branch),
                 (page, add, 0x5280020c, 0xf86c694b, branch),
                 (page, add, 0x5280020c, 0x72a0000c, 0xf86c694b, branch)]
        for words in forms:
            with self.subTest(words=words):
                struct.pack_into(f'<{len(words)}I', data, 0x240, *words)
                self.assertEqual(callback_slot(image, 0x10000240, 4), 0x20000020)
        for idx, word in ((2, 0x5280020a), (3, 0x72a0000d), (4, 0xf86d694b),
                          (4, 0xf86c692b), (4, 0xf86c794b), (5, 0xd61f0180)):
            words = list(forms[-1])
            words[idx] = word
            struct.pack_into('<6I', data, 0x240, *words)
            with self.subTest(idx=idx, word=word), self.assertRaises(RuntimeError):
                callback_slot(image, 0x10000240, 4)
    def test_callback_overload_follows_the_verified_slot_and_preserves_argument(self):
        data = fixture_image()
        # ADRP x9; ADD x10,x9; LDR x2,[x10,#32]; BR x2.
        wrapper = (0x90080009, 0x9100012a, 0xf9401142, 0xd61f0040)
        for pos in (0x200, 0x220, 0x280):
            struct.pack_into('<4I', data, pos, *wrapper)
        struct.pack_into('<I', data, 0x208, wrapper[2] + 0x400)
        methods = HsrMethods.__new__(HsrMethods)
        methods.image = Image(data)
        methods.index = {('Input', 'GetKey'): [0x10000200, 0x10000280], ('Input', 'GetKeyInt'): [0x10000220]}
        methods.classes = {'Input': [5, 7]}
        methods.class_methods = {5: {'GetKey': [0x10000200, 0x10000280], 'GetKeyInt': [0x10000220]},
                                 7: {'GetKey': [0x10000200]}}
        rule = {'class': 'Input', 'method': 'GetKey', 'shares_callback_with': 'GetKeyInt', 'arguments': 1}
        self.assertEqual(methods.address(rule), 0x10000280)
        self.assertEqual(callback_slot(methods.image, 0x10000280, 1), 0x20000020)
        struct.pack_into('<I', data, 0x208, wrapper[2])
        with self.assertRaisesRegex(RuntimeError, 'GetKey: expected one verified match, found 2'):
            methods.address(rule)
        struct.pack_into('<2I', data, 0x288, wrapper[2] - 2, 0xd61f0000)
        with self.assertRaisesRegex(RuntimeError, 'argument register'):
            callback_slot(methods.image, 0x10000280, 1)
        self.assertEqual(methods.address(rule), 0x10000200)
        struct.pack_into('<I', data, 0x208, wrapper[2] + 0x400)
        with self.assertRaisesRegex(RuntimeError, 'GetKey: expected one verified match, found 0'):
            methods.address(rule)

    def test_managed_overload_matches_a_moving_site_and_rejects_duplicate_evidence(self):
        data = fixture_image()
        methods = HsrMethods.__new__(HsrMethods)
        methods.image = Image(data)
        methods.index = {('Module', 'Read'): [0x10000220, 0x10000240]}
        verify = {'pattern': '00013fd6c0035fd6', 'search': True}
        rules = {'Scroll': {'class': 'Module', 'method': 'Read', 'verify': verify}}
        site = bytes.fromhex(verify['pattern'])
        data[0x258:0x260] = site
        self.assertEqual(resolve_functions(methods.image, methods, rules), {'Scroll': 0x10000240})
        data[0x268:0x270] = site
        with self.assertRaisesRegex(RuntimeError, 'Scroll validation'):
            resolve_functions(methods.image, methods, rules)
        data[0x228:0x230] = site
        with self.assertRaisesRegex(RuntimeError, 'Module.Read.*found 2'):
            resolve_functions(methods.image, methods, rules)

    def test_flat_static_access_tracks_registers_and_both_load_offsets(self):
        data = fixture_image()
        # ADRP x9; ADD x10,x9; LDR x11,[x10,#32]; ADD x12,x11,#2,LSL #12; LDR x0,[x12,#24].
        chain = (0x90080009, 0x9100012a, 0xf940114b, 0x9140096c, 0xf9400d80)
        struct.pack_into('<5I', data, 0x244, *chain)
        img = Image(data)
        def offsets():
            return static_load_offsets(img.body(0x10000240), result_register=0)
        self.assertEqual(list(offsets()), [4])
        self.assertEqual(decode(img, 0x10000244, 'adrp-add-load'), 0x20000020)
        self.assertEqual(decode(img, 0x10000250, 'add-load'), 0x2018)
        struct.pack_into('<5I', data, 0x258, *chain)
        with self.assertRaisesRegex(RuntimeError, 'found 2'):
            unique(offsets(), 'field')
        struct.pack_into('<I', data, 0x250, chain[3] ^ 0x20)
        struct.pack_into('<I', data, 0x268, chain[4] | 1)
        self.assertEqual(list(offsets()), [])

    def test_indexed_static_member_and_checked_dereference(self):
        data = fixture_image()
        words = (0x90080009, 0x9100012a, 0xf940114b, 0x5280010c, 0x72a0004c, 0xf86c6968,
                 0xb4000048, 0xf9400913, 0xb4000053)
        image = Image(data)
        for index, bad in ((None, None), (4, words[4] ^ 1), (5, words[5] ^ (1 << 16)),
                           (5, words[5] ^ (1 << 12)), (6, words[6] ^ 1), (8, words[8] ^ 1)):
            with self.subTest(index=index, bad=bad):
                struct.pack_into('<9I', data, 0x240, *words)
                if index is not None:
                    struct.pack_into('<I', data, 0x240 + 4 * index, bad)
                hits = list(static_load_offsets(image.body(0x10000240), dereference=True))
                self.assertEqual(hits, [0] if index is None else [])
        self.assertEqual(decode(image, 0x1000024c, 'static-field'), 0x20008)

    @unittest.skipUnless(os.environ.get('ZZZ_FRAMEWORKS'), 'Optional original ZZZ frameworks')
    def test_native_selector_and_manager_across_archived_zzz_builds(self):
        profiles = [load_profile('com.HoYoverse.Nap-' + v) for v in ('3.3.0', '3.3.1', '3.4.0')]
        by_hash = {p['original_sha256']: p for p in profiles}
        contract = json.loads((ROOT / 'signatures/com.HoYoverse.Nap.json').read_text())
        selector = {n: r for n, r in contract['functions'].items() if n.startswith('InputSelector')}
        for path in os.environ['ZZZ_FRAMEWORKS'].split(os.pathsep):
            with self.subTest(framework=Path(path).name):
                data = Path(path).read_bytes()
                profile = by_hash[hashlib.sha256(data).hexdigest()]
                image = Image(data)
                functions = resolve_functions(image, None, selector)
                patch = next(p for p in profile['patches'] if p['name'] == 'pc-input-selector')
                self.assertEqual(image.file(functions.pop('InputSelector')), int(patch['file_offset'], 16))
                bridge = profile['bridge']
                functions['AddDevice'] = int(bridge['addresses']['AddDevice'], 16)
                for name, address in functions.items():
                    offset = unique(static_load_offsets(image.body(address), dereference=name != 'AddDevice'), name)
                    self.assertEqual(decode(image, address + offset, 'adrp-add-load'), int(bridge['addresses']['Statics'], 16))
                    if name == 'AddDevice':
                        self.assertEqual(decode(image, address + offset + 12, 'static-field'),
                                         int(bridge['fields']['StaticInputManager'], 16))

    def test_scanner_rejects_ambiguity_alignment_and_overrun(self):
        pattern = bytes.fromhex('20008052c0035fd6')
        mask = b'\xff' * len(pattern)
        data = pattern + pattern + b'x' + pattern
        self.assertEqual(list(scan(data, pattern, mask)), [0, 8])
        with self.assertRaisesRegex(RuntimeError, 'found 2'):
            unique(scan(data, pattern, mask), 'ambiguous')
        self.assertEqual(list(scan(data, pattern, mask, end=7)), [])
        with self.assertRaisesRegex(RuntimeError, 'fixed bytes'):
            list(scan(data, pattern, bytes(len(pattern))))

    def test_register_chain_must_match_and_negative_adrp_is_sign_extended(self):
        data = fixture_image()
        # ADRP x8 to the previous page, ADD x8,x8,#0x28.
        struct.pack_into('<4I', data, 0x220, 0xf0ffffe8, 0x9100a108, 0xf9400100, 0xd65f03c0)
        image = Image(data)
        self.assertEqual(decode(image, 0x10000220, 'adrp-add'), 0xffff028)
        struct.pack_into('<I', data, 0x224, 0x9100a128)  # ADD x8,x9,#0x28.
        with self.assertRaisesRegex(RuntimeError, 'register chain'):
            decode(Image(data), 0x10000220, 'adrp-add')

    def test_native_contract_decodes_slots_return_sites_and_relocated_calls(self):
        data = fixture_image()
        struct.pack_into('<4I', data, 0x220, 0x90080008, 0x91000108, 0xf9401101, 0xd61f0020)
        struct.pack_into('<3I', data, 0x240, 0xd63f0100, 0x94000000, 0xd65f03c0)
        profile = load_profile('hsr')
        profile['patches'] = [dict(name='redirect', reason='Synthetic call', file_offset='0x244',
                                   expected='00000094', replacement='00000094')]
        contract = dict(schema_version=1, id='synthetic-native', metadata='none',
                        bundle_id=profile['bundle_id'],
                        functions={'Getter': {'pattern': data[0x220:0x230].hex()},
                                   'Caller': {'pattern': data[0x240:0x24c].hex()}},
                        extract={'Slot': dict(function='Getter', pattern=data[0x220:0x230].hex(),
                                              kind='adrp-add-load', alignment=8),
                                 'Return': dict(function='Caller', pattern=data[0x240:0x248].hex(),
                                                offset=4, kind='return-pc')}, equal=[], fields={},
                        addresses={name: 'Slot' if name.endswith('Slot') else 'Return' if name.endswith('Return')
                                   else 'Caller' for name in profile['bridge']['addresses']},
                        patches={'redirect': dict(function='Caller', pattern=data[0x240:0x24c].hex(),
                                                  offset=4, expected='00000094', replacement='00000094',
                                                  call_to='Getter')})
        result = resolve_profile(data, b'', profile, contract, '4.6.0')
        self.assertEqual(result['bridge']['addresses']['KeySlot'], '0x20000020')
        self.assertEqual(result['bridge']['addresses']['UIScrollReturn'], '0x10000244')
        self.assertNotIn('ReadVector2', result['bridge']['addresses'])
        self.assertEqual(result['patches'][0]['replacement'], 'f7ffff97')
        contract['patches']['redirect']['offset'] = 0x40
        with self.assertRaisesRegex(RuntimeError, 'outside its verified function'):
            resolve_profile(data, b'', profile, contract, '4.6.0')
        contract['patches']['redirect']['offset'] = 4
        del contract['addresses']['KeySlot']
        with self.assertRaisesRegex(RuntimeError, 'No signature rule.*KeySlot'):
            resolve_profile(data, b'', profile, contract, '4.6.0')
        contract['addresses']['KeySlot'] = 'Return'
        with self.assertRaisesRegex(RuntimeError, 'outside writable data'):
            resolve_profile(data, b'', profile, contract, '4.6.0')
        contract['addresses']['KeySlot'] = 'Slot'
        invalid = dict(function='Caller', pattern='f0f0f0f0', kind='return-pc')
        contract['extract'].update(FirstMissing=invalid, SecondMissing=invalid)
        with self.assertRaises(RuntimeError) as raised:
            resolve_profile(data, b'', profile, contract, '4.6.0')
        self.assertIn('FirstMissing extraction:', str(raised.exception))
        self.assertIn('SecondMissing extraction:', str(raised.exception))
        del contract['extract']['FirstMissing'], contract['extract']['SecondMissing']
        contract['addresses']['KeySlot'] = 'Slot'
        # A return address must follow BLR.
        struct.pack_into('<I', data, 0x240, 0xd65f03c0)
        with self.assertRaisesRegex(RuntimeError, 'Expected BLR'):
            decode(Image(data), 0x10000244, 'return-pc')

    @unittest.skipUnless(os.environ.get('HSR_ORIGINAL_FRAMEWORK'), 'Optional local HSR fixture')
    def test_hsr_binary_reconstructs_regular_and_test_profiles(self):
        binary = Path(os.environ['HSR_ORIGINAL_FRAMEWORK']).read_bytes()
        contract = json.loads((ROOT / 'signatures/com.HoYoverse.hkrpgoversea.json').read_text())
        for suffix in ('', '-platform-pc-settings-test'):
            expected = load_profile('com.HoYoverse.hkrpgoversea-4.6.0' + suffix)
            result = resolve_profile(binary, b'', expected, contract, expected['version'])
            self.assertEqual(result['bridge'], expected['bridge'])
            self.assertEqual(result['patches'], expected['patches'])
            self.assertEqual(result['original_sha256'], expected['original_sha256'])

    @unittest.skipUnless(os.environ.get('HSR_47_APP'), 'Optional local HSR 4.7.0 fixture')
    def test_hsr_managed_names_reconstruct_both_47_profiles(self):
        app = Path(os.environ['HSR_47_APP'])
        contract = json.loads((ROOT / 'signatures/com.HoYoverse.hkrpgoversea.json').read_text())
        metadata = (app / 'Data/Managed/Metadata/global-metadata.dat').read_bytes()
        framework = Path(os.environ.get('HSR_47_ORIGINAL_FRAMEWORK',
                                        str(app / load_profile('hsr')['framework_binary'])))
        binary = framework.read_bytes()
        for suffix in ('', '-platform-pc-settings-test'):
            expected = load_profile('com.HoYoverse.hkrpgoversea-4.7.0' + suffix)
            result = resolve_profile(binary, metadata, expected, contract, expected['version'])
            self.assertEqual(result['bridge'], expected['bridge'])
            self.assertEqual(result['patches'], expected['patches'])
            self.assertEqual(result['original_sha256'], expected['original_sha256'])

        # Reorder independent, non-writeback stack saves as a compiler scheduler could.
        changed = bytearray(binary)
        image = Image(changed)
        helpers = resolve_functions(image, None, contract['managed']['helpers'])
        scroll = int(result['resolution']['functions']['UIScrollReturnFunction'], 16)
        for address in (helpers['strings'], helpers['types'], scroll):
            pos = image.file(address + 4, 8)
            first, second = struct.unpack_from('<II', changed, pos)
            for store in (first, second):
                self.assertEqual(store & 0x3bc003e0, 0x290003e0)  # STP at a fixed SP offset.
            struct.pack_into('<II', changed, pos, second, first)
        # Move the down/up slots along with both independently named readers.
        template = load_profile('hsr')
        expected_bridge = copy.deepcopy(template['bridge'])
        for name, other in (('KeyDownSlot', 'KeyUpSlot'), ('KeyUpSlot', 'KeyDownSlot')):
            slot = int(template['bridge']['addresses'][other], 16)
            for suffix in ('Getter', 'Crosscheck0'):
                pc = int(result['resolution']['functions'][name + suffix], 16)
                displacement = slot - decode(image, pc, 'adrp-add')
                self.assertTrue(0 <= displacement < 32768 and displacement % 8 == 0)
                pos = image.file(pc + 8, 4)
                load, = struct.unpack_from('<I', changed, pos)
                struct.pack_into('<I', changed, pos, (load & ~(4095 << 10)) | ((displacement // 8) << 10))
            expected_bridge['addresses'][name] = hex(slot)
        self.assert_simulated_update(changed, metadata, template, contract, expected_bridge)

    @unittest.skipUnless(os.environ.get('ZZZ_ORIGINAL_FRAMEWORK'), 'Optional local game fixture')
    def test_local_binary_reconstructs_both_reviewed_profiles(self):
        binary = Path(os.environ['ZZZ_ORIGINAL_FRAMEWORK']).read_bytes()
        metadata = Path(os.environ['ZZZ_METADATA']).read_bytes()
        self.assert_zzz_profiles(binary, metadata, '3.3.1',
                                 ('com.HoYoverse.Nap-3.3.1', 'com.HoYoverse.Nap-3.3.1-platform-pc-settings-test'))

    @unittest.skipUnless(os.environ.get('ZZZ_34_APP'), 'Optional local ZZZ 3.4.0 fixture')
    def test_zzz_34_reconstructs_both_profiles(self):
        app = Path(os.environ['ZZZ_34_APP'])
        framework = Path(os.environ.get('ZZZ_34_ORIGINAL_FRAMEWORK', str(app / load_profile('zzz')['framework_binary'])))
        metadata = app / 'Data/Managed/Metadata/global-metadata.dat'
        baseline = self.assert_zzz_profiles(framework.read_bytes(), metadata.read_bytes(), '3.4.0', ('zzz', 'zzz-test'))

        changed = bytearray(framework.read_bytes())
        image = Image(changed)
        expected = load_profile('zzz')
        for name, arguments in (('NativeTime', 0), ('QueueInputEvent', 1)):
            pc = int(expected['bridge']['addresses'][name], 16)
            slot = callback_slot(image, pc, arguments)
            # Address the same slot directly from its page using different scratch registers.
            pages = ((slot >> 12) - (pc >> 12)) & 0x1fffff
            adrp = 0x9000000a | ((pages & 3) << 29) | ((pages >> 2) << 5)
            load = 0xf940014b | (((slot & 4095) // 8) << 10)
            struct.pack_into('<3I', changed, image.file(pc, 12), adrp, load, 0xd61f0160)
        contract = json.loads((ROOT / 'signatures/com.HoYoverse.Nap.json').read_text())
        getter = int(baseline['resolution']['functions']['DeviceID'], 16)
        pos = image.file(getter, 4)
        load, = struct.unpack_from('<I', changed, pos)
        struct.pack_into('<I', changed, pos, load + (1 << 10))
        expected_bridge = copy.deepcopy(expected['bridge'])
        expected_bridge['fields']['DeviceID'] = hex(int(expected_bridge['fields']['DeviceID'], 16) + 4)
        update = self.assert_simulated_update(changed, metadata.read_bytes(), expected, contract, expected_bridge)
        if resolver := os.environ.get('ZZZ_NATIVE_RESOLVER'):
            self.assert_native_zzz_resolution(resolver, framework, metadata, image, baseline)
            with tempfile.TemporaryDirectory() as directory:
                fixture = Path(directory) / 'UnityFramework'
                fixture.write_bytes(changed)
                self.assert_native_zzz_resolution(resolver, fixture, metadata, image, update)
                # Move the settings filter's verified instruction sequence within its function.
                rule = contract['functions']['SettingsCategoryFilter']
                function = int(baseline['resolution']['functions']['SettingsCategoryFilter'], 16)
                pattern, mask = rule_bytes(rule)
                site = unique(scan(image.body(function), pattern, mask), 'settings filter')
                begin = image.file(function + site, len(pattern) + 4)
                end = begin + len(pattern)
                changed[begin + 4:end + 4] = changed[begin:end]
                changed[begin:begin + 4] = bytes.fromhex('1f2003d5')
                moved = update['patches'][1]
                moved['file_offset'] = hex(int(moved['file_offset'], 16) + 4)
                branch = int.from_bytes(bytes.fromhex(moved['replacement']), 'little')
                moved['replacement'] = (branch - 1).to_bytes(4, 'little').hex()
                fixture.write_bytes(changed)
                self.assert_native_zzz_resolution(resolver, fixture, metadata, image, update)
                # Break the exact selector entry contract and verify a readable failure.
                offset = int(baseline['patches'][0]['file_offset'], 16)
                changed[offset] ^= 1
                fixture.write_bytes(changed)
                failure = subprocess.run([resolver, fixture, metadata], capture_output=True, text=True)
                self.assertEqual(failure.returncode, 1)
                self.assertIn('PC input selector', failure.stderr)

    def assert_native_zzz_resolution(self, resolver, framework, metadata, image, profile):
        result = json.loads(subprocess.check_output([resolver, framework, metadata]))
        for group in ('addresses', 'fields'):
            self.assertEqual(result[group], {key: int(value, 16) for key, value in profile['bridge'][group].items()
                                             if int(value, 16)})
        self.assertEqual(result['patches'], [
            {'address': image.vm(int(edit['file_offset'], 16)), 'expected': edit['expected'],
             'replacement': edit['replacement']} for edit in profile['patches']
        ])

    def assert_simulated_update(self, changed, metadata, expected, contract, expected_bridge):
        result = resolve_profile(changed, metadata, expected, contract, '99.0')
        self.assertEqual(result['version'], '99.0')
        self.assertNotEqual(result['original_sha256'], expected['original_sha256'])
        self.assertEqual(result['original_sha256'], hashlib.sha256(changed).hexdigest())
        self.assertEqual(result['bridge'], expected_bridge)
        self.assertEqual(result['patches'], expected['patches'])
        return result

    def assert_zzz_profiles(self, binary, metadata, version, profiles):
        contract = json.loads((ROOT / 'signatures/com.HoYoverse.Nap.json').read_text())
        for profile in profiles:
            with self.subTest(profile=profile):
                expected = load_profile(profile)
                self.assertEqual(expected['version'], version)
                result = resolve_profile(binary, metadata, expected, contract, version)
                self.assertEqual(result['bridge'], expected['bridge'])
                self.assertEqual(result['patches'], expected['patches'])
                self.assertEqual(result['original_sha256'], expected['original_sha256'])
        return result
