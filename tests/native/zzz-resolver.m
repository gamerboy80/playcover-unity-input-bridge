#import "../../plugins/zzz/ZZZPlugin.m"
#include <assert.h>

// Keep test instructions on their own page while their execute permission is suspended.
__attribute__((naked, section("__TEXT,__zzz_test"), aligned(16384)))
static int patchTarget(void) { __asm__("mov w0, #1\nret"); }

static void checkMemoryPatch(void) {
    uint32_t original = 0x52800020, replacement = 0x52800060, ret = 0xd65f03c0;
    NSData *returnInstruction = [NSData dataWithBytes:&ret length:4];
    ZZZPatch patches[] = {
        {(uintptr_t)patchTarget, [NSData dataWithBytes:&original length:4], [NSData dataWithBytes:&replacement length:4]},
        {(uintptr_t)patchTarget + 4, [NSData dataWithBytes:&original length:4], returnInstruction},
    };
    assert(patchTarget() == 1);
    assert(applyPatches(0, patches));
    assert(patchTarget() == 1);
    patches[1].expected = returnInstruction;
    NSString *reason = applyPatches(0, patches);
    if (reason) fprintf(stderr, "%s\n", reason.UTF8String);
    assert(!reason);
    assert(patchTarget() == 3);
}

static NSString *hex(NSData *data) {
    NSMutableString *result = [NSMutableString string];
    const uint8_t *bytes = data.bytes;
    for (size_t i = 0; i < data.length; i++) [result appendFormat:@"%02x", bytes[i]];
    return result;
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        ZZZResolution result = {0};
        assert(resolveZZZ(nil, nil, &result));
        assert(resolveZZZ([NSData dataWithBytes:"bad" length:3], [NSData dataWithBytes:"bad" length:3], &result));
        if (argc == 1) {
            checkMemoryPatch();
            return 0;
        }
        assert(argc == 3);
        NSData *binary = [NSData dataWithContentsOfFile:@(argv[1]) options:NSDataReadingMappedAlways error:nil];
        NSData *metadata = [NSData dataWithContentsOfFile:@(argv[2]) options:NSDataReadingMappedAlways error:nil];
        NSString *error = resolveZZZ(binary, metadata, &result);
        if (error) {
            fprintf(stderr, "%s\n", error.UTF8String);
            return 1;
        }
        NSMutableArray *edits = [NSMutableArray array];
        for (size_t i = 0; i < 2; i++) {
            const ZZZPatch *edit = &result.patches[i];
            [edits addObject:@{@"address": @(edit->address), @"expected": hex(edit->expected), @"replacement": hex(edit->replacement)}];
        }
        NSData *json = [NSJSONSerialization dataWithJSONObject:@{@"addresses": result.addresses, @"fields": result.fields,
                                                                  @"patches": edits} options:0 error:nil];
        fwrite(json.bytes, 1, json.length, stdout);
        return 0;
    }
}
