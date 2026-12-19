#pragma once
#include "ZZZPlugin.h"
#define BridgeName "ZZZ Desktop Input PlayCover plugin"

static double imageDeadline;

static BOOL prepareBridge(void) {
    NSBundle *bundle = NSBundle.mainBundle;
    if (![bundle.bundleIdentifier isEqualToString:@GameBundleID]) return NO;
    NSMutableDictionary *bindings = [NSMutableDictionary dictionary];
    NSString *failure = prepareZZZPlugin(bundle, bindings);
    if (!failure && !loadZZZBindings(bindings)) failure = @"The ZZZ input bridge mappings are incomplete.";
    if (!failure) failure = installZZZPatches();
    if (failure) {
        dispatch_async(dispatch_get_main_queue(), ^{ quitZZZPlugin(failure); });
        return NO;
    }
    imageDeadline = NSProcessInfo.processInfo.systemUptime + 15;
    return YES;
}

static void startupFailed(NSString *reason) {
    quitZZZPlugin(reason);
}

static BOOL unityImageReady(uintptr_t *slide) {
    if (zzzPluginImageSlide(slide)) return YES;
    NSString *failure = zzzPluginFailure();
    if (failure || NSProcessInfo.processInfo.systemUptime >= imageDeadline)
        quitZZZPlugin(failure ?: @"The verified UnityFramework image did not load.");
    return NO;
}
