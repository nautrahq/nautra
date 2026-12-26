// Rewrites each instruction of an ELF file's executable sections into the form the
// LFI verifier takes, and has the verifier check every result. It lays nothing out
// anew: branches keep their offsets, so this answers what each instruction becomes
// and how much longer the code gets, not yet how the pieces are joined.
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include "disarm64.h"
#include "lfiv.h"

typedef struct { unsigned char e_ident[16]; uint16_t e_type, e_machine; uint32_t e_version; uint64_t e_entry, e_phoff, e_shoff; uint32_t e_flags; uint16_t e_ehsize, e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx; } Elf64_Ehdr;
typedef struct { uint32_t sh_name, sh_type; uint64_t sh_flags, sh_addr, sh_offset, sh_size; uint32_t sh_link, sh_info; uint64_t sh_addralign, sh_entsize; } Elf64_Shdr;

enum { CTX = 25, BASE = 27, ADDR = 28, LR = 30, SP = 31 };
// A thread's block, found through the context register's one slot: its thread
// pointer, and the guest's values of the registers the verifier keeps for itself.
enum { T_POINTER = 0, HOME25 = 8, HOME27 = 16, HOME28 = 24, HOME18 = 32, HOME30 = 40 };
// With TMP_REGISTER one more register's guest value lives there, and the register itself
// is the translator's to use between instructions without saving it.
#ifdef __APPLE__
static const int kept[] = {CTX, BASE, ADDR, 18, LR};
#elif defined(TMP_REGISTER)
static const int kept[] = {CTX, BASE, ADDR, TMP_REGISTER, LR};
#else
static const int kept[] = {CTX, BASE, ADDR, LR};
#endif
// The link register is the last of them, and is counted only while link_kept is set.
static bool link_kept;
#define KEPT ((int)(sizeof kept / sizeof kept[0]) - (link_kept ? 0 : 1))
#define NOP 0xd503201f
#define UDF 0x00000000

static uint32_t out[64];
static int n;
static const char *why;
static void emit(uint32_t w) { if (n < 64) out[n++] = w; }

static uint32_t add_uxtw(int rd, int rn, int rm) { return 0x8b204000u | rm << 16 | rn << 5 | rd; }
static uint32_t add_ext(int rd, int rn, int rm, int option, int imm3) { return 0x8b200000u | rm << 16 | option << 13 | imm3 << 10 | rn << 5 | rd; }
static uint32_t add_reg(int rd, int rn, int rm) { return 0x8b000000u | rm << 16 | rn << 5 | rd; }
static uint32_t add_imm(int rd, int rn, unsigned imm) { return 0x91000000u | imm << 10 | rn << 5 | rd; }
static uint32_t sub_imm(int rd, int rn, unsigned imm) { return 0xd1000000u | imm << 10 | rn << 5 | rd; }
static void add_simm(int rd, int rn, long v) {
    unsigned long m = v < 0 ? -v : v;
    if (m >= 4096) { why = "an offset of 4096 or more"; return; }
    if (m) emit(v < 0 ? sub_imm(rd, rn, m) : add_imm(rd, rn, m));
}
static uint32_t push1(int s) { return 0xf81f0fe0u | s; }
static uint32_t pop1(int s) { return 0xf84107e0u | s; }
static uint32_t ldr_off(int rt, int rn, int off) { return 0xf9400000u | (off / 8) << 10 | rn << 5 | rt; }
static uint32_t str_off(int rt, int rn, int off) { return 0xf9000000u | (off / 8) << 10 | rn << 5 | rt; }
static uint32_t ldr_uxtw(int rt, int rm) { return 0xf8604800u | rm << 16 | BASE << 5 | rt; }
static uint32_t set_rn(uint32_t w, int r) { return (w & ~(0x1fu << 5)) | r << 5; }
static uint32_t set_rd(uint32_t w, int r) { return (w & ~0x1fu) | r; }

static bool is_mem(int t) { return t >= DA_OP_MEMUOFF && t <= DA_OP_MEMINC; }
static bool is_gp(int t) { return t == DA_OP_REGGP || t == DA_OP_REGGPINC || t == DA_OP_REGGPEXT || t == DA_OP_REGSP; }
static bool reserved(int r) { for (int i = 0; i < KEPT; i++) if (kept[i] == r) return true; return false; }

// Whether the instruction names general register r, as an operand or in an address.
static bool names(struct Da64Inst *d, int r) {
    for (int o = 0; o < 5; o++) {
        int t = d->ops[o].type;
        if ((is_gp(t) || is_mem(t)) && d->ops[o].reg == r && !(t == DA_OP_REGSP && r == 31)) return true;
        if ((t == DA_OP_MEMREG || t == DA_OP_MEMREGPOST) && d->ops[o].memreg.offreg == r) return true;
    }
    return false;
}
// The general registers the instruction names, a bit for each.
static uint32_t named(struct Da64Inst *d) {
    uint32_t m = 0;
    for (int o = 0; o < 5; o++) {
        int t = d->ops[o].type;
        if (is_gp(t) || is_mem(t)) m |= 1u << (d->ops[o].reg & 31);
        if (t == DA_OP_MEMREG || t == DA_OP_MEMREGPOST) m |= 1u << (d->ops[o].memreg.offreg & 31);
    }
    return m & 0x7fffffffu;
}
static uint32_t kept_mask(void) { uint32_t m = 0; for (int i = 0; i < KEPT; i++) m |= 1u << kept[i]; return m; }
static int scratch(struct Da64Inst *d, int not1, int not2) {
    static const int order[] = {9, 10, 11, 12, 13, 14, 15, 8, 16, 17, 7, 6};
    for (unsigned i = 0; i < sizeof order / sizeof order[0]; i++)
        if (!names(d, order[i]) && order[i] != not1 && order[i] != not2) return order[i];
    return -1;
}

// The instruction with register from replaced by to wherever a register field holds
// it, checked by decoding the result: nothing but that register may have changed.
static bool renamed(uint32_t w, int from, int to, uint32_t *res) {
    struct Da64Inst before, want, got;
    memset(&before, 0, sizeof before);
    da64_decode(w, &before);
    want = before;
    for (int o = 0; o < 5; o++) {
        int t = want.ops[o].type;
        if ((is_gp(t) || is_mem(t)) && want.ops[o].reg == from) want.ops[o].reg = to;
        if ((t == DA_OP_MEMREG || t == DA_OP_MEMREGPOST) && want.ops[o].memreg.offreg == from) want.ops[o].memreg.offreg = to;
    }
    static const int at[] = {0, 5, 10, 16};
    for (int set = 1; set < 16; set++) {
        uint32_t v = w;
        bool fits = true;
        for (int f = 0; f < 4; f++)
            if (set >> f & 1) {
                if ((w >> at[f] & 31) != (uint32_t)from) fits = false;
                v = (v & ~(0x1fu << at[f])) | (uint32_t)to << at[f];
            }
        if (!fits) continue;
        memset(&got, 0, sizeof got);
        da64_decode(v, &got);
        if (memcmp(&got, &want, sizeof got) == 0) { *res = v; return true; }
    }
    return false;
}

static char said[200];
static void say(char *msg, size_t len) { if (!said[0]) snprintf(said, sizeof said, "%s", msg); }
static struct LFIVOptions opts = {.box = LFI_BOX_FULL, .err = say};
static bool passes(uint32_t *code, int count) {
    said[0] = 0;
    return lfiv_verify_arm64((char *)code, (size_t)count * 4, 0x2000000, &opts);
}

// The stack pointer moved by an amount, with no register to spare: a store of zeros
// below it or a load from it, each moving it as it goes.
static void move_sp(long by) {
    int steps = 0;
    while (by < 0 && steps++ < 6) {
        long k = -by > 512 ? 512 : -by;
        if (k % 16) { why = "a stack pointer moved by an odd amount"; return; }
        emit(0xa9800000u | ((uint32_t)(-k / 8) & 0x7f) << 15 | 31 << 10 | 31 << 5 | 31);
        by += k;
    }
    while (by > 0 && steps++ < 6) {
        long k = by > 240 ? 240 : by;
        emit(0xf8400400u | (uint32_t)k << 12 | 31 << 5 | 31);
        by -= k;
    }
    if (by) why = "a stack pointer moved a long way";
}

static void plain(uint32_t w);

// An instruction that names registers the verifier keeps: their guest values live in
// the thread's block, are brought into registers borrowed for the instruction, and
// go back afterwards.
static int home_of(int r) { return r == CTX ? HOME25 : r == BASE ? HOME27 : r == ADDR ? HOME28 : r == LR ? HOME30 : HOME18; }

static void with_homes(uint32_t w, struct Da64Inst *d) {
    int regs[5], k = 0;
    for (int i = 0; i < KEPT; i++) if (names(d, kept[i])) regs[k++] = kept[i];
    if (k > 3) { why = "four kept registers in one instruction"; return; }
    int g = DA64_GROUP(d->mnem);
    bool test = g == DA64G_CBZ || g == DA64G_TBZ;
    bool jump = d->mnem == DA64I_BR || d->mnem == DA64I_BLR || d->mnem == DA64I_RET;
    if (d->ops[0].type == DA_OP_REGSP && d->ops[0].reg == 31 && (w & 31) == 31) {
#ifdef TMP_REGISTER
        // The stack pointer cannot be moved while borrowed registers are saved below it: the one
        // kept register's value is read into the translator's own register instead.
        uint32_t moved = w;
        if (k == 1 && (regs[0] == TMP_REGISTER || renamed(w, regs[0], TMP_REGISTER, &moved))) {
            emit(ldr_off(TMP_REGISTER, CTX, 16));
            emit(add_uxtw(ADDR, BASE, TMP_REGISTER));
            emit(ldr_off(TMP_REGISTER, ADDR, home_of(regs[0])));
            plain(moved);
            return;
        }
#endif
        why = "the stack pointer written from a kept register";
        return;
    }
#ifdef TMP_REGISTER
    // One kept register, and nothing that tests or jumps: its value is brought into the
    // translator's own register, with nothing borrowed and the stack left alone. It is put
    // back afterwards where the address register still holds the thread's block. Where the
    // instruction took that register for an address of its own, the value is put back
    // only if it cannot have changed: the kept register was part of an address, or what a
    // store stored.
    if (k == 1 && !test && !jump) {
        int h = regs[0], kept_n = n;
        uint32_t v = w;
        bool writes_back = false, in_address_only = true;
        for (int o = 0; o < 5; o++) {
            int t = d->ops[o].type;
            if (is_gp(t) && d->ops[o].reg == h) in_address_only = false;
            if (is_mem(t) && d->ops[o].reg == h && t != DA_OP_MEMUOFF && t != DA_OP_MEMSOFF && t != DA_OP_MEMREG) writes_back = true;
            if (is_mem(t) && d->ops[o].reg == 31 && t != DA_OP_MEMUOFF && t != DA_OP_MEMSOFF && t != DA_OP_MEMREG) writes_back = true;
        }
        bool store = ((w & 0x3a000000u) == 0x28000000u && !(w >> 22 & 1)) || ((w & 0x3a000000u) == 0x38000000u && !(w >> 26 & 1) && !(w >> 22 & 3));
        // The stack pointer read as a value needs the translator's register for itself.
        bool reads_stack = false;
        for (int o = 1; o < 5; o++) if (d->ops[o].type == DA_OP_REGSP && d->ops[o].reg == 31) reads_stack = true;
        if (!writes_back && !reads_stack && (h == TMP_REGISTER || renamed(w, h, TMP_REGISTER, &v))) {
            emit(ldr_off(TMP_REGISTER, CTX, 16));
            emit(add_uxtw(ADDR, BASE, TMP_REGISTER));
            emit(ldr_off(TMP_REGISTER, ADDR, home_of(h)));
            int from = n;
            plain(v);
            bool address_taken = false;
            for (int i = from; i < n; i++) if ((out[i] & 0xffe0ffffu) == add_uxtw(ADDR, BASE, 0)) address_taken = true;
            if (!why && !address_taken) { emit(str_off(TMP_REGISTER, ADDR, home_of(h))); return; }
            if (!why && (in_address_only || store)) return;
        }
        n = kept_n;
        why = 0;
    }
#endif
    // A save or a load that also moves the stack pointer is done as two: the move, and the save or load.
    long before = 0, after = 0;
    for (int o = 0; o < 5; o++) {
        int t = d->ops[o].type;
        if ((t != DA_OP_MEMSOFFPRE && t != DA_OP_MEMSOFFPOST) || d->ops[o].reg != 31) continue;
        if (t == DA_OP_MEMSOFFPRE) before = d->ops[o].simm16; else after = d->ops[o].simm16;
        if ((w & 0x3a000000u) == 0x28000000u) w = (w & ~(3u << 23) & ~(0x7fu << 15)) | 2u << 23;
        else if ((w & 0x3b200000u) == 0x38000000u) w = w & ~(3u << 10) & ~(0x1ffu << 12);
        else { why = "a kept register with a stack operand of another form"; return; }
    }
    bool reads_sp = false;
    for (int o = 1; o < 5; o++) if (d->ops[o].type == DA_OP_REGSP && d->ops[o].reg == 31) reads_sp = true;
    if (reads_sp && (w >> 5 & 31) != 31) { why = "the stack pointer read in a field that cannot be renamed"; return; }
    // far: an operand addressed from the stack pointer would be out of reach once the borrowed
    // registers are saved below it, so its address is made in one more borrowed register.
    bool far = false;
again:;
    int m = k + 1 + (reads_sp || far ? 1 : 0);
    int sc[5];
    for (int i = 0; i < m; i++) {
        sc[i] = -1;
        static const int order[] = {9, 10, 11, 12, 13, 14, 15, 8, 16, 17, 7, 6};
        for (unsigned j = 0; j < sizeof order / sizeof order[0] && sc[i] < 0; j++) {
            bool taken = names(d, order[j]);
            for (int q = 0; q < i; q++) if (sc[q] == order[j]) taken = true;
            if (!taken) sc[i] = order[j];
        }
        if (sc[i] < 0) { why = "no register to borrow"; return; }
    }
    int a = sc[0];
    uint32_t v = w;
    for (int i = 0; i < k; i++)
        if (!renamed(v, regs[i], sc[i + 1], &v)) { why = "a kept register in a field that cannot be renamed"; return; }
    int room = 16 * ((m + 1) / 2);
    // An operand addressed from the stack pointer sits further up while the borrowed registers are saved.
    struct Da64Inst e;
    memset(&e, 0, sizeof e);
    da64_decode(v, &e);
    for (int o = 0; o < 5 && !far; o++) {
        if (!is_mem(e.ops[o].type) || e.ops[o].reg != 31) continue;
        if ((v & 0x3b000000u) == 0x39000000u) {
            int size = v >> 30 & 3;
            if ((v >> 26 & 1) && (v >> 23 & 1)) size = 4;
            uint32_t imm = (v >> 10 & 0xfff) + (room >> size);
            if (imm > 0xfff || (room & ((1 << size) - 1))) { far = true; goto again; }
            v = (v & ~(0xfffu << 10)) | imm << 10;
        } else if ((v & 0x3b800000u) == 0x29000000u) {
            int scale = (v >> 26 & 1) ? 2 + (v >> 30 & 3) : 2 + (v >> 31 & 1);
            int imm = ((int)(v >> 15 & 0x7f) ^ 0x40) - 0x40;
            imm += room >> scale;
            if (imm > 63 || imm < -64) { far = true; goto again; }
            v = (v & ~(0x7fu << 15)) | ((uint32_t)imm & 0x7f) << 15;
        } else if ((v & 0x3b200c00u) == 0x38000000u) {
            int imm = ((int)(v >> 12 & 0x1ff) ^ 0x100) - 0x100;
            imm += room;
            if (imm > 255) { far = true; goto again; }
            v = (v & ~(0x1ffu << 12)) | ((uint32_t)imm & 0x1ff) << 12;
        } else { why = "a kept register with a stack operand of another form"; return; }
    }
    if (before) move_sp(before);
    // Borrow: the first pair goes down with the stack pointer, the rest above it.
    emit(0xa9800000u | ((uint32_t)(-room / 8) & 0x7f) << 15 | (uint32_t)sc[1] << 10 | 31 << 5 | a);
    for (int i = 2; i < m; i += 2) {
        if (i + 1 < m) emit(0xa9000000u | (uint32_t)(i) << 15 | (uint32_t)sc[i + 1] << 10 | 31 << 5 | sc[i]);
        else emit(str_off(sc[i], 31, 8 * i));
    }
    // The stack pointer as a value is the guest's: its low half, without the sandbox's base.
    if (reads_sp || far) { emit(0x11000000u | (uint32_t)room << 10 | 31 << 5 | (uint32_t)sc[m - 1]); v = set_rn(v, sc[m - 1]); }
    emit(ldr_off(a, CTX, 16));
    emit(add_uxtw(ADDR, BASE, a));
    for (int i = 0; i < k; i++) emit(ldr_off(sc[i + 1], ADDR, home_of(regs[i])));
#define GIVE_BACK() do { \
        for (int i = 2; i < m; i += 2) { \
            if (i + 1 < m) emit(0xa9400000u | (uint32_t)(i) << 15 | (uint32_t)sc[i + 1] << 10 | 31 << 5 | sc[i]); \
            else emit(ldr_off(sc[i], 31, 8 * i)); \
        } \
        emit(0xa8c00000u | ((uint32_t)(room / 8) & 0x7f) << 15 | (uint32_t)sc[1] << 10 | 31 << 5 | a); \
    } while (0)
    if (jump) {
        // The target is carried in the address register over the giving back of what was borrowed.
        if (k != 1) { why = "a jump through a kept register with another beside it"; return; }
        emit(add_uxtw(ADDR, BASE, sc[1]));
        GIVE_BACK();
        emit(set_rn(v, ADDR));
        return;
    }
    if (test) {
        // The test goes to a copy of the giving back that then takes the branch.
        bool tb = g == DA64G_TBZ;
        uint32_t to = tb ? (w >> 5 & 0x3fff) : (w >> 5 & 0x7ffff);
        int back = 1 + (m - 1) / 2;
        int64_t off = tb ? ((int64_t)(to ^ 0x2000) - 0x2000) : ((int64_t)(to ^ 0x40000) - 0x40000);
        uint32_t here = (uint32_t)(back + 2);
        emit(tb ? (v & ~(0x3fffu << 5)) | here << 5 : (v & ~(0x7ffffu << 5)) | here << 5);
        GIVE_BACK();
        emit(0x14000000u | (uint32_t)(back + 2));
        GIVE_BACK();
        emit(0x14000000u | ((uint32_t)off & 0x3ffffff));
        return;
    }
    plain(v);
    emit(add_uxtw(ADDR, BASE, a));
    for (int i = 0; i < k; i++) emit(str_off(sc[i + 1], ADDR, home_of(regs[i])));
    GIVE_BACK();
    if (after) move_sp(after);
}

// An instruction that names none of the kept registers.
static void plain(uint32_t w) {
    struct Da64Inst d;
    da64_decode(w, &d);
    int g = DA64_GROUP(d.mnem);
    if (d.mnem == DA64I_SVC) {
        // The system call: a call of the runtime, with the link register kept on the stack.
        emit(push1(LR)); emit(ldr_off(LR, BASE, 0)); emit(0xd63f0000u | LR << 5); emit(pop1(LR));
        return;
    }
    if ((w & 0xffffffe0u) == 0xd53bd040u) { int r = w & 31; emit(ldr_off(r, CTX, 16)); emit(ldr_uxtw(r, r)); return; }
    if ((w & 0xffffffe0u) == 0xd51bd040u) {
        int s = scratch(&d, -1, -1);
        emit(push1(s)); emit(ldr_off(s, CTX, 16)); emit(add_uxtw(ADDR, BASE, s)); emit(str_off(w & 31, ADDR, T_POINTER)); emit(pop1(s));
        return;
    }
    if (d.mnem == DA64I_SYS && (w & 0xffffffe0u) == 0xd50b7420u) { emit(add_uxtw(ADDR, BASE, w & 31)); emit(set_rd(w, ADDR)); return; }
    if (d.mnem == DA64I_SYS) { emit(NOP); return; }
    if ((w & 0xfffff01fu) == 0xd503201fu && !passes(&w, 1)) { emit(NOP); return; }

    // The stack pointer written.
    if (d.ops[0].type == DA_OP_REGSP && d.ops[0].reg == 31 && (w & 0x1f) == 31 && !is_mem(d.ops[1].type) && !is_mem(d.ops[2].type)) {
        bool imm = d.mnem == DA64I_ADD_IMM || d.mnem == DA64I_SUB_IMM;
        int rn = w >> 5 & 31;
        long by = imm ? (long)(w >> 10 & 0xfff) << ((w >> 22 & 1) ? 12 : 0) : 0;
        if (d.mnem == DA64I_SUB_IMM) by = -by;
        // Moved from where it is, it goes by stores of zeros below it or loads above it: what
        // lies under the stack pointer is nobody's. Made from another register it may land
        // among what is in use (a frame being left), so nothing may be written on the way.
        if (imm && rn == 31 && (by <= 1440 && by >= -3072) && by % 16 == 0) {
            move_sp(by);
            if (!n) emit(NOP);
            return;
        }
#ifdef TMP_REGISTER
        if (rn != 31) { emit(set_rd(w, TMP_REGISTER)); emit(add_uxtw(SP, BASE, TMP_REGISTER)); return; }
#endif
        int s = scratch(&d, -1, -1);
        if (s < 0) { why = "no register to borrow"; return; }
        emit(push1(s));
        uint32_t v = set_rd(w, s);
        bool reads_sp = (d.ops[1].type == DA_OP_REGSP && d.ops[1].reg == 31) || (d.mnem != DA64I_AND_IMM && rn == 31 && (imm || d.mnem == DA64I_ADD_EXT || d.mnem == DA64I_SUB_EXT));
        if (reads_sp) { emit(add_imm(s, 31, 16)); v = set_rn(v, s); }
        emit(v);
        emit(add_uxtw(ADDR, BASE, s));
        emit(pop1(s));
        emit(add_uxtw(SP, BASE, ADDR));
        return;
    }

#if defined(TMP_REGISTER) && !defined(SP_HOST)
    // The stack pointer read as a value: the guest's own, which is the low half of the
    // processor's (the sandbox's base is the rest), brought into the translator's register.
    {
        bool reads = false;
        for (int o = 1; o < 5; o++) if (d.ops[o].type == DA_OP_REGSP && d.ops[o].reg == 31) reads = true;
        if (reads && (w >> 5 & 31) == 31) {
            emit(0x11000000u | 31 << 5 | TMP_REGISTER);
            emit(set_rn(w, TMP_REGISTER));
            return;
        }
    }
#endif

    // A jump or call through a register.
    if ((d.mnem == DA64I_BR || d.mnem == DA64I_BLR || d.mnem == DA64I_RET) && (w >> 5 & 31) != ADDR && (w >> 5 & 31) != LR) {
        emit(add_uxtw(ADDR, BASE, w >> 5 & 31));
        emit(set_rn(w, ADDR));
        return;
    }

    // Memory.
    for (int o = 0; o < 5; o++) {
        struct Da64Op *op = &d.ops[o];
        int t = op->type, rn = op->reg;
        if (!is_mem(t)) continue;
        if (t == DA_OP_MEMUOFF || t == DA_OP_MEMSOFF) {
            if (rn == 31 || rn == ADDR) break;
            emit(add_uxtw(ADDR, BASE, rn)); emit(set_rn(w, ADDR));
            return;
        }
        if (t == DA_OP_MEMSOFFPRE || t == DA_OP_MEMSOFFPOST) {
            if (rn == 31 || rn == ADDR) break;
            emit(add_uxtw(ADDR, BASE, rn)); emit(set_rn(w, ADDR)); add_simm(rn, rn, op->simm16);
            return;
        }
        if (t == DA_OP_MEMREG) {
            int rm = w >> 16 & 31, option = w >> 13 & 7, rt = w & 31, size = w >> 30 & 3;
            bool vec = w >> 26 & 1;
            if (vec && (w >> 23 & 1)) size = 4;
            int shift = (w >> 12 & 1) ? size : 0;
            bool to_gp = !vec && (w >> 22 & 3) != 0 && !(size == 3 && (w >> 22 & 3) == 2) && rt != 31;
#ifdef TMP_REGISTER
            // The address is made in the translator's own register. Where that one already
            // stands for something in this instruction, it is made in the register being
            // loaded if that is the same one, and else in one borrowed over the stack: a
            // load that cannot finish leaves every register of the guest's as it was.
            bool own = !names(&d, TMP_REGISTER);
            int tmp = own ? TMP_REGISTER : to_gp && rt == TMP_REGISTER ? rt : scratch(&d, -1, -1);
            bool pushed = tmp != TMP_REGISTER;
#else
            // The address is made in the register being loaded, or in one borrowed over the stack.
            int tmp = to_gp ? rt : scratch(&d, -1, -1);
            bool pushed = !to_gp;
#endif
            if (tmp < 0) { why = "no register to borrow"; return; }
            if (pushed) emit(push1(tmp));
            if (rn == 31 && pushed) { emit(add_imm(tmp, 31, 16)); emit(add_ext(tmp, tmp, rm, option, shift)); }
            else emit(add_ext(tmp, rn, rm, option, shift));
            emit((w & ~(0x1fu << 5) & ~(0x1fu << 16) & ~(7u << 13) & ~(1u << 12)) | BASE << 5 | (uint32_t)tmp << 16 | 2 << 13);
            if (pushed) emit(pop1(tmp));
            return;
        }
        if (t == DA_OP_MEMINC || t == DA_OP_MEMREGPOST) {
            if (rn == 31) { why = "a vector load or store that moves the stack pointer"; return; }
            emit(add_uxtw(ADDR, BASE, rn));
            emit((w & ~(1u << 23) & ~(0x1fu << 16) & ~(0x1fu << 5)) | ADDR << 5);
            if (t == DA_OP_MEMINC) add_simm(rn, rn, op->simm16);
            else emit(add_reg(rn, rn, w >> 16 & 31));
            return;
        }
    }
    emit(w);
}

enum { SAME, LONGER, DATA, FAILED };
static int rewrite(uint32_t w) {
    struct Da64Inst d;
    n = 0;
    why = 0;
    da64_decode(w, &d);
    if (d.mnem == DA64I_UNKNOWN) { emit(UDF); return DATA; }
    uint32_t m = named(&d);
    bool any = (m & kept_mask()) != 0;
    if (any) with_homes(w, &d);
    else plain(w);
    if (why) return FAILED;
#ifdef VERIFY_BLOCKS_ONLY
    // What is translated a block at a time is verified a block at a time; here only what may
    // need something added is looked at: an instruction that names x30 or a kept register.
    if (!any && !(m >> LR & 1)) return n == 1 && out[0] == w ? SAME : LONGER;
#endif
    // Whatever left the link register changed has it made an address in the sandbox again.
    if (!passes(out, n) && strstr(said, "x30 is unguarded at end")) emit(add_uxtw(LR, BASE, LR));
    if (!passes(out, n)) { why = said; return FAILED; }
    return n == 1 && out[0] == w ? SAME : LONGER;
}

int main(int argc, char **argv) {
    int fd = open(argv[1], O_RDONLY);
    struct stat st;
    fstat(fd, &st);
    uint8_t *file = mmap(0, st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    Elf64_Ehdr *eh = (Elf64_Ehdr *)file;
    Elf64_Shdr *sh = (Elf64_Shdr *)(file + eh->e_shoff);
    uint64_t in = 0, total_out = 0, kinds[4] = {0}, by_len[65] = {0};
    struct { char text[96]; uint64_t count; char sample[96]; } reasons[64];
    int nreasons = 0;
    uint32_t *whole = malloc((size_t)st.st_size * 8);
    uint64_t whole_n = 0;
    for (int s = 0; s < eh->e_shnum; s++) {
        if (!(sh[s].sh_flags & 4) || sh[s].sh_type != 1) continue;
        uint32_t *words = (uint32_t *)(file + sh[s].sh_offset);
        for (uint64_t i = 0; i < sh[s].sh_size / 4; i++) {
            int kind = rewrite(words[i]);
            in++;
            kinds[kind]++;
            if (kind == FAILED) {
                char key[96];
                snprintf(key, sizeof key, "%s", why);
                char *colon = strstr(key, ": ");
                if (colon && strstr(colon + 2, ": ")) memmove(key, strstr(colon + 2, ": ") + 2, strlen(strstr(colon + 2, ": ") + 2) + 1);
                int r = 0;
                while (r < nreasons && strcmp(reasons[r].text, key)) r++;
                if (r == nreasons && nreasons < 64) {
                    struct Da64Inst d;
                    da64_decode(words[i], &d);
                    snprintf(reasons[r].text, sizeof reasons[r].text, "%s", key);
                    da64_format(&d, reasons[r].sample);
                    reasons[r].count = 0;
                    nreasons++;
                }
                if (r < 64) reasons[r].count++;
                whole[whole_n++] = UDF;
                total_out++;
                continue;
            }
            total_out += n;
            by_len[n]++;
            for (int k = 0; k < n; k++) whole[whole_n++] = out[k];
        }
    }
    printf("%s\n  instructions in: %llu, out: %llu, %.1f%% longer\n", argv[1], (unsigned long long)in, (unsigned long long)total_out, 100.0 * (total_out - in) / in);
    printf("  kept as they are %.2f%%, rewritten %.2f%%, data in the text %.2f%%, not yet rewritten %.3f%% (%llu)\n", 100.0 * kinds[SAME] / in, 100.0 * kinds[LONGER] / in, 100.0 * kinds[DATA] / in, 100.0 * kinds[FAILED] / in, (unsigned long long)kinds[FAILED]);
    printf("  lengths of what one instruction became:");
    for (int k = 1; k < 65; k++) if (by_len[k]) printf(" %d:%.2f%%", k, 100.0 * by_len[k] / in);
    printf("\n");
    for (int r = 0; r < nreasons; r++) printf("  not yet: %6llu  %s   e.g. %s\n", (unsigned long long)reasons[r].count, reasons[r].text, reasons[r].sample);
    said[0] = 0;
    bool all = lfiv_verify_arm64((char *)whole, whole_n * 4, 0x2000000, &opts);
    printf("  the whole of it given to the verifier at once: %s%s%s\n", all ? "accepted" : "rejected", all ? "" : ": ", all ? "" : said);
    return 0;
}
