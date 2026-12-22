// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.
//!
//! What an arm64 instruction word is, as far as running a guest on the
//! processor itself needs to know (direct.rs): which of its fields name
//! general registers, how it addresses memory, and a few kinds that the
//! translator and the verifier treat on their own. Only the instructions the
//! LFI verifier lets through are known here; any other word is none.
//!
//! The table of shapes (direct_shapes.rs) is made by scripts/direct-check from
//! the decoder the LFI verifier reads instructions with, and the same tool
//! compares what this file says of every one of the 2^32 words with what that
//! decoder says.

use std::sync::OnceLock;

#[path = "direct_shapes.rs"]
mod shapes;

/// What an operand is. The numbers are the table's.
pub(super) mod kind {
    /// Not a register, and not memory.
    pub const NONE: u8 = 0;
    /// A general register; 31 is the zero register.
    pub const GP: u8 = 1;
    /// A general register that the instruction counts up or down.
    pub const GP_INC: u8 = 2;
    /// A general register, extended or shifted.
    pub const GP_EXT: u8 = 3;
    /// The stack pointer, where an instruction's register 31 is that. `reg` is 31.
    pub const GP_SP: u8 = 4;
    /// Memory at a register (31 is the stack pointer) and an unsigned offset.
    pub const MEM_UOFF: u8 = 5;
    /// Memory at a register and a signed offset.
    pub const MEM_SOFF: u8 = 6;
    /// The same, the register moved by the offset first.
    pub const MEM_PRE: u8 = 7;
    /// The same, the register moved by the offset afterwards.
    pub const MEM_POST: u8 = 8;
    /// Memory at a register and another register.
    pub const MEM_REG: u8 = 9;
    /// Memory at a register, which another register is added to afterwards.
    pub const MEM_REG_POST: u8 = 10;
    /// Memory at a register, which moves by an amount afterwards.
    pub const MEM_INC: u8 = 11;
    /// A register that is not a general one. Only the first two operands say so.
    pub const OTHER: u8 = 12;

    pub fn general(kind: u8) -> bool {
        (GP..=GP_SP).contains(&kind)
    }

    pub fn memory(kind: u8) -> bool {
        (MEM_UOFF..=MEM_INC).contains(&kind)
    }
}

/// The kinds of instruction that are told apart. The numbers are the table's.
pub(super) mod tag {
    pub const OTHER: u8 = 0;
    pub const ADD_IMM: u8 = 1;
    pub const SUB_IMM: u8 = 2;
    pub const AND_IMM: u8 = 3;
    pub const ADD_EXT: u8 = 4;
    pub const SUB_EXT: u8 = 5;
    pub const SYS: u8 = 6;
    pub const MSR: u8 = 7;
    pub const MRS: u8 = 8;
    pub const BR: u8 = 9;
    pub const BLR: u8 = 10;
    pub const RET: u8 = 11;
    /// A return that checks a signature on the address.
    pub const RET_SIGNED: u8 = 12;
    /// b and bl.
    pub const B: u8 = 13;
    pub const B_COND: u8 = 14;
    /// cbz and cbnz.
    pub const CBZ: u8 = 15;
    /// tbz and tbnz.
    pub const TBZ: u8 = 16;
    /// A load of 64 bits at an unsigned offset.
    pub const LDR_IMM: u8 = 17;
    /// A store of 64 bits at an unsigned offset.
    pub const STR_IMM: u8 = 18;
    /// A load of 64 bits at a signed offset.
    pub const LDUR: u8 = 19;
}

/// Where a register's five bits can start in a word.
const FIELDS: [u8; 4] = [0, 5, 10, 16];

/// In the table, a general register that is the stack pointer when it is 31.
const GP_OR_SP: u8 = 13;

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub(super) struct Op {
    pub kind: u8,
    /// The register, or for memory the register it is addressed from.
    pub reg: u8,
    /// The bit the register's field starts at.
    pub at: u8,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) struct Inst {
    /// Which row of the table it is: two words of one row differ only in the
    /// registers and numbers they name.
    pub row: u16,
    pub tag: u8,
    /// Which of the first two operands the LFI verifier takes as written to:
    /// bit 0 for the first, bit 1 for the second.
    pub written: u8,
    /// Some operand is the register after the one its field names (a pair that
    /// only the first register is named of): `reg` is that register, and `at`
    /// is still where the first is named.
    pub paired: bool,
    pub ops: [Op; 5],
    /// The offset of its first memory operand that has one.
    pub imm: i32,
}

impl Inst {
    /// The register a memory operand adds to its base, at bits 16 to 20.
    pub(super) fn index(&self, word: u32) -> u8 {
        (word >> 16 & 31) as u8
    }
}

fn signed(value: u32, bits: u32) -> i32 {
    let sign = 1u32 << (bits - 1);
    ((value & ((1 << bits) - 1)) ^ sign) as i32 - sign as i32
}

fn made(word: u32, row: usize) -> Inst {
    let (_, _, operands, more) = shapes::SHAPES[row];
    let mut ops = [Op::default(); 5];
    for (i, op) in ops.iter_mut().enumerate() {
        let six = operands >> (6 * i) & 63;
        let kind = (six & 15) as u8;
        if kind != kind::NONE {
            let at = FIELDS[(six >> 4) as usize];
            let reg = (word >> at & 31) as u8;
            // The table's own kind for a register that is the stack pointer at 31.
            let kind = if kind != GP_OR_SP { kind } else if reg == 31 { kind::GP_SP } else { kind::GP };
            *op = Op { kind, reg: reg + (more >> (17 + i) & 1) as u8, at };
        }
    }
    let by = more >> 10 & 127;
    let imm = match more >> 7 & 7 {
        1 => signed(word >> 12, 9),
        2 => signed(word >> 15, 7) << by,
        3 => ((word >> 10 & 0xfff) << by) as i32,
        4 => by as i32,
        _ => 0,
    };
    Inst { row: row as u16, tag: (more & 31) as u8, written: (more >> 5 & 3) as u8, paired: more >> 17 & 31 != 0, ops, imm }
}

/// The rows a word whose top eleven bits are these can be, in the table's order.
fn rows_for(top: usize) -> Box<[u16]> {
    let bits = (top as u32) << 21;
    let all = shapes::SHAPES.iter().enumerate();
    all.filter(|(_, row)| (row.1 ^ bits) & row.0 & 0xffe0_0000 == 0).map(|(at, _)| at as u16).collect()
}

/// What the word is, or none: not an instruction, or not one the LFI verifier
/// lets through.
pub(super) fn decode(word: u32) -> Option<Inst> {
    static ROWS: [OnceLock<Box<[u16]>>; 2048] = [const { OnceLock::new() }; 2048];
    let top = (word >> 21) as usize;
    let rows = ROWS[top].get_or_init(|| rows_for(top));
    let row = rows.iter().find(|&&row| word & shapes::SHAPES[row as usize].0 == shapes::SHAPES[row as usize].1)?;
    Some(made(word, *row as usize))
}
