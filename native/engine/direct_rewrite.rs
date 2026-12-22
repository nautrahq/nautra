// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.
//!
//! One instruction of a guest's, made into the form the LFI verifier takes
//! (direct_verify.rs): a few instructions that do the same and keep to the
//! sandbox. Memory is reached through x28, which is first made x27 plus the
//! low half of the guest's address; the stack pointer is moved only by loads
//! and stores that move it, or made x27 plus a low half; and the registers
//! the verifier keeps for itself (x25, x27, x28, and x30 while its guest
//! value is data) hold nothing of the guest's: their guest values live in the
//! thread's block, and are brought into borrowed registers for the one
//! instruction that names them.
//!
//! x13 is the translator's own between instructions, so its guest value
//! lives in the thread's block too. The block is found through the one slot
//! the verifier lets x25 name, `[x25, #16]`, which holds the block's place in
//! the sandbox.
//!
//! scripts/direct-check compares what this file makes of every instruction
//! word with what the C it was written from makes of it.

use super::arm64::{decode, kind, tag, Inst};
use super::verify::{verified, Refused};

pub(super) const CONTEXT: u32 = 25;
pub(super) const BASE: u32 = 27;
pub(super) const ADDRESS: u32 = 28;
pub(super) const LINK: u32 = 30;
pub(super) const STACK: u32 = 31;
/// The translator's own register.
pub(super) const OWN: u32 = 13;

/// Where things are in a thread's block: its thread pointer, and the guest's
/// values of the registers that hold nothing of the guest's.
pub(super) const THREAD_POINTER: u32 = 0;
const HOME_25: u32 = 8;
const HOME_27: u32 = 16;
const HOME_28: u32 = 24;
const HOME_OWN: u32 = 32;
pub(super) const HOME_LINK: u32 = 40;

pub(super) const NOP: u32 = 0xd503_201f;

/// Where the guest's value of a register that has none of its own is kept.
pub(super) fn home_of(reg: u32) -> u32 {
    match reg {
        CONTEXT => HOME_25,
        BASE => HOME_27,
        ADDRESS => HOME_28,
        LINK => HOME_LINK,
        _ => HOME_OWN,
    }
}

/// The registers whose guest values are in the thread's block. x30 is one of
/// them only while its guest value is data (`link`).
fn kept(link: bool) -> &'static [u32] {
    if link { &[CONTEXT, BASE, ADDRESS, OWN, LINK] } else { &[CONTEXT, BASE, ADDRESS, OWN] }
}

pub(super) fn kept_mask(link: bool) -> u32 {
    kept(link).iter().fold(0, |mask, reg| mask | 1 << reg)
}

pub(super) fn add_uxtw(rd: u32, rn: u32, rm: u32) -> u32 {
    0x8b20_4000 | rm << 16 | rn << 5 | rd
}

fn add_ext(rd: u32, rn: u32, rm: u32, option: u32, by: u32) -> u32 {
    0x8b20_0000 | rm << 16 | option << 13 | by << 10 | rn << 5 | rd
}

fn add_reg(rd: u32, rn: u32, rm: u32) -> u32 {
    0x8b00_0000 | rm << 16 | rn << 5 | rd
}

fn add_imm(rd: u32, rn: u32, imm: u32) -> u32 {
    0x9100_0000 | imm << 10 | rn << 5 | rd
}

fn sub_imm(rd: u32, rn: u32, imm: u32) -> u32 {
    0xd100_0000 | imm << 10 | rn << 5 | rd
}

/// `str x?, [sp, #-16]!`
pub(super) fn push(reg: u32) -> u32 {
    0xf81f_0fe0 | reg
}

/// `ldr x?, [sp], #16`
pub(super) fn pop(reg: u32) -> u32 {
    0xf841_07e0 | reg
}

pub(super) fn ldr_off(rt: u32, rn: u32, off: u32) -> u32 {
    0xf940_0000 | (off / 8) << 10 | rn << 5 | rt
}

pub(super) fn str_off(rt: u32, rn: u32, off: u32) -> u32 {
    0xf900_0000 | (off / 8) << 10 | rn << 5 | rt
}

/// `ldr x?, [x27, w?, uxtw]`
fn ldr_uxtw(rt: u32, rm: u32) -> u32 {
    0xf860_4800 | rm << 16 | BASE << 5 | rt
}

fn set_rn(word: u32, reg: u32) -> u32 {
    word & !(0x1f << 5) | reg << 5
}

fn set_rd(word: u32, reg: u32) -> u32 {
    word & !0x1f | reg
}

/// Whether the instruction names a general register, as an operand or in an
/// address. The stack pointer is not register 31.
fn names(i: &Inst, word: u32, reg: u32) -> bool {
    i.ops.iter().any(|op| {
        let general = kind::general(op.kind) && !(op.kind == kind::GP_SP && reg == STACK);
        (general || kind::memory(op.kind)) && op.reg as u32 == reg || matches!(op.kind, kind::MEM_REG | kind::MEM_REG_POST) && i.index(word) as u32 == reg
    })
}

/// The general registers the instruction names, a bit for each but 31.
pub(super) fn named(i: &Inst, word: u32) -> u32 {
    let mut mask = 0u32;
    for op in i.ops {
        if kind::general(op.kind) || kind::memory(op.kind) {
            mask |= 1 << op.reg;
        }
        if matches!(op.kind, kind::MEM_REG | kind::MEM_REG_POST) {
            mask |= 1 << i.index(word);
        }
    }
    mask & 0x7fff_ffff
}

/// A register the instruction does not name, to borrow.
fn scratch(i: &Inst, word: u32) -> Option<u32> {
    [9, 10, 11, 12, 13, 14, 15, 8, 16, 17, 7, 6].into_iter().find(|&reg| !names(i, word, reg))
}

/// The instruction with one register replaced by another wherever it names
/// it, or none where that is not the same instruction of another register:
/// the register is one of a pair that only the first is named of, or it is
/// in a field in which some numbers mean something else.
pub(super) fn renamed(word: u32, from: u32, to: u32) -> Option<u32> {
    let i = decode(word)?;
    let mut made = word;
    let mut any = false;
    for (n, op) in i.ops.iter().enumerate() {
        if (kind::general(op.kind) || kind::memory(op.kind)) && op.reg as u32 == from {
            // One of a pair: the other operand that the same field names.
            if i.ops.iter().enumerate().any(|(m, other)| m != n && other.kind != kind::NONE && other.at == op.at && other.reg != op.reg) {
                return None;
            }
            made = made & !(0x1f << op.at) | to << op.at;
            any = true;
        }
        if matches!(op.kind, kind::MEM_REG | kind::MEM_REG_POST) && i.index(word) as u32 == from {
            made = made & !(0x1f << 16) | to << 16;
            any = true;
        }
    }
    if !any {
        return None;
    }
    let after = decode(made)?;
    let same = after.tag == i.tag && after.written == i.written && after.paired == i.paired && after.imm == i.imm;
    let follows = i.ops.iter().zip(after.ops.iter()).all(|(was, is)| is.kind == was.kind && is.at == was.at && is.reg as u32 == if was.reg as u32 == from && was.kind != kind::NONE && was.kind != kind::OTHER { to } else { was.reg as u32 });
    (same && follows).then_some(made)
}

/// What became of an instruction.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum Rewritten {
    /// The instruction itself is in the form.
    Same,
    /// Other instructions stand for it.
    Other,
    /// Not an instruction the verifier lets through in any form.
    Unknown,
    /// One that is, and that this cannot bring into the form.
    Failed(&'static str),
}

struct Maker<'a> {
    out: &'a mut Vec<u32>,
    /// Where this instruction's words begin in `out`.
    from: usize,
    link: bool,
    why: Option<&'static str>,
}

impl Maker<'_> {
    fn emit(&mut self, word: u32) {
        self.out.push(word);
    }

    fn fail(&mut self, why: &'static str) {
        self.why.get_or_insert(why);
    }

    /// A register moved by an amount that fits one instruction.
    fn add_signed(&mut self, rd: u32, rn: u32, by: i32) {
        let size = by.unsigned_abs();
        if size >= 4096 {
            return self.fail("an offset of 4096 or more");
        }
        if size != 0 {
            self.emit(if by < 0 { sub_imm(rd, rn, size) } else { add_imm(rd, rn, size) });
        }
    }

    /// The stack pointer moved by an amount, with no register to spare: stores
    /// of zeros below it or loads from it, each moving it as it goes.
    fn move_sp(&mut self, mut by: i32) {
        let mut steps = 0;
        while by < 0 && steps < 6 {
            steps += 1;
            let k = (-by).min(512);
            if k % 16 != 0 {
                return self.fail("a stack pointer moved by an odd amount");
            }
            self.emit(0xa980_0000 | ((-k / 8) as u32 & 0x7f) << 15 | 31 << 10 | 31 << 5 | 31);
            by += k;
        }
        while by > 0 && steps < 6 {
            steps += 1;
            let k = by.min(240);
            self.emit(0xf840_0400 | (k as u32) << 12 | 31 << 5 | 31);
            by -= k;
        }
        if by != 0 {
            self.fail("a stack pointer moved a long way");
        }
    }

    /// An instruction that names registers whose guest values are in the
    /// thread's block: they are brought into registers borrowed for the
    /// instruction, and go back afterwards.
    fn with_homes(&mut self, mut word: u32, i: &Inst) {
        let original = word;
        let regs: Vec<u32> = kept(self.link).iter().copied().filter(|&reg| names(i, original, reg)).collect();
        let k = regs.len();
        if k > 3 {
            return self.fail("four kept registers in one instruction");
        }
        let test = i.tag == tag::CBZ || i.tag == tag::TBZ;
        let jump = matches!(i.tag, tag::BR | tag::BLR | tag::RET);
        let bring = |maker: &mut Self, reg: u32| {
            maker.emit(ldr_off(OWN, CONTEXT, 16));
            maker.emit(add_uxtw(ADDRESS, BASE, OWN));
            maker.emit(ldr_off(OWN, ADDRESS, home_of(reg)));
        };
        if i.ops[0].kind == kind::GP_SP && word & 31 == 31 {
            // The stack pointer cannot be moved while borrowed registers are saved below
            // it: the one kept register's value is read into the translator's own instead.
            let moved = if k != 1 { None } else if regs[0] == OWN { Some(word) } else { renamed(word, regs[0], OWN) };
            let Some(moved) = moved else { return self.fail("the stack pointer written from a kept register") };
            bring(self, regs[0]);
            return self.plain(moved);
        }
        // One kept register, and nothing that tests or jumps: its value is brought into
        // the translator's own register, with nothing borrowed and the stack left alone.
        // It is put back afterwards where x28 still holds the thread's block. Where the
        // instruction took x28 for an address of its own, the value is put back only if
        // it cannot have changed: the kept register was part of an address, or what a
        // store stored.
        if k == 1 && !test && !jump {
            let (h, start) = (regs[0], self.out.len());
            let moves_base = |op: &super::arm64::Op| kind::memory(op.kind) && !matches!(op.kind, kind::MEM_UOFF | kind::MEM_SOFF | kind::MEM_REG);
            let writes_back = i.ops.iter().any(|op| moves_base(op) && (op.reg as u32 == h || op.reg as u32 == STACK));
            let in_address_only = !i.ops.iter().any(|op| kind::general(op.kind) && op.reg as u32 == h);
            let store = word & 0x3a00_0000 == 0x2800_0000 && word >> 22 & 1 == 0 || word & 0x3a00_0000 == 0x3800_0000 && word >> 26 & 1 == 0 && word >> 22 & 3 == 0;
            // The stack pointer read as a value needs the translator's register for itself.
            let reads_stack = i.ops[1..].iter().any(|op| op.kind == kind::GP_SP);
            let moved = if writes_back || reads_stack { None } else if h == OWN { Some(word) } else { renamed(word, h, OWN) };
            if let Some(moved) = moved {
                bring(self, h);
                let body = self.out.len();
                self.plain(moved);
                let address_taken = self.out[body..].iter().any(|made| made & 0xffe0_ffff == add_uxtw(ADDRESS, BASE, 0));
                if self.why.is_none() && !address_taken {
                    return self.emit(str_off(OWN, ADDRESS, home_of(h)));
                }
                if self.why.is_none() && (in_address_only || store) {
                    return;
                }
            }
            self.out.truncate(start);
            self.why = None;
        }
        // A save or a load that also moves the stack pointer is done as two: the move,
        // and the save or load.
        let (mut before, mut after) = (0i32, 0i32);
        for op in i.ops {
            if !matches!(op.kind, kind::MEM_PRE | kind::MEM_POST) || op.reg as u32 != STACK {
                continue;
            }
            if op.kind == kind::MEM_PRE {
                before = i.imm;
            } else {
                after = i.imm;
            }
            if word & 0x3a00_0000 == 0x2800_0000 {
                word = word & !(3 << 23) & !(0x7f << 15) | 2 << 23;
            } else if word & 0x3b20_0000 == 0x3800_0000 {
                word = word & !(3 << 10) & !(0x1ff << 12);
            } else {
                return self.fail("a kept register with a stack operand of another form");
            }
        }
        let reads_sp = i.ops[1..].iter().any(|op| op.kind == kind::GP_SP);
        if reads_sp && word >> 5 & 31 != 31 {
            return self.fail("the stack pointer read in a field that cannot be renamed");
        }
        // far: an operand addressed from the stack pointer would be out of reach once the
        // borrowed registers are saved below it, so its address is made in one more.
        let mut far = false;
        let (sc, room, mut v) = loop {
            let m = k + 1 + (reads_sp || far) as usize;
            let mut sc: Vec<u32> = Vec::with_capacity(m);
            for _ in 0..m {
                let free = [9, 10, 11, 12, 13, 14, 15, 8, 16, 17, 7, 6].into_iter().find(|reg| !names(i, original, *reg) && !sc.contains(reg));
                let Some(free) = free else { return self.fail("no register to borrow") };
                sc.push(free);
            }
            let mut v = word;
            for (n, reg) in regs.iter().enumerate() {
                let Some(next) = renamed(v, *reg, sc[n + 1]) else { return self.fail("a kept register in a field that cannot be renamed") };
                v = next;
            }
            let room = 16 * ((m as u32 + 1) / 2);
            if far {
                break (sc, room, v);
            }
            // An operand addressed from the stack pointer sits further up while the
            // borrowed registers are saved.
            let Some(e) = decode(v) else { return self.fail("a kept register in a field that cannot be renamed") };
            let mut reached = true;
            for op in e.ops {
                if !kind::memory(op.kind) || op.reg as u32 != STACK {
                    continue;
                }
                if v & 0x3b00_0000 == 0x3900_0000 {
                    let mut size = v >> 30 & 3;
                    if v >> 26 & 1 == 1 && v >> 23 & 1 == 1 {
                        size = 4;
                    }
                    let imm = (v >> 10 & 0xfff) + (room >> size);
                    if imm > 0xfff || room & ((1 << size) - 1) != 0 {
                        reached = false;
                        break;
                    }
                    v = v & !(0xfff << 10) | imm << 10;
                } else if v & 0x3b80_0000 == 0x2900_0000 {
                    let scale = if v >> 26 & 1 == 1 { 2 + (v >> 30 & 3) } else { 2 + (v >> 31 & 1) };
                    let imm = ((v >> 15 & 0x7f) as i32 ^ 0x40) - 0x40 + (room >> scale) as i32;
                    if !(-64..=63).contains(&imm) {
                        reached = false;
                        break;
                    }
                    v = v & !(0x7f << 15) | (imm as u32 & 0x7f) << 15;
                } else if v & 0x3b20_0c00 == 0x3800_0000 {
                    let imm = ((v >> 12 & 0x1ff) as i32 ^ 0x100) - 0x100 + room as i32;
                    if imm > 255 {
                        reached = false;
                        break;
                    }
                    v = v & !(0x1ff << 12) | (imm as u32 & 0x1ff) << 12;
                } else {
                    return self.fail("a kept register with a stack operand of another form");
                }
            }
            if reached {
                break (sc, room, v);
            }
            far = true;
        };
        let (m, a) = (sc.len(), sc[0]);
        if before != 0 {
            self.move_sp(before);
        }
        // Borrow: the first pair goes down with the stack pointer, the rest above it.
        self.emit(0xa980_0000 | ((-(room as i32) / 8) as u32 & 0x7f) << 15 | sc[1] << 10 | 31 << 5 | a);
        for n in (2..m).step_by(2) {
            if n + 1 < m {
                self.emit(0xa900_0000 | (n as u32) << 15 | sc[n + 1] << 10 | 31 << 5 | sc[n]);
            } else {
                self.emit(str_off(sc[n], 31, 8 * n as u32));
            }
        }
        // The stack pointer as a value is the guest's: its low half, without the sandbox's base.
        if reads_sp || far {
            self.emit(0x1100_0000 | room << 10 | 31 << 5 | sc[m - 1]);
            v = set_rn(v, sc[m - 1]);
        }
        self.emit(ldr_off(a, CONTEXT, 16));
        self.emit(add_uxtw(ADDRESS, BASE, a));
        for (n, reg) in regs.iter().enumerate() {
            self.emit(ldr_off(sc[n + 1], ADDRESS, home_of(*reg)));
        }
        let give_back = |maker: &mut Self| {
            for n in (2..m).step_by(2) {
                if n + 1 < m {
                    maker.emit(0xa940_0000 | (n as u32) << 15 | sc[n + 1] << 10 | 31 << 5 | sc[n]);
                } else {
                    maker.emit(ldr_off(sc[n], 31, 8 * n as u32));
                }
            }
            maker.emit(0xa8c0_0000 | ((room / 8) & 0x7f) << 15 | sc[1] << 10 | 31 << 5 | a);
        };
        if jump {
            // The target is carried in x28 over the giving back of what was borrowed.
            if k != 1 {
                return self.fail("a jump through a kept register with another beside it");
            }
            self.emit(add_uxtw(ADDRESS, BASE, sc[1]));
            give_back(self);
            return self.emit(set_rn(v, ADDRESS));
        }
        if test {
            // The test goes to a copy of the giving back that then takes the branch.
            let bit = i.tag == tag::TBZ;
            let back = 1 + (m as u32 - 1) / 2;
            let off = if bit { ((original >> 5 & 0x3fff) as i32 ^ 0x2000) - 0x2000 } else { ((original >> 5 & 0x7ffff) as i32 ^ 0x40000) - 0x40000 };
            let here = back + 2;
            self.emit(if bit { v & !(0x3fff << 5) | here << 5 } else { v & !(0x7ffff << 5) | here << 5 });
            give_back(self);
            self.emit(0x1400_0000 | (back + 2));
            give_back(self);
            return self.emit(0x1400_0000 | (off as u32 & 0x3ff_ffff));
        }
        self.plain(v);
        self.emit(add_uxtw(ADDRESS, BASE, a));
        for (n, reg) in regs.iter().enumerate() {
            self.emit(str_off(sc[n + 1], ADDRESS, home_of(*reg)));
        }
        give_back(self);
        if after != 0 {
            self.move_sp(after);
        }
    }

    /// An instruction that names none of the kept registers, or names borrowed
    /// ones in their place.
    fn plain(&mut self, word: u32) {
        // The thread pointer is in the thread's block.
        if word & 0xffff_ffe0 == 0xd53b_d040 {
            let reg = word & 31;
            self.emit(ldr_off(reg, CONTEXT, 16));
            return self.emit(ldr_uxtw(reg, reg));
        }
        let Some(i) = decode(word) else { return self.emit(word) };
        if word & 0xffff_ffe0 == 0xd51b_d040 {
            let Some(s) = scratch(&i, word) else { return self.fail("no register to borrow") };
            self.emit(push(s));
            self.emit(ldr_off(s, CONTEXT, 16));
            self.emit(add_uxtw(ADDRESS, BASE, s));
            self.emit(str_off(word & 31, ADDRESS, THREAD_POINTER));
            return self.emit(pop(s));
        }
        if i.tag == tag::SYS {
            // A line of the cache zeroed, at an address in the sandbox; the others
            // (they say what was written is code) do nothing here.
            if word & 0xffff_ffe0 == 0xd50b_7420 {
                self.emit(add_uxtw(ADDRESS, BASE, word & 31));
                return self.emit(set_rd(word, ADDRESS));
            }
            return self.emit(NOP);
        }

        // The stack pointer written.
        if i.ops[0].kind == kind::GP_SP && word & 31 == 31 && !kind::memory(i.ops[1].kind) && !kind::memory(i.ops[2].kind) {
            let imm = i.tag == tag::ADD_IMM || i.tag == tag::SUB_IMM;
            let rn = word >> 5 & 31;
            let mut by = if imm { ((word >> 10 & 0xfff) << if word >> 22 & 1 == 1 { 12 } else { 0 }) as i64 } else { 0 };
            if i.tag == tag::SUB_IMM {
                by = -by;
            }
            // Moved from where it is, it goes by stores of zeros below it or loads above
            // it: what lies under the stack pointer is nobody's. Made from another
            // register it may land among what is in use (a frame being left), so nothing
            // may be written on the way.
            if imm && rn == STACK && (-3072..=1440).contains(&by) && by % 16 == 0 {
                self.move_sp(by as i32);
                if self.out.len() == self.from {
                    self.emit(NOP);
                }
                return;
            }
            if rn != STACK {
                self.emit(set_rd(word, OWN));
                return self.emit(add_uxtw(STACK, BASE, OWN));
            }
            let Some(s) = scratch(&i, word) else { return self.fail("no register to borrow") };
            self.emit(push(s));
            let mut v = set_rd(word, s);
            let reads_sp = i.ops[1].kind == kind::GP_SP || i.tag != tag::AND_IMM && (imm || i.tag == tag::ADD_EXT || i.tag == tag::SUB_EXT);
            if reads_sp {
                self.emit(add_imm(s, 31, 16));
                v = set_rn(v, s);
            }
            self.emit(v);
            self.emit(add_uxtw(ADDRESS, BASE, s));
            self.emit(pop(s));
            return self.emit(add_uxtw(STACK, BASE, ADDRESS));
        }

        // The stack pointer read as a value: the guest's own, which is the low half of
        // the processor's (the sandbox's base is the rest), brought into the
        // translator's register.
        if i.ops[1..].iter().any(|op| op.kind == kind::GP_SP) && word >> 5 & 31 == 31 {
            self.emit(0x1100_0000 | 31 << 5 | OWN);
            return self.emit(set_rn(word, OWN));
        }

        // A jump or call through a register.
        let through = word >> 5 & 31;
        if matches!(i.tag, tag::BR | tag::BLR | tag::RET) && through != ADDRESS && through != LINK {
            self.emit(add_uxtw(ADDRESS, BASE, through));
            return self.emit(set_rn(word, ADDRESS));
        }

        // Memory.
        if let Some(op) = i.ops.iter().find(|op| kind::memory(op.kind)) {
            let rn = op.reg as u32;
            match op.kind {
                kind::MEM_UOFF | kind::MEM_SOFF if rn != STACK && rn != ADDRESS => {
                    self.emit(add_uxtw(ADDRESS, BASE, rn));
                    return self.emit(set_rn(word, ADDRESS));
                }
                kind::MEM_PRE | kind::MEM_POST if rn != STACK && rn != ADDRESS => {
                    self.emit(add_uxtw(ADDRESS, BASE, rn));
                    self.emit(set_rn(word, ADDRESS));
                    return self.add_signed(rn, rn, i.imm);
                }
                kind::MEM_REG => {
                    let (rm, option, rt) = (word >> 16 & 31, word >> 13 & 7, word & 31);
                    let vector = word >> 26 & 1 == 1;
                    let size = if vector && word >> 23 & 1 == 1 { 4 } else { word >> 30 & 3 };
                    let shift = if word >> 12 & 1 == 1 { size } else { 0 };
                    let to_general = !vector && word >> 22 & 3 != 0 && !(size == 3 && word >> 22 & 3 == 2) && rt != 31;
                    // The address is made in the translator's own register. Where that one
                    // already stands for something in this instruction, it is made in the
                    // register being loaded if that is the same one, and else in one
                    // borrowed over the stack: a load that cannot finish leaves every
                    // register of the guest's as it was.
                    let tmp = if !names(&i, word, OWN) || to_general && rt == OWN { Some(OWN) } else { scratch(&i, word) };
                    let Some(tmp) = tmp else { return self.fail("no register to borrow") };
                    let pushed = tmp != OWN;
                    if pushed {
                        self.emit(push(tmp));
                    }
                    if rn == STACK && pushed {
                        self.emit(add_imm(tmp, 31, 16));
                        self.emit(add_ext(tmp, tmp, rm, option, shift));
                    } else {
                        self.emit(add_ext(tmp, rn, rm, option, shift));
                    }
                    self.emit(word & !(0x1f << 5) & !(0x1f << 16) & !(7 << 13) & !(1 << 12) | BASE << 5 | tmp << 16 | 2 << 13);
                    if pushed {
                        self.emit(pop(tmp));
                    }
                    return;
                }
                kind::MEM_INC | kind::MEM_REG_POST => {
                    if rn == STACK {
                        return self.fail("a vector load or store that moves the stack pointer");
                    }
                    self.emit(add_uxtw(ADDRESS, BASE, rn));
                    self.emit(word & !(1 << 23) & !(0x1f << 16) & !(0x1f << 5) | ADDRESS << 5);
                    if op.kind == kind::MEM_INC {
                        return self.add_signed(rn, rn, i.imm);
                    }
                    return self.emit(add_reg(rn, rn, word >> 16 & 31));
                }
                _ => {}
            }
        }
        self.emit(word);
    }
}

/// The words that stand for the guest's instruction are added to `out`. With
/// `link` x30's guest value is in the thread's block too. Whoever asks
/// verifies whole blocks; here only what may need something added is
/// verified: an instruction that names x30 or a kept register.
pub(super) fn rewrite(word: u32, link: bool, out: &mut Vec<u32>) -> Rewritten {
    let from = out.len();
    // Hints do nothing here. The ones that sign and check addresses would do what the
    // guest was never told the processor can.
    if word & 0xffff_f01f == NOP {
        out.push(NOP);
        return if word == NOP { Rewritten::Same } else { Rewritten::Other };
    }
    let Some(i) = decode(word) else { return Rewritten::Unknown };
    let mask = named(&i, word);
    let any = mask & kept_mask(link) != 0;
    let mut maker = Maker { out, from, link, why: None };
    if any {
        maker.with_homes(word, &i);
    } else {
        maker.plain(word);
    }
    if let Some(why) = maker.why {
        out.truncate(from);
        return Rewritten::Failed(why);
    }
    if any || mask >> LINK & 1 == 1 {
        // Whatever left x30 changed has it made an address in the sandbox again.
        if verified(&out[from..]) == Err(Refused::LinkOpen) {
            out.push(add_uxtw(LINK, BASE, LINK));
        }
        if verified(&out[from..]).is_err() {
            out.truncate(from);
            return Rewritten::Failed("the verifier refuses what was made");
        }
    }
    if out.len() == from + 1 && out[from] == word { Rewritten::Same } else { Rewritten::Other }
}
