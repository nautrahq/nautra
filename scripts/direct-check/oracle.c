// SPDX-License-Identifier: Apache-2.0
// What the LFI verifier and the decoder it reads instructions with say of one
// instruction word. The verifier's verify.c is taken in whole, so what is answered here
// is what the verifier itself computes, not a copy of its rules.
#include <stdint.h>
#include <string.h>
#include "disarm64.h"

static void text_of(const struct Da64Inst *d, char *buf) { da64_format(d, buf); }
// The verifier formats every instruction it refuses; nothing here reads that.
#define da64_format(inst, buf) ((void)(inst), (buf)[0] = 0)
#include "verify.c"

enum { T_OTHER, T_ADD_IMM, T_SUB_IMM, T_AND_IMM, T_ADD_EXT, T_SUB_EXT, T_SYS, T_MSR, T_MRS, T_BR, T_BLR, T_RET, T_RETA, T_B, T_BCOND,
       T_CBZ, T_TBZ, T_LDR_IMM, T_STR_IMM, T_LDURX };
enum { K_NONE, K_GP, K_GPINC, K_GPEXT, K_GPSP, K_UOFF, K_SOFF, K_PRE, K_POST, K_MEMREG, K_MEMREGPOST, K_MEMINC, K_OTHER };

struct sum {
    uint8_t known;   // its mnemonic is one the verifier lets through
    uint8_t tag;
    uint8_t nmod;    // which of its first two operands the verifier takes as written
    uint8_t ok;      // the verifier takes the word while x30 is guarded
    uint8_t needs;   // and refuses it while x30 is not
    uint8_t after;   // x30 afterwards: 0 as before, 1 guarded, 2 not guarded
    uint8_t kind[5], reg[5], off[5], pad[3];
    int32_t imm;     // of its first memory operand that has one
};

static int tag_of(struct Da64Inst *d) {
    switch (d->mnem) {
    case DA64I_ADD_IMM: return T_ADD_IMM;
    case DA64I_SUB_IMM: return T_SUB_IMM;
    case DA64I_AND_IMM: return T_AND_IMM;
    case DA64I_ADD_EXT: return T_ADD_EXT;
    case DA64I_SUB_EXT: return T_SUB_EXT;
    case DA64I_SYS: return T_SYS;
    case DA64I_MSR: return T_MSR;
    case DA64I_MRS: return T_MRS;
    case DA64I_BR: return T_BR;
    case DA64I_BLR: return T_BLR;
    case DA64I_RET: return T_RET;
    case DA64I_RETAA: case DA64I_RETAB: return T_RETA;
    case DA64I_LDR_IMM: return T_LDR_IMM;
    case DA64I_STR_IMM: return T_STR_IMM;
    case DA64I_LDURX: return T_LDURX;
    }
    switch (DA64_GROUP(d->mnem)) {
    case DA64G_BRANCH: return T_B;
    case DA64G_BCOND: return T_BCOND;
    case DA64G_CBZ: return T_CBZ;
    case DA64G_TBZ: return T_TBZ;
    }
    return T_OTHER;
}

void oracle_sum(uint32_t w, struct sum *s) {
    memset(s, 0, sizeof *s);
    struct LFIVOptions opts = {.box = LFI_BOX_FULL};
    struct Verifier guarded = {.opts = &opts, .x30_guarded = true}, not = {.opts = &opts, .x30_guarded = false};
    vchk(&guarded, w);
    vchk(&not, w);
    if (!guarded.failed) {
        s->ok = 1;
        s->needs = not.failed;
        s->after = guarded.x30_guarded && not.x30_guarded ? 1 : !guarded.x30_guarded ? 2 : 0;
    }
    struct Da64Inst d;
    memset(&d, 0, sizeof d);
    da64_decode(w, &d);
    if (d.mnem == DA64I_UNKNOWN || !okmnem(0, &d)) return;
    s->known = 1;
    s->tag = (uint8_t)tag_of(&d);
    s->nmod = nmod(&d);
    bool had = false;
    for (int i = 0; i < 5; i++) {
        struct Da64Op *op = &d.ops[i];
        int k = K_NONE;
        switch (op->type) {
        case DA_OP_REGGP: k = K_GP; break;
        case DA_OP_REGGPINC: k = K_GPINC; break;
        case DA_OP_REGGPEXT: k = K_GPEXT; break;
        case DA_OP_REGSP: k = K_GPSP; break;
        case DA_OP_MEMUOFF: k = K_UOFF; break;
        case DA_OP_MEMSOFF: k = K_SOFF; break;
        case DA_OP_MEMSOFFPRE: k = K_PRE; break;
        case DA_OP_MEMSOFFPOST: k = K_POST; break;
        case DA_OP_MEMREG: k = K_MEMREG; break;
        case DA_OP_MEMREGPOST: k = K_MEMREGPOST; break;
        case DA_OP_MEMINC: k = K_MEMINC; break;
        case DA_OP_REGFP: case DA_OP_REGVEC: case DA_OP_REGVTBL: case DA_OP_REGVIDX: case DA_OP_REGVTBLIDX: k = i < 2 ? K_OTHER : K_NONE; break;
        }
        s->kind[i] = (uint8_t)k;
        if (k) s->reg[i] = op->reg;
        if (k == K_MEMREG || k == K_MEMREGPOST) s->off[i] = op->memreg.offreg;
        if (!had && (k == K_UOFF || k == K_SOFF || k == K_PRE || k == K_POST || k == K_MEMINC)) {
            s->imm = k == K_UOFF ? (int32_t)op->uimm16 : (int32_t)op->simm16;
            had = true;
        }
    }
}

// The whole verifier on a run of words.
int oracle_verify(const uint32_t *words, size_t n) {
    struct LFIVOptions opts = {.box = LFI_BOX_FULL};
    return lfiv_verify_arm64((char *)words, n * 4, 0, &opts);
}

void oracle_text(uint32_t w, char *buf128) {
    struct Da64Inst d;
    memset(&d, 0, sizeof d);
    da64_decode(w, &d);
    text_of(&d, buf128);
}
