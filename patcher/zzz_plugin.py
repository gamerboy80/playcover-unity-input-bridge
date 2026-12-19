"""Build the standalone ZZZ resolver contract and its dynamic Unity bindings."""
import json


def generate_bindings(constants):
    lines = []
    bindings = []
    for name, value in constants:
        if value:
            lines.append(f'static uintptr_t {name};')
            bindings.append((name, name.removeprefix('Game')))
        else:
            lines.append(f'#define {name} 0x0ULL')
    lines.append('static BOOL loadZZZBindings(NSDictionary<NSString *, NSNumber *> *resolved) {')
    for variable, key in bindings:
        lines.append(f'    if (!({variable} = resolved[@"{key}"].unsignedLongLongValue)) return NO;')
    lines.extend(['    return YES;', '}'])
    return lines


def write_contract(contract, output):
    literal = json.dumps(json.dumps(json.loads(contract.read_text()), separators=(',', ':')))
    output.with_name('ZZZContract.h').write_text(f'static const char ZZZContract[] = {literal};\n')
