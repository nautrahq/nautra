// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.
//!
//! A guest's arm64 code translated as it runs, a block at a time, into the
//! form the LFI verifier takes (direct_rewrite.rs), and every block verified
//! (direct_verify.rs) before anything can reach it.
//!
//! What is made is kept in one `Translations`: the words themselves, a table
//! that says where each guest instruction's translation is, and every place
//! translated code leaves from to ask for more. Nothing in it says where a
//! sandbox is: places are offsets from its base, so the sandboxes of a parent
//! and the child it forks can run the same translations.
//!
//! There are two ways to translate an instruction. In the first (mode 0) x30
//! is the processor's own x30, always a place in the sandbox. In the second
//! (mode 1) its guest value is data and lives in the thread's block; code
//! goes over to it where it computes with x30, and back at the next call.
//!
//! scripts/direct-check compares the blocks made here with those the C this
//! was written from makes, for the code of whole programs.

use super::arm64::{decode, tag};
use super::rewrite::{add_uxtw, home_of, kept_mask, ldr_off, named, pop, push, renamed, rewrite, str_off, Rewritten, ADDRESS, BASE, CONTEXT, HOME_LINK, LINK, NOP, OWN};
use super::verify::verified;

/// The guest's part of the sandbox. The first 4 KiB are the runtime's.
pub(super) const GUEST_LO: u32 = 0x1000;
pub(super) const GUEST_HI: u32 = 0x4000_0000;
/// Where the translations are in the sandbox, and how long they may get.
pub(super) const CACHE_AT: u32 = 0xc000_0000;
pub(super) const CACHE_SIZE: u32 = 0x1000_0000;
/// The table of the first way lies 1 GiB above the instructions it is for, and
/// that of the second 2 GiB above: `eor w?, w?, #` with each.
const EOR_FIRST: u32 = 0x5202_0000;
const EOR_SECOND: u32 = 0x5201_0000;
/// The first words of the cache are nothing's, so that 0 is no place.
const FIRST_WORD: usize = 16;
/// Where the values of lent registers are put aside in the thread's block.
pub(super) const SPILL: u32 = 64;

const B: u32 = 0x1400_0000;
const BL: u32 = 0x9400_0000;

/// The guest's memory as the translator reads it.
pub(super) trait Code {
    /// The instruction at a place, or none where the guest has no page.
    fn word(&mut self, at: u32) -> Option<u32>;
}

/// Why translated code leaves.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum To {
    /// It goes on at a guest address not joined to it yet.
    Address,
    /// It goes on at the guest address a register holds.
    Register,
    /// A system call.
    System,
    /// An instruction that is someone else's to run.
    Elsewhere,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) struct WayOut {
    pub to: To,
    /// How what comes next keeps x30.
    pub mode: u8,
    pub call: bool,
    /// The register the address is in, numbered as the processor's.
    pub reg: u8,
    /// The guest address it goes on at.
    pub target: u32,
    /// The word of the cache that is made a branch there once that is known.
    pub site: u32,
    /// Where a call through a register returns to, in the sandbox.
    pub back: u32,
}

/// Registers whose guest values are in the thread's block, lent for a block
/// others that it does not name.
#[derive(Clone, Copy, PartialEq, Eq, Default, Debug)]
pub(super) struct Lending {
    pub n: usize,
    /// The registers kept, and the ones lent to them.
    pub kept: [u8; 4],
    pub lent: [u8; 4],
}

#[derive(Clone, Copy, Default)]
struct Origin {
    /// The guest instruction the word begins the translation of, with the way
    /// x30 is kept in the low bit; 0 where none begins.
    at: u32,
    /// Which lending holds there, counted from 1; 0 for none.
    lent: u32,
    /// Which way out the word is the call of, counted from 1.
    way: u32,
}

/// A branch of a block that is joined when the block is done.
struct Later {
    site: usize,
    target: u32,
    kind: Joined,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Joined {
    Conditional,
    TestedBit,
    Call,
    Jump,
}

pub(super) struct Translations {
    /// The cache as this program writes it: CACHE_SIZE bytes.
    cache: *mut u32,
    /// Two tables of GUEST_HI bytes, a word for every guest instruction: where
    /// its translation is in the sandbox, or 0.
    tables: *mut u32,
    /// One for every word of the cache in use.
    origins: Vec<Origin>,
    ways: Vec<WayOut>,
    lendings: Vec<Lending>,
    /// What the next word made begins.
    begins: Origin,
    pub guest_words: u64,
}

// The two mappings belong to whoever made them, who lets one thread at a time in.
unsafe impl Send for Translations {}

/// A block could not be made in this form.
struct Refused;

/// The guest's x25, x27 and x28 are what compiled code computes with all the
/// time, and the verifier keeps them for itself. They change places with three
/// that compiled code hardly names: the guest's x25 is the processor's x18,
/// and the guest's x18 lives in the thread's block, and so on.
pub(super) const SWAPPED: [(u32, u32); 3] = [(25, 18), (27, 15), (28, 14)];

/// The processor's number for a guest's register.
pub(super) fn host_of(reg: u32) -> u32 {
    SWAPPED.iter().find_map(|&(a, b)| if reg == a { Some(b) } else if reg == b { Some(a) } else { None }).unwrap_or(reg)
}

/// The guest's instruction with those registers exchanged, or none where one
/// is in a field that cannot name the other.
fn swapped(word: u32) -> Option<u32> {
    let Some(i) = read(word) else { return Some(word) };
    let all = SWAPPED.iter().fold(0, |m, (a, b)| m | 1 << a | 1 << b);
    if i.names & all == 0 {
        return Some(word);
    }
    let mut v = word;
    for (a, b) in SWAPPED {
        let names = read(v)?.names;
        match (names >> a & 1 == 1, names >> b & 1 == 1) {
            (true, true) => {
                let free = (0..31).find(|&r| (names | all) >> r & 1 == 0)?;
                v = exchanged(exchanged(exchanged(v, a, free)?, b, a)?, free, b)?;
            }
            (true, false) => v = exchanged(v, a, b)?,
            (false, true) => v = exchanged(v, b, a)?,
            (false, false) => {}
        }
    }
    Some(v)
}

/// Whether a register's guest value is always in the thread's block.
pub(super) fn has_home(reg: u32) -> bool {
    kept_mask(false) >> reg & 1 == 1
}

/// What the translator reads in a word: its kind, and the general registers
/// it names.
#[derive(Clone, Copy)]
struct Read {
    tag: u8,
    names: u32,
}

/// A load of a literal beside the code. The verifier lets none through, so it
/// is no instruction of direct_arm64.rs; the translator makes others of it.
const LITERAL: u8 = 255;
/// A system call, which is none either.
const SYSTEM: u8 = 254;

/// None for what the verifier lets through in no form.
fn read(word: u32) -> Option<Read> {
    if word & 0xffe0_001f == 0xd400_0001 {
        return Some(Read { tag: SYSTEM, names: 0 });
    }
    if word & 0xffff_f01f == NOP {
        return Some(Read { tag: tag::OTHER, names: 0 });
    }
    if word & 0x3b00_0000 == 0x1800_0000 {
        let general = word >> 26 & 1 == 0 && word >> 30 != 3;
        return Some(Read { tag: LITERAL, names: if general { 1 << (word & 31) & 0x7fff_ffff } else { 0 } });
    }
    let i = decode(word)?;
    Some(Read { tag: i.tag, names: named(&i, word) })
}

/// The word with one register in the place of another it names.
fn exchanged(word: u32, from: u32, to: u32) -> Option<u32> {
    if word & 0x3b00_0000 == 0x1800_0000 { Some(word & !31 | to) } else { renamed(word, from, to) }
}

fn is_jump(i: Read) -> bool {
    matches!(i.tag, tag::BR | tag::BLR | tag::RET)
}

fn branch(op: u32, from: usize, to: usize) -> u32 {
    op | (to as u32).wrapping_sub(from as u32) & 0x3ff_ffff
}

/// Where the 19 bits (or for a tested bit the 14) of a branch lead from it.
fn branch_offset(word: u32, bit: bool) -> u32 {
    if bit { ((word << 13) as i32 >> 18 << 2) as u32 } else { ((word << 8) as i32 >> 13 << 2) as u32 }
}

/// x30 loaded back from the stack with the frame, or alone.
fn is_frame_load(word: u32) -> bool {
    word & 0xffc0_7fff == 0xa8c0_7bfd || word & 0xffc0_7fff == 0xa940_7bfd || word & 0xffe0_0fff == 0xf840_07fe
}

/// Whether what the instruction at a place left in x30 is used by nothing but
/// the return that follows it, with no branch between: then x30 can stay in
/// the register. `loaded`: it was loaded back from the stack, and is by the
/// calling convention the address to return to, so a jump that leaves the
/// function with it (a tail call) counts as the return does.
fn only_returned(code: &mut impl Code, mut at: u32, loaded: bool) -> bool {
    for _ in 0..64 {
        at += 4;
        let Some(word) = code.word(at) else { return false };
        let Some(i) = read(word) else { return false };
        let through = word >> 5 & 31;
        if matches!(i.tag, tag::RET | tag::BR) && through == LINK || loaded && (word & 0xfc00_0000 == B || i.tag == tag::BR) {
            return true;
        }
        if matches!(i.tag, tag::B | tag::B_COND | tag::CBZ | tag::TBZ | tag::BR | tag::BLR | tag::RET | tag::RET_SIGNED | SYSTEM) || i.names >> LINK & 1 == 1 {
            return false;
        }
    }
    false
}

/// What a block's reading gives before any of it is translated.
struct Plan {
    /// The instructions, registers exchanged, up to the block's end.
    words: Vec<u32>,
    lending: Lending,
}

impl Translations {
    /// `cache` and `tables` are zeros, CACHE_SIZE and twice GUEST_HI bytes.
    pub(super) unsafe fn new(cache: *mut u32, tables: *mut u32) -> Translations {
        Translations { cache, tables, origins: vec![Origin::default(); FIRST_WORD], ways: Vec::new(), lendings: Vec::new(), begins: Origin::default(), guest_words: 0 }
    }

    /// The same translations, in another cache and tables that already hold a
    /// copy of these.
    pub(super) unsafe fn copied(&self, cache: *mut u32, tables: *mut u32) -> Translations {
        Translations { cache, tables, origins: self.origins.clone(), ways: self.ways.clone(), lendings: self.lendings.clone(), begins: Origin::default(), guest_words: self.guest_words }
    }

    /// How many words of the cache are in use.
    pub(super) fn used(&self) -> usize {
        self.origins.len()
    }

    pub(super) fn word(&self, at: usize) -> u32 {
        assert!(at < CACHE_SIZE as usize / 4);
        unsafe { self.cache.add(at).read() }
    }

    fn set_word(&mut self, at: usize, word: u32) {
        assert!(at < CACHE_SIZE as usize / 4);
        unsafe { self.cache.add(at).write(word) }
    }

    fn emit(&mut self, word: u32) {
        self.set_word(self.origins.len(), word);
        self.origins.push(std::mem::take(&mut self.begins));
    }

    /// Where in the sandbox a word of the cache is.
    pub(super) fn place(word: usize) -> u32 {
        CACHE_AT + word as u32 * 4
    }

    /// Where a guest instruction's translation is in the sandbox, or 0.
    pub(super) fn slot(&self, at: u32, mode: u8) -> u32 {
        if at >= GUEST_HI { 0 } else { unsafe { self.tables.add((at / 4) as usize + mode as usize * (GUEST_HI / 4) as usize).read() } }
    }

    fn set_slot(&mut self, at: u32, mode: u8, place: u32) {
        assert!(at < GUEST_HI);
        unsafe { self.tables.add((at / 4) as usize + mode as usize * (GUEST_HI / 4) as usize).write(place) }
    }

    /// The word of the cache that a translation starts at, if there is one.
    fn made(&self, at: u32, mode: u8) -> Option<usize> {
        match self.slot(at, mode) {
            0 => None,
            place => Some(((place - CACHE_AT) / 4) as usize),
        }
    }

    /// Nothing finds the translations of these instructions by address any more.
    pub(super) fn forget(&mut self, from: u32, to: u32) {
        let (from, to) = (from / 4, to.min(GUEST_HI).div_ceil(4));
        if from < to {
            for table in 0..2 {
                unsafe { self.tables.add((from + table * (GUEST_HI / 4)) as usize).write_bytes(0, (to - from) as usize) };
            }
        }
    }

    /// The guest instruction whose translation a word of the cache is part of,
    /// how x30 is kept there, what is lent, and where that translation starts.
    pub(super) fn origin(&self, word: usize) -> Option<(u32, u8, Option<Lending>, usize)> {
        let start = (0..=word.min(self.used() - 1)).rev().find(|&w| self.origins[w].at != 0)?;
        let o = self.origins[start];
        Some((o.at & !3, (o.at & 1) as u8, o.lent.checked_sub(1).map(|n| self.lendings[n as usize]), start))
    }

    /// The way out whose call returns to a word of the cache.
    pub(super) fn way_at(&self, word: usize) -> Option<WayOut> {
        let n = self.origins.get(word.checked_sub(1)?)?.way.checked_sub(1)?;
        Some(self.ways[n as usize])
    }

    /// From now on a way out that was taken is a branch to what it asked for.
    /// It answers which word changed.
    pub(super) fn join(&mut self, way: &WayOut, place: u32) -> usize {
        let there = ((place - CACHE_AT) / 4) as usize;
        self.set_word(way.site as usize, branch(if way.call { BL } else { B }, way.site as usize, there));
        way.site as usize
    }

    /// A way out: a call of the runtime through one of the words at the
    /// sandbox's base, x30 saved below the stack pointer before it. That first
    /// store may find the stack pointer nowhere, so the word says where the
    /// guest is: at `from`, whose instruction is then someone else's to run.
    fn way_out(&mut self, entry: u32, from: u32, way: WayOut) -> usize {
        let own = self.used();
        self.begins = Origin { at: from, lent: 0, way: 0 };
        self.emit(push(LINK));
        self.emit(ldr_off(LINK, BASE, entry * 8));
        self.emit(0xd63f_03c0);
        self.ways.push(way);
        self.origins[own + 2].way = self.ways.len() as u32;
        own
    }

    /// Out of the block to a guest address: the way out is made a branch there
    /// when it is first taken.
    fn go_on(&mut self, target: u32, mode: u8) -> usize {
        let site = self.used() as u32;
        self.way_out(0, target | mode as u32, WayOut { to: To::Address, mode, call: false, reg: 0, target, site, back: 0 })
    }

    fn elsewhere(&mut self, target: u32, mode: u8) {
        self.way_out(0, target | mode as u32, WayOut { to: To::Elsewhere, mode, call: false, reg: 0, target, site: 0, back: 0 });
    }

    /// x30's guest value moves to the thread's block, and the code goes on at
    /// the same instruction the second way.
    fn over_to_second(&mut self, at: u32) {
        self.emit(push(9));
        self.emit(ldr_off(9, CONTEXT, 16));
        self.emit(add_uxtw(ADDRESS, BASE, 9));
        self.emit(str_off(LINK, ADDRESS, HOME_LINK));
        self.emit(pop(9));
        self.go_on(at, 1);
    }

    /// What is lent goes in, at a block's start, or back, on a way out of it.
    fn lend(&mut self, l: &Lending, into: bool) {
        if l.n == 0 {
            return;
        }
        self.emit(ldr_off(OWN, CONTEXT, 16));
        self.emit(add_uxtw(ADDRESS, BASE, OWN));
        for k in 0..l.n {
            let (kept, lent, aside) = (l.kept[k] as u32, l.lent[k] as u32, SPILL + 8 * k as u32);
            if into {
                self.emit(str_off(lent, ADDRESS, aside));
                self.emit(ldr_off(lent, ADDRESS, home_of(kept)));
            } else {
                self.emit(str_off(lent, ADDRESS, home_of(kept)));
                self.emit(ldr_off(lent, ADDRESS, aside));
            }
        }
    }

    /// The block is read through once, and what is lent in it settled: each
    /// kept register it names often is lent one it does not name. Lending
    /// costs a few instructions at each end of the block and around each call
    /// in it. Only the block's first instruction can be jumped to from outside
    /// while anything is lent.
    fn plan(&self, code: &mut impl Code, mut at: u32, mode: u8, most: usize) -> Plan {
        let (mut words, mut reads): (Vec<u32>, Vec<Option<Read>>) = Default::default();
        let (mut all, mut uses, mut leaves) = (0u32, [0u32; 32], 0u32);
        let kept = kept_mask(mode == 1);
        while words.len() < most {
            let Some(word) = code.word(at) else { break };
            if !words.is_empty() && self.slot(at, mode) != 0 {
                break;
            }
            let Some(word) = swapped(word) else { break };
            let i = read(word);
            words.push(word);
            reads.push(i);
            at += 4;
            let Some(i) = i else { continue };
            all |= i.names;
            (0..32).filter(|r| i.names & kept & 1u32 << r != 0).for_each(|r| uses[r as usize] += 1);
            let direct = word & 0x7c00_0000 == B;
            if direct && word >> 31 == 1 || matches!(i.tag, tag::BLR | SYSTEM) {
                leaves += 1;
            }
            if direct && word >> 31 == 0 || matches!(i.tag, tag::RET | tag::BR) {
                break;
            }
        }
        let mut l = Lending::default();
        for reg in [CONTEXT, BASE, ADDRESS, OWN, LINK].into_iter().filter(|r| kept >> r & 1 == 1) {
            if l.n == 4 || uses[reg as usize] < 3 + 3 * leaves {
                continue;
            }
            let gone = l.lent[..l.n].iter().fold(all | kept, |m, r| m | 1 << r);
            let Some(free) = (0..30).find(|r| gone >> r & 1 == 0) else { break };
            let can = words.iter().zip(&reads).all(|(&word, i)| match i {
                Some(i) if !is_jump(*i) && i.names >> reg & 1 == 1 => exchanged(word, reg, free).is_some(),
                _ => true,
            });
            if can {
                (l.kept[l.n], l.lent[l.n]) = (reg as u8, free as u8);
                l.n += 1;
            }
        }
        Plan { words, lending: l }
    }

    /// Where the translation of the guest's instruction is in the sandbox,
    /// made now if there is none, or none when it cannot be: the guest has
    /// nothing there, or there is no more room.
    pub(super) fn translate(&mut self, code: &mut impl Code, at: u32, mode: u8) -> Option<u32> {
        if self.slot(at, mode) != 0 {
            return Some(self.slot(at, mode));
        }
        if at % 4 != 0 || at >= GUEST_HI || code.word(at).is_none() || self.used() > CACHE_SIZE as usize / 4 - 16384 {
            return None;
        }
        // A block the verifier refuses is tried again one instruction long, so that
        // only the instruction at fault is left to someone else.
        for most in [512, 1] {
            if let Ok(place) = self.block(code, at, mode, most) {
                return Some(place);
            }
        }
        let place = Self::place(self.used());
        self.set_slot(at, mode, place);
        self.elsewhere(at, mode);
        Some(place)
    }

    fn block(&mut self, code: &mut impl Code, first: u32, mode: u8, most: usize) -> Result<u32, Refused> {
        let (start, ways_before, lendings_before) = (self.used(), self.ways.len(), self.lendings.len());
        let plan = self.plan(code, first, mode, most);
        let l = plan.lending;
        let mut lent = 0;
        if l.n > 0 {
            self.lendings.push(l);
            lent = self.lendings.len() as u32;
        }
        let link = mode == 1;
        let (mut at, mut body, mut later) = (first, start, Vec::<Later>::new());
        let mut made = Vec::new();
        for count in 0.. {
            let Some(raw) = code.word(at) else {
                self.lend(&l, false);
                self.go_on(at, mode);
                break;
            };
            if count > 0 {
                if let Some(there) = self.made(at, mode) {
                    self.lend(&l, false);
                    self.emit(branch(B, self.used(), there));
                    break;
                }
            }
            if count >= most {
                self.lend(&l, false);
                self.go_on(at, mode);
                break;
            }
            if l.n == 0 || count == 0 {
                self.set_slot(at, mode, Self::place(self.used()));
            }
            self.begins = Origin { at: at | mode as u32, lent: 0, way: 0 };
            if count == 0 && l.n > 0 {
                self.lend(&l, true);
                body = self.used();
            }
            self.begins = Origin { at: at | mode as u32, lent, way: 0 };
            // An instruction that cannot be translated ends the block at a way out that says so.
            macro_rules! cannot {
                () => {{
                    self.lend(&l, false);
                    self.elsewhere(at, mode);
                    break;
                }};
            }
            let Some(word) = plan.words.get(count).copied().or_else(|| swapped(raw)) else { cannot!() };
            // Jumps through a register are read as the guest wrote them: what was lent goes back first.
            let mut word = word;
            let mut i = read(word);
            if l.n > 0 && i.is_some_and(|i| !is_jump(i)) {
                let mut v = Some(word);
                for k in 0..l.n {
                    v = v.and_then(|v| {
                        if read(v).is_some_and(|i| i.names >> l.kept[k] & 1 == 1) { exchanged(v, l.kept[k] as u32, l.lent[k] as u32) } else { Some(v) }
                    });
                }
                let Some(v) = v else { cannot!() };
                word = v;
                i = read(v);
            }
            self.guest_words += 1;
            let Some(i) = i else { cannot!() };
            let (what, any_kept) = (i.tag, i.names & kept_mask(link) != 0);
            if what == tag::B {
                let to = at.wrapping_add(((word << 6) as i32 >> 4) as u32);
                if word >> 31 == 0 {
                    // A jump back to the block's own start stays with what is lent.
                    if l.n > 0 && to == first {
                        self.emit(branch(B, self.used(), body));
                    } else {
                        self.lend(&l, false);
                        match self.made(to, mode) {
                            Some(there) => self.emit(branch(B, self.used(), there)),
                            None => {
                                self.go_on(to, mode);
                            }
                        }
                    }
                    break;
                }
                self.lend(&l, false);
                if link {
                    // The callee is entered with its return address in x30 itself, and so is what follows the call.
                    match self.made(to, 0) {
                        Some(there) => self.emit(branch(BL, self.used(), there)),
                        None => self.call_out(to),
                    }
                    self.go_on(at + 4, 0);
                    break;
                }
                match self.made(to, mode) {
                    Some(there) => self.emit(branch(BL, self.used(), there)),
                    None => {
                        later.push(Later { site: self.used(), target: to, kind: Joined::Call });
                        self.emit(BL);
                    }
                }
                self.lend(&l, true);
            } else if matches!(what, tag::B_COND | tag::CBZ | tag::TBZ) {
                let bit = what == tag::TBZ;
                let target = at.wrapping_add(branch_offset(word, bit));
                if any_kept {
                    // A test of a kept register: the rewriter ends it with the branch taken, which is joined below.
                    if matches!(rewrite(word, link, &mut made), Rewritten::Failed(_) | Rewritten::Unknown) {
                        cannot!();
                    }
                    made.pop();
                    made.drain(..).for_each(|w| self.emit(w));
                    later.push(Later { site: self.used(), target, kind: Joined::Jump });
                    self.emit(B);
                } else {
                    later.push(Later { site: self.used(), target, kind: if bit { Joined::TestedBit } else { Joined::Conditional } });
                    self.emit(word);
                }
            } else if matches!(what, tag::RET | tag::BR) && word >> 5 & 31 == LINK {
                // A return, or a jump through x30 as longjmp makes: the second way, x30's value
                // is in the thread's block, and the rewriter brings it from there.
                if link {
                    if matches!(rewrite(word, true, &mut made), Rewritten::Failed(_) | Rewritten::Unknown) {
                        cannot!();
                    }
                    self.lend(&l, false);
                    made.drain(..).for_each(|w| self.emit(w));
                } else {
                    self.lend(&l, false);
                    self.emit(word);
                }
                break;
            } else if is_jump(i) {
                let (reg, call) = (word >> 5 & 31, what == tag::BLR);
                if reg == LINK {
                    if link {
                        cannot!();
                    }
                    self.lend(&l, false);
                    self.emit(word);
                    self.lend(&l, true);
                    at += 4;
                    continue;
                }
                self.lend(&l, false);
                self.through_register(reg, call, at, mode);
                if !call {
                    break;
                }
                if link {
                    self.go_on(at + 4, 0);
                    break;
                }
                self.lend(&l, true);
            } else if word & 0x1f00_0000 == 0x1000_0000 {
                // adr and adrp: the address they stand for, as the guest knows it.
                let imm = (((word >> 5 & 0x7ffff) << 2 | word >> 29 & 3) << 11) as i32 >> 11;
                let value = if word >> 31 == 1 { (at & !0xfff).wrapping_add((imm << 12) as u32) } else { at.wrapping_add(imm as u32) };
                let reg = word & 31;
                if reg == LINK && !link {
                    // In x30 it is data.
                    self.lend(&l, false);
                    self.over_to_second(at);
                    break;
                }
                if kept_mask(link) >> reg & 1 == 1 {
                    self.emit(0xa9bf_0000 | 10 << 10 | 31 << 5 | 9);
                    self.emit(ldr_off(9, CONTEXT, 16));
                    self.emit(add_uxtw(ADDRESS, BASE, 9));
                    self.address(10, value);
                    self.emit(str_off(10, ADDRESS, home_of(reg)));
                    self.emit(0xa8c1_0000 | 10 << 10 | 31 << 5 | 9);
                } else if reg != 31 {
                    if value >> 16 != 0 {
                        self.address(reg, value);
                    } else {
                        self.emit(0x5280_0000 | value << 5 | reg);
                    }
                }
            } else if what == SYSTEM {
                self.lend(&l, false);
                self.way_out(2, at | mode as u32, WayOut { to: To::System, mode, call: false, reg: 0, target: at + 4, site: 0, back: 0 });
                self.lend(&l, true);
            } else if what == LITERAL {
                // Its address made in the register, then the load.
                let (reg, opc) = (word & 31, word >> 30);
                if word >> 26 & 1 == 1 || opc == 3 || kept_mask(link) >> reg & 1 == 1 {
                    cannot!();
                }
                self.address(reg, at.wrapping_add(branch_offset(word, false)));
                self.emit([0xb860_4800, 0xf860_4800, 0xb8a0_4800][opc as usize] | reg << 16 | BASE << 5 | reg);
            } else {
                if matches!(rewrite(word, link, &mut made), Rewritten::Failed(_) | Rewritten::Unknown) {
                    made.clear();
                    cannot!();
                }
                if !link && made.last() == Some(&add_uxtw(LINK, BASE, LINK)) && !only_returned(code, at, is_frame_load(word)) {
                    // x30 is written and then carried over a branch or read: from here the
                    // guest's x30 lives in the thread's block. What it holds now is put there first.
                    made.clear();
                    self.lend(&l, false);
                    self.over_to_second(at);
                    break;
                }
                made.drain(..).for_each(|w| self.emit(w));
            }
            // A test's branch reaches 32 KiB: the block ends while its ways out are still that near.
            if later.len() >= if l.n > 0 { 300 } else { 590 } || self.used() - start > 4000 {
                self.lend(&l, false);
                self.go_on(at + 4, mode);
                break;
            }
            at += 4;
        }
        for branch_later in later {
            self.settle(branch_later, first, body, mode, &l);
        }
        let words = unsafe { std::slice::from_raw_parts(self.cache.add(start), self.used() - start) };
        if verified(words).is_err() {
            // Taken back whole: its words, its ways out, and what said where its instructions were.
            let (lo, hi) = (Self::place(start), Self::place(self.used()));
            for a in (first..=at).step_by(4) {
                if (lo..hi).contains(&self.slot(a, mode)) {
                    self.set_slot(a, mode, 0);
                }
            }
            (start..self.used()).for_each(|w| self.set_word(w, 0));
            self.origins.truncate(start);
            self.ways.truncate(ways_before);
            self.lendings.truncate(lendings_before);
            return Err(Refused);
        }
        Ok(Self::place(start))
    }

    /// An address made in a register: the low half, then the high half.
    fn address(&mut self, reg: u32, value: u32) {
        self.emit(0x5280_0000 | (value & 0xffff) << 5 | reg);
        self.emit(0x72a0_0000 | value >> 16 << 5 | reg);
    }

    /// A call, the second way, of code that is not translated yet: the call
    /// goes to a way out beside it, which is joined to the callee.
    fn call_out(&mut self, to: u32) {
        let site = self.used();
        self.emit(BL);
        // Over the way out, to what follows the call.
        let over = self.used();
        self.emit(B);
        let own = self.way_out(0, to, WayOut { to: To::Address, mode: 0, call: true, reg: 0, target: to, site: site as u32, back: 0 });
        self.set_word(site, branch(BL, site, own));
        self.set_word(over, branch(B, over, self.used()));
    }

    /// A jump or a call to the guest address a register holds: its translation
    /// is looked up in the table, and asked for where there is none.
    fn through_register(&mut self, reg: u32, call: bool, at: u32, mode: u8) {
        let held = if has_home(reg) {
            self.emit(ldr_off(OWN, CONTEXT, 16));
            self.emit(add_uxtw(ADDRESS, BASE, OWN));
            self.emit(ldr_off(OWN, ADDRESS, home_of(reg)));
            OWN
        } else {
            reg
        };
        // A target in the sandbox's upper half is a place in translated code or nothing of
        // the guest's: its word in the table would be another instruction's.
        self.emit(0x37f8_0000 | (if call { 7 } else { 6 }) << 5 | held);
        self.emit(if mode == 1 && !call { EOR_SECOND } else { EOR_FIRST } | held << 5 | OWN);
        self.emit(0xb860_4800 | OWN << 16 | BASE << 5 | OWN);
        self.emit(0x3400_0000 | (if call { 4 } else { 3 }) << 5 | OWN);
        self.emit(add_uxtw(ADDRESS, BASE, OWN));
        self.emit(if call { 0xd63f_0380 } else { 0xd61f_0380 });
        let over = self.used();
        if call {
            self.emit(B);
        }
        self.way_out(1, at | mode as u32, WayOut { to: To::Register, mode: if call { 0 } else { mode }, call, reg: reg as u8, target: 0, site: 0, back: 0 });
        self.ways.last_mut().expect("the way out just made").back = Self::place(self.used());
        if call {
            self.set_word(over, branch(B, over, self.used()));
        }
    }

    /// A branch of the block is led where it goes: to code there is, or to a
    /// place that asks for it the first time it is taken.
    fn settle(&mut self, b: Later, first: u32, body: usize, mode: u8, l: &Lending) {
        let there = match self.made(b.target, mode) {
            Some(there) if matches!(b.kind, Joined::Call | Joined::Jump) && (b.kind == Joined::Call || l.n == 0) => there,
            _ if b.kind == Joined::Call => self.way_out(0, b.target | mode as u32, WayOut { to: To::Address, mode, call: true, reg: 0, target: b.target, site: b.site as u32, back: 0 }),
            _ if l.n > 0 && b.target == first => body,
            _ => {
                // A branch that leaves the block gives back what was lent on its way.
                let there = self.used();
                self.lend(l, false);
                self.go_on(b.target, mode);
                there
            }
        };
        let word = self.word(b.site);
        let delta = (there as u32).wrapping_sub(b.site as u32);
        self.set_word(b.site, match b.kind {
            Joined::Conditional => word & !(0x7ffff << 5) | (delta & 0x7ffff) << 5,
            Joined::TestedBit => word & !(0x3fff << 5) | (delta & 0x3fff) << 5,
            Joined::Call | Joined::Jump => word & 0xfc00_0000 | delta & 0x3ff_ffff,
        });
    }
}
