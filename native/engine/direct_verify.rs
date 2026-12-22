// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.
//!
//! The LFI verifier for arm64 (https://github.com/lfi-project/lfi-verifier,
//! src/arm64/verify.c, MIT, Copyright (c) 2025 Zachary Yedidia), written again
//! in Rust for the full sandbox, with the thread's block at 16 from the
//! context register. Code it passes keeps to the 4 GiB that x27 names: it
//! reads and writes memory only through x28, the stack pointer, x27 with a
//! 32-bit index, or a few fixed places at x27 and x25; it changes x28 and the
//! stack pointer only to x27 plus a 32-bit value; it never changes x27 or x25;
//! and it jumps through a register only through x28 or x30, with x30 made such
//! an address again after anything else was put in it.
//!
//! It is the same verifier word for word: scripts/direct-check compares
//! `step` with the original on every one of the 2^32 instruction words, and
//! the original has no state but the one bit `step` hands back.

use super::arm64::{decode, kind, tag, Inst};

const BASE: u8 = 27;
const ADDRESS: u8 = 28;
const CONTEXT: u8 = 25;
const LINK: u8 = 30;
const STACK: u8 = 31;

/// What a word leaves of x30.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum After {
    /// As it was.
    Same = 0,
    /// An address in the sandbox, or a way into the runtime.
    Guarded = 1,
    /// Anything.
    Open = 2,
}

/// Hints the verifier lets through by the word itself: nop, yield, the ones
/// that sign and check addresses, the ones that mark where a branch may land,
/// and one that counts the bytes of a scalable vector.
const HINTS: [u32; 15] = [
    0xd503201f, 0xd503203f, 0xd503219f, 0xd50321df, 0xdac1bbfe, 0xdac1bffe, 0xd50323bf, 0xd50324ff, 0xd503233f, 0xd50324df, 0xd503249f, 0xd503245f,
    0xd503241f, 0xd50320ff, 0x04e0e3e0,
];

/// `ldr xzr, [x30]`: nothing but a check that x30 is a place that can be read.
const LINK_READ: u32 = 0xf94003df;

/// `add x?, x27, w?, uxtw`, with the two registers left out.
const ADD_TO_BASE: u32 = 0x8b20_4000 | (BASE as u32) << 5;

/// The system registers that may be read and written: fpcr, fpsr, and ones
/// that say what the processor can do.
fn system_register(word: u32) -> bool {
    matches!(word >> 5 & 0xffff, 0xda20 | 0xda21 | 0xd807 | 0xc020 | 0xc021 | 0xc024 | 0xc030 | 0xc031)
}

/// Offsets from x27 at which the ways into the runtime are kept.
fn at_base(offset: i16) -> bool {
    matches!(offset, 0 | 8 | 16 | 24 | -8 | -16 | -24 | -32)
}

/// Offsets below x25 at which they may be kept too.
fn below_context(offset: i16) -> bool {
    matches!(offset, -8 | -16 | -24 | -32)
}

/// `ldur x30, [x25, #n]` for such an offset.
fn loads_entry_below_context(i: &Inst) -> bool {
    let (to, from) = (i.ops[0], i.ops[1]);
    i.tag == tag::LDUR && to.kind == kind::GP && to.reg == LINK && from.kind == kind::MEM_SOFF && from.reg == CONTEXT && below_context(i.imm as i16)
}

/// One word: none if it is refused, else whether it is refused while x30 is
/// not guarded, and what it leaves of x30.
pub(super) fn step(word: u32) -> Option<(bool, After)> {
    if HINTS.contains(&word) {
        return Some((false, After::Same));
    }
    let i = decode(word)?;
    if word == LINK_READ {
        return Some((false, After::Same));
    }
    let through = (word >> 5 & 31) as u8;
    let needs = match i.tag {
        // A call through x27 itself is how the runtime is entered.
        tag::BLR if through == BASE => false,
        tag::BR | tag::BLR | tag::RET => {
            if through != ADDRESS && through != LINK {
                return None;
            }
            true
        }
        tag::RET_SIGNED => return None,
        tag::B | tag::B_COND | tag::CBZ | tag::TBZ => true,
        _ => false,
    };
    match i.tag {
        tag::MSR | tag::MRS if !system_register(word) => return None,
        // Of the instructions for caches only the one that zeroes a line, at x28.
        tag::SYS if word >> 5 & 0xffff != 0x5ba1 || word & 31 != ADDRESS as u32 => return None,
        _ => {}
    }
    for op in i.ops {
        let offset = i.imm as i16;
        let allowed = match op.kind {
            kind::MEM_UOFF | kind::MEM_SOFF => {
                if op.reg == BASE && at_base(offset) {
                    true
                } else if op.reg == CONTEXT {
                    // The thread's block, by a whole register, and the ways into the runtime.
                    let place = if op.kind == kind::MEM_SOFF { below_context(offset) } else { i.imm == 16 };
                    place && (i.tag == tag::LDR_IMM || i.tag == tag::STR_IMM || loads_entry_below_context(&i))
                } else {
                    op.reg == STACK || op.reg == ADDRESS
                }
            }
            kind::MEM_PRE | kind::MEM_POST => op.reg == STACK || op.reg == ADDRESS,
            // x27 and a register's low half, neither shifted nor signed.
            kind::MEM_REG => op.reg == BASE && word >> 13 & 7 == 2 && word >> 12 & 1 == 0,
            kind::MEM_REG_POST | kind::MEM_INC => false,
            _ => true,
        };
        if !allowed {
            return None;
        }
    }
    let mut after = After::Same;
    let adds_to_base = i.tag == tag::ADD_EXT && word & 0xffe0_ffe0 == ADD_TO_BASE;
    for (n, op) in i.ops.iter().enumerate().take(2) {
        if i.written >> n & 1 == 0 || !kind::general(op.kind) {
            continue;
        }
        if op.reg == BASE || op.reg == CONTEXT {
            return None;
        }
        if op.reg == LINK {
            let entry = (i.tag == tag::LDR_IMM && i.ops[1].kind == kind::MEM_UOFF || i.tag == tag::LDUR && i.ops[1].kind == kind::MEM_SOFF) && i.ops[1].reg == BASE;
            let guards = adds_to_base && i.ops[0].reg == LINK || entry || loads_entry_below_context(&i);
            after = if guards { After::Guarded } else { After::Open };
        } else if op.reg == ADDRESS || op.kind == kind::GP_SP && op.reg == STACK {
            // x28 and the stack pointer are written only as x27 plus 32 bits.
            if !(adds_to_base && matches!(i.ops[0].reg, STACK | ADDRESS | LINK)) {
                return None;
            }
        }
    }
    if i.written == 3 && i.ops[0].reg == i.ops[1].reg {
        return None;
    }
    // A register that the instruction moves is not also one it reads or writes.
    if let Some(moved) = i.ops.iter().rev().find(|op| matches!(op.kind, kind::MEM_PRE | kind::MEM_POST | kind::MEM_REG_POST)) {
        if moved.reg != STACK && i.ops.iter().any(|op| op.kind == kind::GP && op.reg == moved.reg) {
            return None;
        }
    }
    Some((needs, after))
}

/// Why code is refused.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum Refused {
    /// The word at this place.
    Word(usize),
    /// Every word passes, and x30 is left holding anything.
    LinkOpen,
}

/// The code keeps to the sandbox, wherever in it it is entered and whatever
/// its registers hold then.
pub(super) fn verified(code: &[u32]) -> Result<(), Refused> {
    let mut guarded = true;
    for (at, &word) in code.iter().enumerate() {
        let (needs, after) = step(word).ok_or(Refused::Word(at))?;
        if needs && !guarded {
            return Err(Refused::Word(at));
        }
        match after {
            After::Guarded => guarded = true,
            After::Open => guarded = false,
            After::Same => {}
        }
    }
    if guarded { Ok(()) } else { Err(Refused::LinkOpen) }
}
