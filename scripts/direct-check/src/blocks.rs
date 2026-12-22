// SPDX-License-Identifier: Apache-2.0
//! The blocks of whole programs, made by the Rust and by the C it was written from.

use super::translate::{Code, To, Translations, CACHE_AT, CACHE_SIZE, GUEST_HI};

extern "C" {
    fn c_open(memory: *const u8, lo: u32, hi: u32);
    fn c_reset(lo: u32, hi: u32);
    fn c_translate(at: u32, mode: i32) -> u32;
    fn c_used() -> u32;
    fn c_cache() -> *const u32;
    fn c_origin(word: u32) -> u32;
    fn c_lent(word: u32) -> i32;
    fn c_way(word: u32, out: *mut u32) -> i32;
}

struct Text {
    memory: *mut u32,
    lo: u32,
    hi: u32,
}

impl Code for Text {
    fn word(&mut self, at: u32) -> Option<u32> {
        (at % 4 == 0 && (self.lo..self.hi).contains(&at)).then(|| unsafe { self.memory.add((at / 4) as usize).read() })
    }
}

fn room(bytes: usize) -> *mut u32 {
    let at = unsafe { libc::mmap(std::ptr::null_mut(), bytes, libc::PROT_READ | libc::PROT_WRITE, libc::MAP_PRIVATE | libc::MAP_ANON | libc::MAP_NORESERVE, -1, 0) };
    assert!(at != libc::MAP_FAILED);
    at.cast()
}

/// The program's executable part, 4 MiB up. Words the C goes about otherwise are made
/// zeros: hints (each nothing here), and those the verifier lets through in no form,
/// which the C puts in the block and has refused, and the Rust ends the block at.
fn text_of(path: &str) -> Text {
    let file = std::fs::read(path).expect("a program");
    let number = |at: usize, n: usize| file[at..at + n].iter().rev().fold(0u64, |v, b| v << 8 | *b as u64) as usize;
    assert!(&file[..4] == b"\x7fELF" && number(18, 2) == 183, "{path} is not an arm64 ELF file");
    let memory = room(GUEST_HI as usize);
    let mut text = Text { memory, lo: u32::MAX, hi: 0 };
    for k in 0..number(56, 2) {
        let p = number(32, 8) + k * number(54, 2);
        if number(p, 4) != 1 || number(p + 4, 4) & 1 == 0 {
            continue;
        }
        let (offset, at, size) = (number(p + 8, 8), number(p + 16, 8), number(p + 32, 8));
        let lo = (at as u32 + 0x40_0000).next_multiple_of(4);
        for n in 0..(size / 4) as u32 {
            let word = number(offset + n as usize * 4, 4) as u32;
            let literal = word & 0x3b00_0000 == 0x1800_0000;
            let svc = word & 0xffe0_001f == 0xd400_0001;
            let word = if word & 0xffff_f01f == 0xd503_201f { 0xd503_201f } else if literal || svc || super::arm64::decode(word).is_some() { word } else { 0 };
            unsafe { memory.add((lo / 4 + n) as usize).write(word) };
        }
        text.lo = text.lo.min(lo);
        text.hi = text.hi.max(lo + (size / 4) as u32 * 4);
    }
    text
}

/// Whether both made the same from a word of the cache on.
fn same(t: &Translations, from: usize) -> Result<(), String> {
    let theirs = unsafe { c_used() } as usize;
    for w in from..t.used().max(theirs) {
        let c = unsafe { c_cache().add(w).read() };
        if w >= t.used() || w >= theirs || t.word(w) != c {
            let show = |word: u32| format!("{word:08x} {}", super::text(word));
            let ours: Vec<_> = (w.saturating_sub(3)..t.used().min(w + 6)).map(|k| show(t.word(k))).collect();
            let c: Vec<_> = (w.saturating_sub(3)..theirs.min(w + 6)).map(|k| show(unsafe { c_cache().add(k).read() })).collect();
            return Err(format!("word {w} (from {from}, ours to {}, theirs to {theirs})\n    ours   {}\n    theirs {}", t.used(), ours.join("; "), c.join("; ")));
        }
        let (at, lent) = match t.origin(w) {
            Some((at, mode, lent, start)) if start == w => (at | mode as u32, lent.is_some()),
            _ => (0, false),
        };
        let c = unsafe { (c_origin(w as u32), c_lent(w as u32) != 0) };
        if (at, lent) != c {
            return Err(format!("word {w} begins {at:x} (lent: {lent}), and in C {:x} (lent: {})", c.0, c.1));
        }
        let mut out = [0u32; 7];
        let has = unsafe { c_way(w as u32 + 1, out.as_mut_ptr()) } != 0;
        let ours = t.way_at(w + 1).map(|o| {
            let to = match o.to { To::Address => 0, To::Register => 1, To::System => 2, To::Elsewhere => 4 };
            [to, o.mode as u32, o.call as u32, o.reg as u32, o.target, o.site, o.back]
        });
        if ours != has.then_some(out) {
            return Err(format!("the way out at word {w}: {ours:x?}, and in C {:x?}", has.then_some(out)));
        }
    }
    Ok(())
}

pub fn compared(path: &str) {
    let mut text = text_of(path);
    let (lo, hi) = (text.lo, text.hi);
    let (cache, tables) = (room(CACHE_SIZE as usize), room(2 * GUEST_HI as usize));
    let (mut differ, mut alone, mut words) = (0u32, 0u32, 0usize);
    unsafe { c_open(text.memory.cast(), lo, hi) };
    // Each block with nothing made before it, both ways.
    for at in (lo..hi).step_by(4) {
        for mode in [0u8, 1] {
            let mut t = unsafe { Translations::new(cache, tables) };
            let (ours, theirs) = (t.translate(&mut text, at, mode).unwrap_or(0), unsafe { c_translate(at, mode as i32) });
            let said = if ours != theirs { Err(format!("placed at {ours:x}, and in C at {theirs:x}")) } else { same(&t, 16) };
            if let Err(why) = said {
                differ += 1;
                if differ <= 12 {
                    println!("  {at:x} (way {mode}) alone: {why}");
                }
            }
            alone += 1;
            words += t.used() - 16;
            let end = (at + 4096).min(hi);
            t.forget(at, end);
            unsafe { c_reset(at, end) };
        }
    }
    // All of them one after another, each made among the ones before it.
    let mut t = unsafe { Translations::new(cache, tables) };
    let mut among = 0u32;
    // Out of order, so that blocks run into others from before and behind.
    let count = (hi - lo) / 4;
    for k in 0..count {
        let at = lo + (k as u64 * 1_000_003 % count as u64) as u32 * 4;
        let before = t.used();
        for mode in [0u8, 1] {
            let (ours, theirs) = (t.translate(&mut text, at, mode).unwrap_or(0), unsafe { c_translate(at, mode as i32) });
            if ours != theirs {
                println!("  {at:x} (way {mode}) among others: placed at {ours:x}, and in C at {theirs:x}");
                differ += 1;
            }
        }
        among += 2;
        if let Err(why) = same(&t, before) {
            println!("  {at:x} among others: {why}");
            differ += 1;
            break;
        }
    }
    println!("{path}: {alone} blocks alone ({words} words), {among} among others (to {:.0} MB of cache): {differ} differ", t.used() as f64 * 4.0 / 1e6);
    let _ = CACHE_AT;
    unsafe {
        libc::munmap(cache.cast(), CACHE_SIZE as usize);
        libc::munmap(tables.cast(), 2 * GUEST_HI as usize);
        libc::munmap(text.memory.cast(), GUEST_HI as usize);
        c_reset(lo, hi);
    }
}
