#pragma once
#import <Foundation/Foundation.h>
#include <stdint.h>

// Resolve and apply from the loader constructor, before Unity starts.
NSString *prepareZZZPlugin(NSBundle *bundle, NSMutableDictionary<NSString *, NSNumber *> *bindings);
NSString *installZZZPatches(void);
NSString *zzzPluginFailure(void);
BOOL zzzPluginImageSlide(uintptr_t *slide);
void quitZZZPlugin(NSString *reason);
