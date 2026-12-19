#pragma once
#import <Foundation/Foundation.h>
#include <mach-o/loader.h>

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
