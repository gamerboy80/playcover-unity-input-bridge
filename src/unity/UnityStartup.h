#pragma once
#define BridgeName GameProfileID " native input bridge; no key logging"

static BOOL prepareBridge(void) {
    NSBundle *bundle=[NSBundle mainBundle];
    if (![bundle.bundleIdentifier isEqualToString:@GameBundleID] ||
        ![[bundle objectForInfoDictionaryKey:@"CFBundleShortVersionString"] isEqualToString:@GameVersion]) {
        NSLog(@"NativeInputBridge: profile %@ does not match this app; disabled", @GameProfileID);
        return NO;
    }
    return YES;
}

static void startupFailed(NSString *reason) {
    NSLog(@"NativeInputBridge: %@", reason);
}

static BOOL unityImageReady(uintptr_t *slide) {
    if (*slide) return YES;
    for (uint32_t i=0;i<_dyld_image_count();i++) {
        const char *name=_dyld_get_image_name(i);
        if (name && [[NSString stringWithUTF8String:name] hasSuffix:@GameImageSuffix]) {
            *slide=(uintptr_t)_dyld_get_image_vmaddr_slide(i); return YES;
        }
    }
    return NO;
}
