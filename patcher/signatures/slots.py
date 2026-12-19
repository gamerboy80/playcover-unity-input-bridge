"""Callback-slot and typed static-storage chain analysis for ARM64 functions."""
import struct

from ..profiles import require
from .scan import adrp_page, decode, is_adrp, signed, unique, writable_slot


def resolver_for(rule, functions, fallback=None):
    """Return the resolved address of a cached-callback rule's resolver, if it names one."""
    name = rule.get('resolver', fallback)
    if name is None:
        return None
    require(functions is not None and name in functions, f'resolver {name} was not resolved')
    return functions[name]


def callback_slot(image, address, arguments=0):
    body = image.body(address)
    require(len(body) >= 12, 'Truncated callback wrapper')
    words = [word for word, in struct.iter_unpack('<I', body[:24])]
    page = words[0]
    require(is_adrp(page), 'Expected ADRP in callback wrapper')
    slot = adrp_page(address, page)
    base = page & 31
    scratch = [base]
    at = 1
    if words[at] & 0xffc00000 == 0x91000000:
        slot = decode(image, address, 'adrp-add')
        base = words[at] & 31
        scratch.append(base)
        at += 1
    if words[at] & 0xffe00000 == 0x52800000:
        index = words[at] & 31
        require(index != base, 'Callback index clobbers the slot base')
        scratch.append(index)
        displacement = (words[at] >> 5) & 65535
        at += 1
        require(at < len(words), 'Truncated indexed callback wrapper')
        if words[at] & 0xffe00000 == 0x72a00000:
            require(words[at] & 31 == index, 'Invalid callback index register chain')
            displacement |= ((words[at] >> 5) & 65535) << 16
            at += 1
        require(at + 1 < len(words), 'Truncated indexed callback wrapper')
        load = words[at]
        require(load & 0xffe0fc00 == 0xf8606800 and (load >> 16) & 31 == index,
                'Invalid indexed callback load')
        slot += displacement
    else:
        require(at + 1 < len(words), 'Truncated callback wrapper')
        load = words[at]
        require(load & 0xffc00000 == 0xf9400000, 'Expected 64-bit callback slot load')
        slot += ((load >> 10) & 4095) * 8
    require((load >> 5) & 31 == base, 'Invalid callback load base')
    scratch.append(load & 31)
    require(all(arguments <= reg <= 17 for reg in scratch),
            'Callback wrapper clobbers a reserved or argument register')
    require(words[at + 1] == (0xd61f0000 | ((load & 31) << 5)), 'Callback wrapper does not branch to its loaded pointer')
    require(writable_slot(image, slot), 'Callback slot is misaligned or outside writable data')
    return slot


def _cached_instruction(word):
    """Decode the small ARM64 subset used by Endfield cached callback wrappers."""
    if is_adrp(word):
        return ('adrp', word & 31, word)
    if (word & 0xff800000) == 0x91000000:
        imm = (word >> 10) & 4095
        if word & (1 << 22):
            imm <<= 12
        return ('add', word & 31, (word >> 5) & 31, imm)
    if (word & 0xff800000) == 0xd1000000:
        imm = (word >> 10) & 4095
        if word & (1 << 22):
            imm <<= 12
        return ('sub', word & 31, (word >> 5) & 31, imm)
    if (word & 0xffe0ffe0) == 0xaa0003e0:
        return ('mov', word & 31, (word >> 16) & 31)
    if word >> 30 == 2 and (word >> 27) & 7 == 5 and not (word >> 26) & 1:
        mode = (word >> 23) & 7
        if mode in (1, 2, 3):
            return ('pair', 'load' if (word >> 22) & 1 else 'store', mode,
                    signed((word >> 15) & 127, 7) * 8, (word >> 5) & 31, word & 31,
                    (word >> 10) & 31)
    if (word & 0xffc00000) == 0xf9400000:
        return ('ldr', word & 31, (word >> 5) & 31, ((word >> 10) & 4095) * 8)
    if (word & 0xffc00000) == 0xf9000000:
        return ('str', word & 31, (word >> 5) & 31, ((word >> 10) & 4095) * 8)
    if (word & 0xff000000) == 0xb5000000:
        return ('cbnz', word & 31, signed((word >> 5) & 0x7ffff, 19) * 4)
    if (word & 0xfc000000) == 0x94000000:
        return ('bl', signed(word & 0x3ffffff, 26) * 4)
    if (word & 0xfffffc1f) == 0xd61f0000:
        return ('br', (word >> 5) & 31)
    if (word & 0xfc000000) == 0x14000000:
        return ('b', signed(word & 0x3ffffff, 26) * 4)
    return ('other', word)


def _cached_base(state, register):
    if register == 31:
        return ('sp', state['sp'])
    return state['regs'][register]


def _cached_address(base, offset):
    if base is None:
        raise RuntimeError('Unknown base register in cached callback wrapper')
    if base[0] == 'sp':
        return ('sp', base[1] + offset)
    if base[0] == 'addr':
        return ('mem', base[1] + offset)
    raise RuntimeError('Unsupported base register in cached callback wrapper')


def _cached_read(state, register):
    if register == 31:
        return ('zero',)
    return state['regs'][register]


def _cached_write(state, register, value):
    if register == 31:
        return
    state['regs'][register] = value


def _cached_initial_state():
    regs = [('arg', i) if i < 8 else ('initial', i) for i in range(31)]
    return {'regs': regs, 'sp': 0, 'memory': {}, 'slots': [], 'stores': [],
            'bls': [], 'guards': [], 'branch': None}


def _cached_step(image, state, instruction, pc, resolver=None):
    kind = instruction[0]
    if kind == 'adrp':
        _, rd, word = instruction
        _cached_write(state, rd, ('addr', adrp_page(pc, word)))
        return
    if kind in ('add', 'sub'):
        _, rd, rn, imm = instruction
        if kind == 'sub':
            imm = -imm
        if rn == 31:
            base = ('sp', state['sp'])
        else:
            base = state['regs'][rn]
        if base and base[0] == 'sp':
            result = ('sp', base[1] + imm)
            if rd == 31:
                state['sp'] = result[1]
            else:
                state['regs'][rd] = result
        elif base and base[0] == 'addr':
            if rd == 31:
                raise RuntimeError('SP writeback from non-stack base in cached callback wrapper')
            state['regs'][rd] = ('addr', base[1] + imm)
        else:
            if rd == 31:
                raise RuntimeError('Unknown stack update in cached callback wrapper')
            state['regs'][rd] = ('unknown',)
        return
    if kind == 'mov':
        _, rd, rm = instruction
        _cached_write(state, rd, _cached_read(state, rm))
        return
    if kind == 'pair':
        _, operation, mode, imm, rn, rt, rt2 = instruction
        base = _cached_base(state, rn)
        if mode == 3:
            effective = _cached_address(base, imm)
            writeback = effective
        elif mode == 2:
            effective = _cached_address(base, imm)
            writeback = None
        else:
            effective = _cached_address(base, 0)
            writeback = _cached_address(base, imm)
        if effective[0] == 'sp':
            first_key, second_key = effective, ('sp', effective[1] + 8)
        else:
            first_key, second_key = effective, ('mem', effective[1] + 8)
        if operation == 'store':
            state['memory'][first_key] = _cached_read(state, rt)
            state['memory'][second_key] = _cached_read(state, rt2)
        else:
            _cached_write(state, rt, state['memory'].get(first_key, ('unknown',)))
            _cached_write(state, rt2, state['memory'].get(second_key, ('unknown',)))
        if writeback is not None:
            if rn == 31:
                state['sp'] = writeback[1]
            else:
                state['regs'][rn] = writeback
        return
    if kind in ('ldr', 'str'):
        _, rt, rn, imm = instruction
        base = _cached_base(state, rn)
        key = _cached_address(base, imm)
        if kind == 'ldr':
            if key[0] == 'mem' and writable_slot(image, key[1]):
                value = ('slot', key[1])
                state['slots'].append((key[1], rt, pc))
            elif key[0] == 'sp':
                value = state['memory'].get(key, ('unknown',))
            else:
                value = ('load', key)
            _cached_write(state, rt, value)
        else:
            value = _cached_read(state, rt)
            if key[0] == 'mem':
                if not writable_slot(image, key[1]):
                    raise RuntimeError('Cached callback wrapper writes outside writable data')
                state['stores'].append((key[1], value, pc))
            else:
                state['memory'][key] = value
        return
    if kind == 'bl':
        offset = instruction[1]
        target = pc + offset
        require(target in image.function_set, 'Cached callback wrapper call is not a function entry')
        if resolver is not None:
            require(target == resolver, 'Cached callback wrapper calls an unexpected resolver')
        argument = _cached_read(state, 0)
        require(argument[0] == 'addr', 'Cached callback resolver argument is not a literal address')
        try:
            image.file(argument[1], 1)
        except RuntimeError as error:
            raise RuntimeError('Cached callback resolver argument is outside mapped data') from error
        state['bls'].append(target)
        for register in range(1, 19):
            state['regs'][register] = ('clobber',)
        state['regs'][0] = ('resolved',)
        state['regs'][30] = ('clobber', 'lr')
        return
    if kind == 'cbnz':
        state['guards'].append((instruction[1], _cached_read(state, instruction[1])))
        return
    if kind == 'br':
        state['branch'] = instruction[1]
        return
    raise RuntimeError('Unsupported instruction in cached callback wrapper')


def _cached_run(image, decoded, indices, address, resolver=None):
    state = _cached_initial_state()
    for index in indices:
        instruction = decoded[index][1]
        pc = address + index * 4
        _cached_step(image, state, instruction, pc, resolver)
        if instruction[0] == 'br':
            break
    return state


def cached_callback_slot(image, address, arguments=0, resolver=None):
    require(0 <= arguments <= 4, 'Unsupported cached callback argument count')
    body = image.body(address)
    require(len(body) >= 32 and len(body) % 4 == 0, 'Truncated cached callback wrapper')
    decoded = [(address + offset, _cached_instruction(word))
               for offset, (word,) in zip(range(0, len(body), 4), struct.iter_unpack('<I', body))]
    branches = [index for index, (_, ins) in enumerate(decoded) if ins[0] in ('b', 'cbnz', 'br')]
    require(len(branches) == 2 and branches[-1] == len(decoded) - 1 and
            decoded[-1][1][0] == 'br' and decoded[branches[0]][1][0] == 'cbnz',
            'Unexpected control flow in cached callback wrapper')
    conditional = branches[0]
    _, condition_register, displacement = decoded[conditional][1]
    target_pc = decoded[conditional][0] + displacement
    merge = (target_pc - address) // 4
    require(target_pc == address + merge * 4 and conditional + 1 < merge < len(decoded) - 1,
            'Cached callback resolver block is not a straight-line skip')
    for _, ins in decoded[conditional + 1:merge]:
        require(ins[0] not in ('b', 'cbnz', 'br'), 'Unexpected branch inside cached callback resolver block')

    taken_indices = list(range(0, conditional + 1)) + list(range(merge, len(decoded)))
    full_indices = list(range(0, len(decoded)))
    taken = _cached_run(image, decoded, taken_indices, address, resolver)
    full = _cached_run(image, decoded, full_indices, address, resolver)
    require(len(taken['slots']) == 1 and len(full['slots']) == 1 and
            taken['slots'][0][0] == full['slots'][0][0],
            'Cached callback slot load was not unique')
    slot = taken['slots'][0][0]
    require(taken['slots'][0][1:] == full['slots'][0][1:] and
            condition_register != 31 and
            taken['guards'] == [(condition_register, ('slot', slot))] and
            full['guards'] == [(condition_register, ('slot', slot))],
            'Cached callback guard does not test the loaded callback')
    require(not taken['stores'] and not taken['bls'], 'Cached callback cache-hit path resolves or writes the slot')
    require(len(full['bls']) == 1, 'Cached callback does not have one resolver call')
    require(len(full['stores']) == 1 and full['stores'][0][0] == slot and
            full['stores'][0][1] == ('resolved',),
            'Cached callback does not cache the resolver result in its slot')
    require(taken['branch'] is not None and full['branch'] is not None, 'Missing tail branch in cached callback wrapper')
    require(taken['branch'] != 31 and full['branch'] != 31 and taken['branch'] == full['branch'],
            'Cached callback tail branch differs between paths')
    require(taken['regs'][taken['branch']] == ('slot', slot),
            'Cached callback tail branch does not use the cached slot value')
    require(full['regs'][full['branch']] == ('resolved',),
            'Cached callback tail branch does not use the resolver result')
    for state in (taken, full):
        require(state['sp'] == 0, 'Cached callback wrapper does not restore the stack')
        for register in range(arguments):
            require(state['regs'][register] == ('arg', register),
                    'Cached callback wrapper does not preserve an argument register')
        for register in range(19, 31):
            require(state['regs'][register] == ('initial', register),
                    'Cached callback wrapper does not preserve a callee-saved register')
    return slot


def _clear_typed_registers(registers, register):
    for mapping in registers:
        mapping.pop(register, None)


def typed_static_chains(image, address):
    """Follow IL2CPP type-slot -> static-fields -> member load sequences."""
    body = image.body(address)
    address_register, class_register, static_register = {}, {}, {}
    chains = []
    for offset in range(0, len(body), 4):
        word, = struct.unpack_from('<I', body, offset)
        pc = address + offset
        if is_adrp(word):
            register = word & 31
            value = adrp_page(pc, word)
            _clear_typed_registers((class_register, static_register), register)
            address_register[register] = value
            continue
        if (word & 0xff800000) in (0x91000000, 0xd1000000):
            register, base = word & 31, (word >> 5) & 31
            delta = (word >> 10) & 4095
            if word & (1 << 22):
                delta <<= 12
            if word & 0xff800000 == 0xd1000000:
                delta = -delta
            if base in address_register or base in class_register or base in static_register:
                if base in address_register:
                    value = ('addr', address_register[base] + delta)
                elif base in class_register:
                    value = ('class', class_register[base])
                else:
                    value = ('static', static_register[base])
                _clear_typed_registers((class_register, static_register), register)
                if value[0] == 'addr':
                    address_register[register] = value[1]
                else:
                    address_register.pop(register, None)
                    (class_register if value[0] == 'class' else static_register)[register] = value[1]
            else:
                address_register.pop(register, None)
                _clear_typed_registers((class_register, static_register), register)
            continue
        if (word & 0xffe0ffe0) == 0xaa0003e0:
            destination, source = word & 31, (word >> 16) & 31
            address_register.pop(destination, None)
            _clear_typed_registers((class_register, static_register), destination)
            if source in address_register:
                address_register[destination] = address_register[source]
            elif source in class_register:
                class_register[destination] = class_register[source]
            elif source in static_register:
                static_register[destination] = static_register[source]
            continue
        if (word & 0xffc00000) == 0xf9400000:
            destination, base = word & 31, (word >> 5) & 31
            displacement = ((word >> 10) & 4095) * 8
            base_address = address_register.get(base)
            base_class = class_register.get(base)
            base_static = static_register.get(base)
            address_register.pop(destination, None)
            _clear_typed_registers((class_register, static_register), destination)
            slot = None if base_address is None else base_address + displacement
            if slot is not None and writable_slot(image, slot):
                class_register[destination] = slot
            elif base_class is not None:
                static_register[destination] = (base_class, displacement)
            elif base_static is not None:
                origin, static_offset = base_static
                chains.append((origin, static_offset, displacement, pc))
            continue
        if (word & 0xffc00000) == 0xb9400000:
            destination = word & 31
            address_register.pop(destination, None)
            _clear_typed_registers((class_register, static_register), destination)
            continue
        if (word & 0xffc00000) in (0x39400000, 0x79400000):
            destination = word & 31
            address_register.pop(destination, None)
            _clear_typed_registers((class_register, static_register), destination)
            continue
        if (word & 0xffc00000) in (0xb9000000, 0x39000000, 0x79000000):
            continue
        if word >> 30 == 2 and (word >> 27) & 7 == 5 and not (word >> 26) & 1:
            if (word >> 22) & 1:
                destination, destination2 = word & 31, (word >> 10) & 31
                address_register.pop(destination, None)
                address_register.pop(destination2, None)
                _clear_typed_registers((class_register, static_register), destination)
                _clear_typed_registers((class_register, static_register), destination2)
            continue
        if (word & 0xfc000000) == 0x94000000:
            for register in range(19):
                address_register.pop(register, None)
                _clear_typed_registers((class_register, static_register), register)
            address_register.pop(30, None)
            _clear_typed_registers((class_register, static_register), 30)
            continue
        if (word & 0xffe00000) == 0x52800000 or (word & 0xffe00000) == 0x72800000:
            destination = word & 31
            address_register.pop(destination, None)
            _clear_typed_registers((class_register, static_register), destination)
            continue
        if (word & 0xff000000) in (0xb4000000, 0xb5000000, 0x34000000, 0x35000000):
            continue
        if (word & 0x7f000000) in (0x36000000, 0x37000000):
            continue
        # Any unrecognized instruction could rebind registers; stop trusting provenance.
        address_register.clear()
        class_register.clear()
        static_register.clear()
    return chains


def typed_static_value(image, address, selector):
    chains = typed_static_chains(image, address)
    index = {'slot': 0, 'static': 1, 'member': 2}[selector]
    require(chains, 'Typed static access chain was not found')
    values = [chain[index] for chain in chains]
    return unique(values, 'Typed static ' + selector)

