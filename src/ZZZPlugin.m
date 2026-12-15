#import "ZZZPlugin.h"
#import "ZZZResolver.h"
#include <libkern/OSCacheControl.h>
#include <mach/mach.h>
#include <mach/mach_vm.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

@interface NSObject (ZZZPluginAlert)
- (void)setMessageText:(NSString *)message;
- (void)setInformativeText:(NSString *)detail;
- (void)setAlertStyle:(NSInteger)style;
- (id)addButtonWithTitle:(NSString *)title;
- (NSInteger)runModal;
@end

static ZZZResolution resolution;
static _Atomic int imageState;
static uintptr_t imageSlide;
static NSString *imageFailure;

enum { WaitingForImage, PatchingImage, ImagePatched, ImageFailed };

static NSUUID *imageUUID(const struct mach_header *header) {
    if (header->magic != MH_MAGIC_64) return nil;
    const uint8_t *pos = (const uint8_t *)header + sizeof(struct mach_header_64);
    size_t remaining = header->sizeofcmds;
    for (uint32_t i = 0; i < header->ncmds && remaining >= sizeof(struct load_command); i++) {
        const struct load_command *cmd = (const void *)pos;
        if (cmd->cmdsize < sizeof(*cmd) || cmd->cmdsize > remaining) return nil;
        if (cmd->cmd == LC_UUID && cmd->cmdsize == sizeof(struct uuid_command)) {
            return [[NSUUID alloc] initWithUUIDBytes:((const struct uuid_command *)pos)->uuid];
        }
        pos += cmd->cmdsize;
        remaining -= cmd->cmdsize;
    }
    return nil;
}

static NSString *applyPatches(uintptr_t slide, const ZZZPatch patches[2]) {
    mach_vm_address_t pages[4] = {0};
    size_t count = 0;
    for (size_t i = 0; i < 2; i++) {
        const ZZZPatch *patch = &patches[i];
        size_t length = patch->expected.length;
        uintptr_t start = slide + patch->address;
        if (!length || length > vm_page_size || length % 4 || start % 4 || patch->replacement.length != length)
            return @"The resolved UnityFramework patch has an invalid instruction range.";
        if (memcmp((const void *)start, patch->expected.bytes, length) != 0)
            return @"UnityFramework's loaded instructions differ from the verified patch sites.";
        uintptr_t first = trunc_page(start);
        uintptr_t last = trunc_page(start + length - 1);
        for (uintptr_t page = first; page <= last; page += vm_page_size) {
            size_t index = 0;
            while (index < count && pages[index] != page) index++;
            if (index == count) pages[count++] = page;
        }
    }

    size_t writable = 0;
    kern_return_t result = KERN_SUCCESS;
    for (; writable < count; writable++) {
        result = mach_vm_protect(mach_task_self(), pages[writable], vm_page_size, FALSE,
                                 VM_PROT_READ | VM_PROT_WRITE | VM_PROT_COPY);
        if (result != KERN_SUCCESS) break;
    }
    // All ranges must be writable before the first instruction changes.
    if (writable == count) {
        for (size_t i = 0; i < 2; i++) {
            const ZZZPatch *patch = &patches[i];
            void *target = (void *)(slide + patch->address);
            memcpy(target, patch->replacement.bytes, patch->replacement.length);
            sys_icache_invalidate(target, patch->replacement.length);
        }
    }
    kern_return_t restore = KERN_SUCCESS;
    for (size_t i = 0; i < writable; i++) {
        kern_return_t status = mach_vm_protect(mach_task_self(), pages[i], vm_page_size, FALSE,
                                               VM_PROT_READ | VM_PROT_EXECUTE);
        if (status != KERN_SUCCESS) restore = status;
    }
    if (restore != KERN_SUCCESS)
        return [NSString stringWithFormat:@"macOS could not restore UnityFramework's executable memory (%s).", mach_error_string(restore)];
    if (result != KERN_SUCCESS)
        return [NSString stringWithFormat:@"macOS would not let the plugin patch UnityFramework in memory (%s).", mach_error_string(result)];
    return nil;
}

static void patchLoadedImage(const struct mach_header *header, intptr_t slide) {
    if (atomic_load(&imageState) != WaitingForImage) return;
    @autoreleasepool {
        if (![imageUUID(header) isEqual:resolution.uuid]) return;
        int expected = WaitingForImage;
        if (!atomic_compare_exchange_strong(&imageState, &expected, PatchingImage)) return;
        imageFailure = applyPatches((uintptr_t)slide, resolution.patches);
        imageSlide = (uintptr_t)slide;
        atomic_store(&imageState, imageFailure ? ImageFailed : ImagePatched);
    }
}

NSString *prepareZZZPlugin(NSBundle *bundle, NSMutableDictionary<NSString *, NSNumber *> *bindings) {
    if (![bundle.executableURL.lastPathComponent isEqualToString:@"ZenlessZoneZero"])
        return @"Unexpected executable for the ZZZ app.";
    NSURL *root = bundle.bundleURL;
    if ([NSFileManager.defaultManager fileExistsAtPath:
         [root URLByAppendingPathComponent:@"Frameworks/NativeInputBridge.dylib"].path])
        return @"An installer-managed input bridge is present. Restore that patch before using the PlayCover plugin.";
    NSData *binary = [NSData dataWithContentsOfURL:
        [root URLByAppendingPathComponent:@"Frameworks/UnityFramework.framework/UnityFramework"]
        options:NSDataReadingMappedAlways error:nil];
    NSData *metadata = [NSData dataWithContentsOfURL:
        [root URLByAppendingPathComponent:@"Data/Managed/Metadata/global-metadata.dat"]
        options:NSDataReadingMappedAlways error:nil];
    NSString *failure = resolveZZZ(binary, metadata, &resolution);
    if (failure) return failure;
    [bindings addEntriesFromDictionary:resolution.addresses];
    for (NSString *field in resolution.fields)
        bindings[[@"Field" stringByAppendingString:field]] = resolution.fields[field];
    return nil;
}

NSString *installZZZPatches(void) {
    _dyld_register_func_for_add_image(patchLoadedImage);
    return zzzPluginFailure();
}

NSString *zzzPluginFailure(void) {
    return atomic_load(&imageState) == ImageFailed ? imageFailure : nil;
}

BOOL zzzPluginImageSlide(uintptr_t *slide) {
    if (atomic_load(&imageState) != ImagePatched) return NO;
    *slide = imageSlide;
    return YES;
}

void quitZZZPlugin(NSString *reason) {
    NSLog(@"ZZZ Desktop Input: %@", reason);
    id alert = [NSClassFromString(@"NSAlert") new];
    [alert setAlertStyle:2]; // NSAlertStyleCritical
    [alert setMessageText:@"ZZZ Desktop Input could not start"];
    [alert setInformativeText:[NSString stringWithFormat:@"%@\n\nThe game will close when you dismiss this alert.", reason]];
    [alert addButtonWithTitle:@"Quit Game"];
    [alert runModal];
    exit(EXIT_FAILURE);
}
