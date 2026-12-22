// SPDX-License-Identifier: Apache-2.0
#ifdef __APPLE__
#define SYM(x) _##x
#else
#define SYM(x) x
#endif
#ifndef __APPLE__
    .arch armv8.2-a
#endif
// Code a translator would write for a guest loop, in the form the LFI verifier takes,
// and the same loop as the guest itself has it. Each ends by calling the runtime.
    .text
    .p2align 2
    .globl SYM(guest_lfi), SYM(guest_lfi_end), SYM(guest_lfi2), SYM(guest_lfi2_end), SYM(guest_plain), SYM(guest_plain_end), SYM(guest_plain2), SYM(guest_plain2_end)
SYM(guest_lfi):
    mov x2, #0
1:  ldr x3, [x27, w0, uxtw]
    add x2, x2, x3
    add w0, w0, #8
    subs x1, x1, #1
    b.ne 1b
    mov x0, x2
    ldr x30, [x27]
    blr x30
SYM(guest_lfi_end):
SYM(guest_lfi2):
    mov x2, #0
1:  add x28, x27, w0, uxtw
    ldr x3, [x28]
    ldr x4, [x28, #8]
    add x2, x2, x3
    add x2, x2, x4
    str x2, [x28, #8]
    add w0, w0, #16
    subs x1, x1, #2
    b.ne 1b
    mov x0, x2
    ldr x30, [x27]
    blr x30
SYM(guest_lfi2_end):
SYM(guest_plain):
    mov x2, #0
1:  ldr x3, [x0]
    add x2, x2, x3
    add x0, x0, #8
    subs x1, x1, #1
    b.ne 1b
    mov x0, x2
    ldr x30, [x27]
    blr x30
SYM(guest_plain_end):
SYM(guest_plain2):
    mov x2, #0
1:  ldr x3, [x0]
    ldr x4, [x0, #8]
    add x2, x2, x3
    add x2, x2, x4
    str x2, [x0, #8]
    add x0, x0, #16
    subs x1, x1, #2
    b.ne 1b
    mov x0, x2
    ldr x30, [x27]
    blr x30
SYM(guest_plain2_end):

// Single cases, to see what the verifier takes and what a translator has to rewrite.
    .globl SYM(c_tls), SYM(c_svc), SYM(c_subsp), SYM(c_subsp_lfi), SYM(c_push), SYM(c_spload), SYM(c_ret), SYM(c_ret_bad), SYM(c_br), SYM(c_br_lfi), SYM(c_blr_lfi), SYM(c_x27), SYM(c_x25), SYM(c_x28), SYM(c_atomic), SYM(c_simd), SYM(c_tls_lfi), SYM(c_x18), SYM(c_end)
SYM(c_tls):       mrs x0, tpidr_el0
SYM(c_svc):       svc #0
SYM(c_subsp):     sub sp, sp, #32
SYM(c_subsp_lfi): sub x9, sp, #32
              add sp, x27, w9, uxtw
SYM(c_push):      stp x29, x30, [sp, #-16]!
              add x30, x27, w30, uxtw
SYM(c_spload):    ldr x0, [sp, #8]
SYM(c_ret):       ret
SYM(c_ret_bad):   mov x30, x1
              ret
SYM(c_br):        br x5
SYM(c_br_lfi):    add x28, x27, w5, uxtw
              br x28
SYM(c_blr_lfi):   add x28, x27, w5, uxtw
              blr x28
SYM(c_x27):       mov x27, x0
SYM(c_x25):       add x25, x25, #8
SYM(c_x28):       mov x28, x0
SYM(c_atomic):    add x28, x27, w1, uxtw
              ldxr x2, [x28]
              stxr w3, x2, [x28]
              ldaddal x4, x5, [x28]
SYM(c_simd):      add x28, x27, w1, uxtw
              ldr q0, [x28, #16]
              ld1 {v1.16b}, [x28]
SYM(c_tls_lfi):   ldr x0, [x25, #16]
SYM(c_x18):       mov x18, x0
              ldr x1, [x27, w18, uxtw]
SYM(c_end):
