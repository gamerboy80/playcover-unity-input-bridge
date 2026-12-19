// Runtime implementation of the regular ZZZ contract in patcher/signatures/.
#import "ZZZResolver.h"
#include "ZZZContract.h"
#include <mach-o/loader.h>
#include <algorithm>
#include <cstring>
#include <map>
#include <stdexcept>
#include <string_view>
#include <vector>

using Bytes = std::string_view;
using Address = uint64_t;
using Offsets = std::vector<size_t>;
using Values = std::map<std::string, Address>;

static void check(bool ok, NSString *reason) {
    if (!ok) throw std::runtime_error(reason.UTF8String);
}

static Bytes view(NSData *data) {
    return {static_cast<const char *>(data.bytes), data.length};
}

static bool contains(Bytes bytes, size_t offset, size_t length) {
    return offset <= bytes.size() && length <= bytes.size() - offset;
}

template<class T> static T read(Bytes bytes, size_t offset) {
    check(contains(bytes, offset, sizeof(T)), @"Truncated data while resolving ZZZ");
    T value;
    memcpy(&value, bytes.data() + offset, sizeof(T));
    return value;
}

template<class T> static T unique(std::vector<T> values, NSString *name) {
    std::sort(values.begin(), values.end());
    values.erase(std::unique(values.begin(), values.end()), values.end());
    check(values.size() == 1, [NSString stringWithFormat:@"%@: expected one verified match, found %zu.", name, values.size()]);
    return values.front();
}

static std::string unhex(NSString *text) {
    check(text && text.length > 0 && text.length % 2 == 0, @"Invalid ZZZ signature length");
    std::string result;
    for (size_t i = 0; i < text.length; i += 2) {
        unsigned a = [text characterAtIndex:i], b = [text characterAtIndex:i + 1];
        auto digit = [](unsigned c) { return c >= 'a' ? c - 'a' + 10 : c - '0'; };
        result.push_back(static_cast<char>((digit(a) << 4) | digit(b)));
    }
    return result;
}

static Offsets findBytes(Bytes data, Bytes pattern, size_t alignment) {
    Offsets positions;
    for (size_t at = data.find(pattern); at != Bytes::npos; at = data.find(pattern, at + 1)) {
        if (at % alignment == 0) positions.push_back(at);
    }
    return positions;
}

struct Pattern {
    std::string bytes, mask;
    Pattern(NSDictionary *rule, NSString *key = @"pattern", NSString *maskKey = @"mask")
        : bytes(unhex(rule[key])), mask(rule[maskKey] ? unhex(rule[maskKey]) : std::string(bytes.size(), '\xff')) {
        check(bytes.size() == mask.size() && bytes.size() <= 4096 && bytes.size() % 4 == 0,
              @"Invalid ZZZ instruction pattern");
    }

    bool matches(Bytes data, size_t pos) const {
        if (!contains(data, pos, bytes.size())) return false;
        for (size_t i = 0; i < bytes.size(); i++) {
            if ((data[pos + i] & mask[i]) != (bytes[i] & mask[i])) return false;
        }
        return true;
    }

    Offsets scan(Bytes data) const {
        size_t best = 0, length = 0;
        for (size_t i = 0, start = 0; i < mask.size(); i++) {
            if (mask[i] != '\xff') start = i + 1;
            else if (i - start + 1 > length) {
                best = start;
                length = i - start + 1;
            }
        }
        check(length >= 2, @"ZZZ signature lacks a fixed anchor");
        Offsets matchesAt;
        for (size_t pos : findBytes(data, Bytes(bytes).substr(best, length), 1)) {
            if (pos >= best && (pos - best) % 4 == 0 && matches(data, pos - best))
                matchesAt.push_back(pos - best);
        }
        return matchesAt;
    }
};

class Image {
    struct Segment { std::string name; Address vm, size; size_t offset, stored; };
    std::vector<Segment> segments;
    std::vector<Address> functions;

public:
    Bytes data, text;
    Address textVM = 0;
    uuid_t uuid = {};

    explicit Image(Bytes binary) : data(binary) {
        auto header = read<mach_header_64>(data, 0);
        check(header.magic == MH_MAGIC_64 && header.cputype == CPU_TYPE_ARM64, @"Expected a thin ARM64 UnityFramework");
        size_t pos = sizeof(header), end = pos + header.sizeofcmds;
        check(end <= data.size(), @"Invalid UnityFramework load command table");
        Bytes starts;
        Address base = 0;
        bool foundUUID = false;
        for (uint32_t i = 0; i < header.ncmds; i++) {
            auto cmd = read<load_command>(data.substr(0, end), pos);
            check(cmd.cmdsize >= sizeof(cmd) && cmd.cmdsize % 8 == 0 && cmd.cmdsize <= end - pos,
                  @"Invalid UnityFramework load command");
            Bytes command = data.substr(pos, cmd.cmdsize);
            pos += cmd.cmdsize;
            if (cmd.cmd == LC_SEGMENT_64) {
                auto seg = read<segment_command_64>(command, 0);
                std::string name(seg.segname, strnlen(seg.segname, sizeof(seg.segname)));
                check(contains(data, seg.fileoff, seg.filesize), @"Truncated UnityFramework segment");
                segments.push_back({name, seg.vmaddr, seg.vmsize, seg.fileoff, seg.filesize});
                check(seg.nsects <= (command.size() - sizeof(seg)) / sizeof(section_64), @"Invalid UnityFramework section table");
                if (name != "__TEXT") continue;
                base = seg.vmaddr;
                for (uint32_t j = 0; j < seg.nsects; j++) {
                    auto section = read<section_64>(command, sizeof(seg) + j * sizeof(section_64));
                    if (strncmp(section.sectname, "__text", sizeof(section.sectname)) != 0) continue;
                    check(section.size && section.addr % 4 == 0 && section.addr >= base &&
                          section.offset == file(section.addr, section.size), @"Invalid UnityFramework code range");
                    textVM = section.addr;
                    text = data.substr(section.offset, section.size);
                }
            } else if (cmd.cmd == LC_FUNCTION_STARTS) {
                auto table = read<linkedit_data_command>(command, 0);
                check(contains(data, table.dataoff, table.datasize), @"Truncated function-start table");
                starts = data.substr(table.dataoff, table.datasize);
            } else if (cmd.cmd == LC_ENCRYPTION_INFO_64) {
                check(read<encryption_info_command_64>(command, 0).cryptid == 0, @"UnityFramework is encrypted");
            } else if (cmd.cmd == LC_UUID) {
                auto id = read<uuid_command>(command, 0);
                memcpy(uuid, id.uuid, sizeof(uuid));
                foundUUID = true;
            }
        }
        check(pos == end && !text.empty() && !starts.empty() && foundUUID, @"Missing UnityFramework code, UUID, or function boundaries");
        Address address = base, delta = 0;
        unsigned shift = 0;
        for (uint8_t byte : starts) {
            check(shift < 63, @"Invalid function-start delta");
            delta |= static_cast<Address>(byte & 127) << shift;
            if (byte & 128) { shift += 7; continue; }
            if (!delta) break;
            check(delta <= UINT64_MAX - address, @"Overflow in function-start table");
            address += delta;
            functions.push_back(address);
            delta = shift = 0;
        }
        check(!functions.empty(), @"Empty UnityFramework function-start table");
    }

    size_t file(Address address, size_t length) const {
        for (const auto &s : segments) {
            if (address >= s.vm && address - s.vm <= s.stored && length <= s.stored - (address - s.vm))
                return s.offset + address - s.vm;
        }
        throw std::runtime_error("Address outside the UnityFramework file-backed segments");
    }

    bool writable(Address address) const {
        return address % 8 == 0 && std::any_of(segments.begin(), segments.end(), [&](const auto &s) {
            return s.name == "__DATA" && address >= s.vm && s.size >= 8 && address - s.vm <= s.size - 8;
        });
    }

    bool code(Address address, size_t length = 4) const {
        return address >= textVM && address % 4 == 0 && contains(text, address - textVM, length);
    }

    Address owner(Address address) const {
        auto next = std::upper_bound(functions.begin(), functions.end(), address);
        return next == functions.begin() ? UINT64_MAX : *std::prev(next);
    }

    Bytes body(Address address) const {
        if (!code(address) || owner(address) != address) return {};
        auto next = std::upper_bound(functions.begin(), functions.end(), address);
        Address end = textVM + text.size();
        if (next != functions.end()) end = std::min(end, *next);
        return text.substr(address - textVM, end - address);
    }

    Offsets moduleReferences(Bytes name) const {
        std::string needle = '\0' + std::string(name) + '\0';
        Offsets refs;
        for (const auto &s : segments) {
            for (size_t at : findBytes(data.substr(s.offset, s.stored), needle, 1)) {
                Address address = s.vm + at + 1;
                uint32_t low = static_cast<uint32_t>(address);
                Bytes prefix(reinterpret_cast<const char *>(&low), sizeof(low));
                for (const auto &storage : segments) {
                    if (storage.name == "__TEXT") continue;
                    Bytes bytes = data.substr(storage.offset, storage.stored);
                    for (size_t ref : findBytes(bytes, prefix, 8)) {
                        if (contains(bytes, ref, 8) && (read<uint64_t>(bytes, ref) & 0xfffffffff) == address)
                            refs.push_back(storage.offset + ref);
                    }
                }
            }
        }
        return refs;
    }
};

class Metadata {
    Bytes data;
    size_t strings;
    struct Types {
        size_t token;
        int stride, name, space, first;
        auto operator<=>(const Types &) const = default;
    };
    struct Methods {
        size_t token;
        int stride, owner, name, count;
        auto operator<=>(const Methods &) const = default;
    } methods;
    struct Class { Bytes space, name; uint32_t first, index; };
    std::vector<Class> classes;

    Bytes name(uint32_t index) const {
        if (index == UINT32_MAX) return {};
        check(index < 32 * 1024 * 1024 && strings + index < data.size(), @"Invalid ZZZ metadata string index");
        Bytes tail = data.substr(strings + index, 4096);
        size_t end = tail.find('\0');
        check(end != Bytes::npos, @"Unterminated ZZZ metadata name");
        return tail.substr(0, end);
    }

    bool namesAt(size_t pos, size_t stride, std::initializer_list<Bytes> names) const {
        for (Bytes expected : names) {
            uint32_t index = read<uint32_t>(data, pos);
            size_t start = strings + index;
            if (index >= 32 * 1024 * 1024 || !contains(data, start - 1, expected.size() + 2) ||
                data[start - 1] != '\0' || data[start + expected.size()] != '\0' ||
                data.substr(start, expected.size()) != expected) return false;
            pos += stride;
        }
        return true;
    }

    Offsets tokens(uint32_t token, size_t alignment) const {
        return findBytes(data, Bytes(reinterpret_cast<const char *>(&token), sizeof(token)), alignment);
    }

    uint32_t word(size_t pos) const { return read<uint32_t>(data, pos); }

    std::vector<Class> readTypes(Types t, uint32_t empty) const {
        std::vector<Class> found;
        uint32_t module = word(t.token + t.name);
        size_t last = std::max({0, t.name, t.space, t.first}) + 4;
        for (uint32_t i = 0; i < 200000; i++) {
            size_t row = t.token + i * t.stride;
            if (!contains(data, row, last) || word(row) >> 24 != 2) break;
            uint32_t n = word(row + t.name), ns = word(row + t.space);
            if (word(row) == 0x02000001 && n == module && ns != empty && ns != UINT32_MAX) return {};
            found.push_back({name(ns), name(n), word(row + t.first), i});
        }
        return found;
    }

    Types detectTypes(uint32_t empty) const {
        std::vector<Types> candidates;
        for (size_t at : tokens(0x02000001, 4)) {
            for (int stride = 64; stride <= 128; stride += 4) {
                if (!contains(data, at, 3 * stride + 4) ||
                    word(at + stride) != 0x02000002 || word(at + 2 * stride) != 0x02000003) continue;
                std::vector<int> names, spaces, firsts;
                for (int col = 4 - stride; col < stride; col += 4) {
                    if (!contains(data, at + col, 2 * stride + 4)) continue;
                    size_t pos = at + col;
                    if (namesAt(pos, stride, {"<Module>", "Locale"})) names.push_back(col);
                    if (word(pos) == empty && word(pos + stride) == empty) spaces.push_back(col);
                    if (word(pos) == UINT32_MAX && word(pos + stride) == 0 &&
                        word(pos + 2 * stride) >= 1 && word(pos + 2 * stride) <= 20) firsts.push_back(col);
                }
                for (int n : names) for (int ns : spaces) for (int first : firsts) {
                    if (!n || !ns || !first || n == ns || n == first || ns == first ||
                        std::max({0, n, ns, first}) - std::min({0, n, ns, first}) >= stride) continue;
                    Types spec{at, stride, n, ns, first};
                    try {
                        if (readTypes(spec, empty).size() > 100) candidates.push_back(spec);
                    } catch (const std::runtime_error &) {}
                }
            }
        }
        return unique(std::move(candidates), @"ZZZ IL2CPP type records");
    }

    Methods detectMethods() const {
        std::vector<Methods> candidates;
        for (size_t at : tokens(0x06000001, 2)) {
            for (int stride = 24; stride <= 64; stride += 2) {
                if (!contains(data, at, 3 * stride + 4) ||
                    word(at + stride) != 0x06000002 || word(at + 2 * stride) != 0x06000003) continue;
                std::vector<int> names, owners;
                for (int col = 4 - stride; col <= stride - 4; col += 2) {
                    if (abs(col) < 4 || !contains(data, at + col, 2 * stride + 4)) continue;
                    size_t pos = at + col;
                    if (namesAt(pos, stride, {".ctor", "GetText", "GetText"})) names.push_back(col);
                    if (word(pos) == 1 && word(pos + stride) == 1 && word(pos + 2 * stride) == 1)
                        owners.push_back(col);
                }
                for (int col = 1 - stride; col < stride; col++) {
                    if (!contains(data, at + col, 2 * stride + 1)) continue;
                    size_t pos = at + col;
                    if (data[pos] != 0 || data[pos + stride] != 1 || data[pos + 2 * stride] != 2 ||
                        (col >= 0 && col < 4)) continue;
                    for (int n : names) for (int o : owners) {
                        if (abs(n - o) < 4 || (col >= n && col < n + 4) || (col >= o && col < o + 4)) continue;
                        if (std::max({4, n + 4, o + 4, col + 1}) - std::min({0, n, o, col}) <= stride)
                            candidates.push_back({at, stride, o, n, col});
                    }
                }
            }
        }
        return unique(std::move(candidates), @"ZZZ IL2CPP method records");
    }

public:
    explicit Metadata(Bytes bytes) : data(bytes) {
        strings = unique(findBytes(data, Bytes("mscorlib\0\0mscorlib.dll\0", 23), 1), @"ZZZ metadata string pool");
        Types types = detectTypes(9);
        methods = detectMethods();
        classes = readTypes(types, 9);
    }

    uint32_t token(NSDictionary *rule) const {
        Bytes space([rule[@"namespace"] UTF8String]), cls([rule[@"class"] UTF8String]), method([rule[@"method"] UTF8String]);
        int params = [rule[@"parameters"] intValue];
        std::vector<uint32_t> found;
        for (const Class &c : classes) {
            if (c.space != space || c.name != cls || c.first == UINT32_MAX) continue;
            for (size_t i = c.first; i < static_cast<size_t>(c.first) + 20000; i++) {
                size_t row = methods.token + i * methods.stride;
                if (word(row + methods.owner) != c.index) break;
                if (name(word(row + methods.name)) == method && read<uint8_t>(data, row + methods.count) == params) {
                    uint32_t token = word(row);
                    check(token >> 24 == 6, @"Invalid ZZZ method token");
                    found.push_back(token & 0xffffff);
                }
            }
        }
        return unique(std::move(found), [NSString stringWithFormat:@"%@.%@.%@", rule[@"namespace"], rule[@"class"], rule[@"method"]]);
    }
};

static int64_t signExtend(uint32_t value, unsigned bits) {
    return static_cast<int64_t>(value) - ((value >> (bits - 1)) ? (INT64_C(1) << bits) : 0);
}

static unsigned reg(uint32_t op) { return op & 31; }
static unsigned baseReg(uint32_t op) { return (op >> 5) & 31; }
static unsigned immediate12(uint32_t op) { return (op >> 10) & 4095; }
static bool isADRP(uint32_t op) { return (op & 0x9f000000) == 0x90000000; }
static bool isADD(uint32_t op) { return (op & 0xffc00000) == 0x91000000; }
static bool isLDR(uint32_t op) { return (op & 0xffc00000) == 0xf9400000; }
static bool isMOVZ(uint32_t op) { return (op & 0xffe00000) == 0x52800000; }
static bool isMOVK(uint32_t op) { return (op & 0xffe00000) == 0x72a00000; }

static Address pageAddress(Address pc, uint32_t op) {
    return (pc & ~UINT64_C(4095)) + signExtend(((op >> 5) & 0x7ffff) * 4 + ((op >> 29) & 3), 21) * 4096;
}

static Address branch(Bytes body, Address pc, size_t at, bool callOnly = false) {
    if (!contains(body, at, 4) || at % 4) return UINT64_MAX;
    uint32_t op = read<uint32_t>(body, at);
    if ((op >> 26) != 37 && (callOnly || (op >> 26) != 5)) return UINT64_MAX;
    return pc + at + 4 * signExtend(op & 0x3ffffff, 26);
}

static Address callback(const Image &image, Address pc, unsigned arguments) {
    Bytes body = image.body(pc);
    uint32_t page = read<uint32_t>(body, 0);
    auto scratch = [arguments](unsigned r) { return r >= arguments && r <= 17; };
    check(isADRP(page) && scratch(reg(page)), @"Invalid callback slot base");
    Address slot = pageAddress(pc, page);
    unsigned base = reg(page);
    size_t at = 4;
    uint32_t load = read<uint32_t>(body, at);
    if (isADD(load)) {
        check(baseReg(load) == base && scratch(reg(load)), @"Invalid callback ADD register");
        slot += immediate12(load);
        base = reg(load);
        at += 4;
        load = read<uint32_t>(body, at);
    }
    if (isMOVZ(load)) {
        unsigned index = reg(load);
        check(scratch(index) && index != base, @"Invalid callback slot index");
        slot += (load >> 5) & 65535;
        at += 4;
        load = read<uint32_t>(body, at);
        if (isMOVK(load)) {
            check(reg(load) == index, @"Invalid callback index register chain");
            slot += ((load >> 5) & 65535) << 16;
            at += 4;
            load = read<uint32_t>(body, at);
        }
        check((load & 0xffe0fc00) == 0xf8606800 && ((load >> 16) & 31) == index, @"Invalid indexed callback load");
    } else {
        check(isLDR(load), @"Expected a 64-bit callback slot load");
        slot += immediate12(load) * 8;
    }
    check(baseReg(load) == base && scratch(reg(load)) &&
          read<uint32_t>(body, at + 4) == (0xd61f0000 | (reg(load) << 5)) && image.writable(slot),
          @"Invalid callback branch or writable slot");
    return slot;
}

struct StaticLoad {
    Address slot;
    uint32_t field;
    auto operator<=>(const StaticLoad &) const = default;
};

static std::vector<StaticLoad> statics(Bytes body, Address function, NSNumber *result, bool dereference) {
    std::vector<StaticLoad> found;
    for (size_t off = 0; contains(body, off, 20); off += 4) {
        uint32_t page = read<uint32_t>(body, off), add = read<uint32_t>(body, off + 4);
        uint32_t storage = read<uint32_t>(body, off + 8), member = read<uint32_t>(body, off + 12);
        uint32_t load = read<uint32_t>(body, off + 16);
        if (!isADRP(page) || !isADD(add) || !isLDR(storage) ||
            reg(page) == 31 || reg(add) == 31 || reg(storage) == 31 ||
            reg(page) != baseReg(add) || reg(add) != baseReg(storage)) continue;
        size_t end = off + 20;
        uint32_t field;
        if ((member & 0xff800000) == 0x91000000) {
            if (!isLDR(load) || reg(member) == 31 || baseReg(member) != reg(storage) || baseReg(load) != reg(member)) continue;
            field = (immediate12(member) << ((member & (1 << 22)) ? 12 : 0)) + immediate12(load) * 8;
        } else if (isMOVZ(member) && isMOVK(load)) {
            unsigned index = reg(member);
            if (index == 31 || index == reg(storage) || reg(load) != index || !contains(body, end, 4)) continue;
            field = ((member >> 5) & 65535) | (((load >> 5) & 65535) << 16);
            load = read<uint32_t>(body, end);
            end += 4;
            if ((load & 0xffe0fc00) != 0xf8606800 || ((load >> 16) & 31) != index ||
                baseReg(load) != reg(storage)) continue;
        } else continue;
        if (reg(load) == 31 || (result && reg(load) != result.unsignedIntValue)) continue;
        if (dereference) {
            if (!contains(body, end, 12)) continue;
            uint32_t first = read<uint32_t>(body, end), pointer = read<uint32_t>(body, end + 4);
            uint32_t second = read<uint32_t>(body, end + 8);
            if ((first & 0xff00001f) != (0xb4000000 | reg(load)) || !isLDR(pointer) ||
                baseReg(pointer) != reg(load) || reg(pointer) == 31 ||
                (second & 0xff00001f) != (0xb4000000 | reg(pointer))) continue;
        }
        found.push_back({pageAddress(function + off, page) + immediate12(add) + immediate12(storage) * 8, field});
    }
    return found;
}

static bool verify(const Image &image, Address address, NSDictionary *rule) {
    if (!rule) return true;
    if ([rule[@"abi"] isEqual:@"callback"]) callback(image, address, [rule[@"arguments"] unsignedIntValue]);
    if (!rule[@"pattern"]) return true;
    Pattern pattern(rule);
    Bytes body = image.body(address);
    return [rule[@"search"] boolValue] ? pattern.scan(body).size() == 1
                                        : pattern.matches(body, [rule[@"offset"] unsignedIntegerValue]);
}

static bool selectorCandidate(const Image &image, Address address, size_t site, NSDictionary *rule) {
    Bytes body = image.body(address);
    NSMutableSet *targets = [NSMutableSet set];
    for (NSNumber *offset in rule[@"distinct_targets"]) {
        Address target = branch(body, address, site + offset.unsignedIntegerValue);
        if (target == address || image.body(target).empty() || [targets containsObject:@(target)]) return false;
        [targets addObject:@(target)];
    }
    for (NSDictionary *checkRule in rule[@"target_verify"]) {
        Address target = branch(body, address, site + [checkRule[@"at"] unsignedIntegerValue]);
        if (statics(image.body(target), target, nil, true).size() != 1) return false;
    }
    NSArray *prefixes = rule[@"call_prefixes"];
    if (!prefixes) return true;
    Address target = branch(body, address, site + [rule[@"prefix_calls_target_at"] unsignedIntegerValue]);
    for (NSDictionary *prefix in prefixes) {
        Pattern pattern(prefix);
        if (site >= pattern.bytes.size()) {
            size_t start = site - pattern.bytes.size();
            if (pattern.matches(body, start) && branch(body, address, start, true) == target) return true;
        }
    }
    return false;
}

static Values functions(const Image &image, const Metadata &metadata, NSDictionary *rules) {
    Values found;
    std::map<std::string, size_t> sites;
    NSMutableDictionary<NSString *, NSMutableDictionary *> *modules = [NSMutableDictionary dictionary];
    for (NSString *name in rules) {
        NSDictionary *rule = rules[name];
        if ([rule[@"test_only"] boolValue] || rule[@"from_function"]) continue;
        if (NSString *module = rule[@"module"]) {
            if (!modules[module]) modules[module] = [NSMutableDictionary dictionary];
            modules[module][name] = @(metadata.token(rule));
            continue;
        }
        Pattern pattern(rule);
        std::vector<std::pair<Address, size_t>> matches;
        for (size_t offset : pattern.scan(image.text)) {
            Address pc = image.textVM + offset;
            Address entry = [rule[@"function_start"] boolValue] ? image.owner(pc) : pc;
            Bytes body = image.body(entry);
            if (!body.empty() && pattern.matches(body, pc - entry) && selectorCandidate(image, entry, pc - entry, rule))
                matches.emplace_back(entry, pc - entry);
        }
        auto [entry, site] = unique(std::move(matches), name);
        found.emplace(name.UTF8String, entry);
        sites.emplace(name.UTF8String, site);
    }
    for (NSString *module in modules) {
        NSDictionary *members = modules[module];
        std::vector<Values> candidates;
        for (size_t ref : image.moduleReferences(module.UTF8String)) {
            for (int offset = -80; offset <= 80; offset += 8) {
                if (!contains(image.data, ref + offset, 8)) continue;
                Address table = read<uint64_t>(image.data, ref + offset) & 0xfffffffff;
                for (int bias : {-1, -2}) {
                    Values candidate;
                    try {
                        for (NSString *name in members) {
                            int64_t index = [members[name] longLongValue] + bias;
                            if (index < 0) break;
                            Address entry = read<uint64_t>(image.data, image.file(table + index * 8, 8)) & 0xfffffffff;
                            if (image.body(entry).empty() || !verify(image, entry, rules[name][@"registration_anchor"])) break;
                            candidate.emplace(name.UTF8String, entry);
                        }
                    } catch (const std::runtime_error &) {}
                    if (candidate.size() == members.count) candidates.push_back(std::move(candidate));
                }
            }
        }
        Values selected = unique(std::move(candidates), [module stringByAppendingString:@" native method table"]);
        found.merge(selected);
    }
    for (NSString *name in rules) {
        NSDictionary *rule = rules[name];
        if ([rule[@"test_only"] boolValue] || !rule[@"from_function"]) continue;
        const char *parent = [rule[@"from_function"] UTF8String];
        Address entry = found.at(parent);
        Address target = branch(image.body(entry), entry, sites.at(parent) + [rule[@"call_at"] unsignedIntegerValue]);
        check(!image.body(target).empty(), [name stringByAppendingString:@": invalid branch target"]);
        found.emplace(name.UTF8String, target);
    }
    for (auto &[name, address] : found) {
        NSString *label = @(name.c_str());
        NSDictionary *rule = rules[label];
        check(verify(image, address, rule[@"verify"]) &&
              (!rule[@"abi"] || verify(image, address, @{@"abi": rule[@"abi"], @"arguments": rule[@"arguments"] ?: @0})),
              [label stringByAppendingString:@": required method instructions changed"]);
    }
    return found;
}

static Values extract(const Image &image, const Values &found, NSDictionary *rules) {
    Values values;
    for (NSString *name in rules) {
        NSDictionary *rule = rules[name];
        Address pc = found.at([rule[@"function"] UTF8String]);
        Bytes body = image.body(pc);
        NSString *kind = rule[@"kind"];
        Address value;
        if ([kind isEqual:@"callback-slot"]) {
            value = callback(image, pc, [rule[@"arguments"] unsignedIntValue]);
        } else if ([rule[@"static_load"] boolValue]) {
            auto loads = statics(body, pc, rule[@"result_register"], [rule[@"static_deref"] boolValue]);
            check(loads.size() == 1, [name stringByAppendingString:@": expected one verified static load"]);
            value = [kind isEqual:@"static-field"] ? loads.front().field : loads.front().slot;
        } else {
            size_t site = unique(Pattern(rule).scan(body), name) + [rule[@"offset"] unsignedIntegerValue];
            uint32_t op = read<uint32_t>(body, site);
            if ([kind isEqual:@"pair-load"]) {
                check((op & 0xffc00000) == 0xa9400000, @"Expected a 64-bit pair load");
                value = signExtend((op >> 15) & 127, 7) * 8;
            } else {
                check([kind isEqual:@"load"] && (op & 0x3b400000) == 0x39400000, @"Expected an unsigned load");
                value = immediate12(op) << (op >> 30);
            }
        }
        check(value >= [rule[@"minimum"] unsignedLongLongValue] &&
              (!rule[@"maximum"] || value <= [rule[@"maximum"] unsignedLongLongValue]) &&
              value % [(rule[@"alignment"] ?: @1) unsignedLongLongValue] == 0,
              [name stringByAppendingString:@": implausible or misaligned value"]);
        values.emplace(name.UTF8String, value);
    }
    return values;
}

static ZZZPatch resolvePatch(const Image &image, const Values &found, NSDictionary *rule, NSString *name) {
    Address pc = found.at([rule[@"function"] UTF8String]);
    Bytes body = image.body(pc);
    Pattern location(rule), expected(rule, @"expected", @"expected_mask");
    size_t at = 0;
    if ([rule[@"entry"] boolValue]) check(location.matches(body, 0), name);
    else at = unique(location.scan(body), name);
    at += [rule[@"offset"] unsignedIntegerValue];
    check(expected.matches(body, at), [name stringByAppendingString:@": replacement ABI changed"]);
    std::string replacement = unhex(rule[@"replacement"]);
    check(replacement.size() == expected.bytes.size(), @"ZZZ patch would change instruction length");
    if (NSDictionary *destination = rule[@"branch_to"]) {
        size_t target = unique(Pattern(destination).scan(body), name);
        int64_t delta = static_cast<int64_t>(target) - static_cast<int64_t>(at + replacement.size() - 4);
        check(delta % 4 == 0 && delta >= -(INT64_C(1) << 27) && delta < (INT64_C(1) << 27),
              @"ZZZ patch branch is out of range");
        uint32_t instruction = 0x14000000 | (static_cast<uint32_t>(delta / 4) & 0x3ffffff);
        memcpy(replacement.data() + replacement.size() - 4, &instruction, 4);
    }
    return {pc + at, [NSData dataWithBytes:body.data() + at length:replacement.size()],
            [NSData dataWithBytes:replacement.data() length:replacement.size()]};
}

NSString *resolveZZZ(NSData *binary, NSData *metadata, ZZZResolution *result) {
    try {
        check(binary.length && metadata.length && metadata.length <= 512 * 1024 * 1024,
              @"UnityFramework or game metadata is missing, unreadable, or too large.");
        NSData *json = [NSData dataWithBytes:ZZZContract length:sizeof(ZZZContract) - 1];
        NSDictionary *contract = [NSJSONSerialization JSONObjectWithData:json options:0 error:nil];
        check([contract[@"schema_version"] intValue] == 1 && [contract[@"bundle_id"] isEqual:@"com.HoYoverse.Nap"],
              @"Invalid embedded ZZZ signature contract");
        Image image(view(binary));
        Metadata records(view(metadata));
        Values methods = functions(image, records, contract[@"functions"]);
        Values values = extract(image, methods, contract[@"extract"]);
        for (NSArray<NSString *> *pair in contract[@"equal"]) {
            check(values.at(pair[0].UTF8String) == values.at(pair[1].UTF8String),
                  [NSString stringWithFormat:@"%@ and %@ disagree", pair[0], pair[1]]);
        }
        NSMutableDictionary *addresses = [NSMutableDictionary dictionary], *fields = [NSMutableDictionary dictionary];
        NSDictionary *addressRules = contract[@"addresses"], *fieldRules = contract[@"fields"];
        for (NSString *name in addressRules) {
            const char *source = [addressRules[name] UTF8String];
            Address value = methods.contains(source) ? methods.at(source) : values.at(source);
            bool storage = [name isEqual:@"Statics"] || [name hasSuffix:@"Slot"];
            check(storage ? image.writable(value) : image.code(value), [name stringByAppendingString:@": outside expected segment"]);
            addresses[name] = @(value);
        }
        for (NSString *name in fieldRules) fields[name] = @(values.at([fieldRules[name] UTF8String]));
        NSDictionary *patches = contract[@"patches"];
        ZZZPatch selector = resolvePatch(image, methods, patches[@"pc-input-selector"], @"PC input selector");
        ZZZPatch category = resolvePatch(image, methods, patches[@"keyboard-settings-category"], @"Keyboard settings category");
        check(selector.address + selector.expected.length <= category.address ||
              category.address + category.expected.length <= selector.address, @"ZZZ patch sites overlap");
        *result = {addresses, fields, [[NSUUID alloc] initWithUUIDBytes:image.uuid], {selector, category}};
        return nil;
    } catch (const std::exception &error) {
        return [NSString stringWithUTF8String:error.what()] ?: @"Unknown ZZZ resolution error.";
    }
}
