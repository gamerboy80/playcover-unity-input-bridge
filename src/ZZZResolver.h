#pragma once
#import <Foundation/Foundation.h>
#include <stdint.h>

typedef struct {
    uint64_t address;
    NSData *__strong expected;
    NSData *__strong replacement;
} ZZZPatch;

typedef struct {
    NSDictionary<NSString *, NSNumber *> *__strong addresses;
    NSDictionary<NSString *, NSNumber *> *__strong fields;
    NSUUID *__strong uuid;
    ZZZPatch patches[2];
} ZZZResolution;

#ifdef __cplusplus
extern "C" {
#endif

NSString *resolveZZZ(NSData *binary, NSData *metadata, ZZZResolution *result);

#ifdef __cplusplus
}
#endif
