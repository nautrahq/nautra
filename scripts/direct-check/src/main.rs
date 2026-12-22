// SPDX-License-Identifier: Apache-2.0
//! Two things for native/engine/direct_arm64.rs and direct_verify.rs, with the LFI
//! verifier and its decoder linked in (oracle.c):
//!
//!   direct-check shapes DESC.TXT > native/engine/direct_shapes.rs
//!       makes the table of instruction shapes: for every entry of the decoder's
//!       description (subprojects/disarm/desc.txt of lfi-verifier) it asks the decoder
//!       what each setting of the entry's small fields is, and writes the rows that say so.
//!
//!   direct-check all [FROM TO]
//!       compares, for every instruction word, what the Rust says with what the decoder
//!       and the verifier say: whether the word is known, its operands, and what the
//!       verifier does with it. Nothing printed but the count means they agree.
//!
//!   direct-check runs [HOW MANY]
//!       compares the two verifiers on runs of up to eight words, drawn from words the
//!       verifier takes and words it does not.
//!
//!   direct-check rewritten
//!       compares, for every instruction word, the words direct_rewrite.rs puts in its
//!       place with the ones the C it was written from does (built in when NAUTRA_PROBE
//!       names the prototype's folder), both ways x30 can be kept.
//!
//!   direct-check blocks PROGRAM...
//!       compares the blocks direct_translate.rs makes of the code of arm64 programs or
//!       libraries (ELF files) with the ones the C makes, needing NAUTRA_PROBE as well.
//!
//!   direct-check word HEX...
//!       shows both for single words.

use std::collections::HashMap;
use std::os::raw::c_char;

#[path = "../../../native/engine/direct_arm64.rs"]
mod arm64;
#[path = "../../../native/engine/direct_verify.rs"]
mod verify;
#[path = "../../../native/engine/direct_rewrite.rs"]
mod rewrite;
#[path = "../../../native/engine/direct_translate.rs"]
mod translate;
#[cfg(probe)]
mod blocks;

#[repr(C)]
#[derive(Default, Clone, Copy, PartialEq, Eq, Debug, Hash)]
struct Sum {
    known: u8,
    tag: u8,
    nmod: u8,
    ok: u8,
    needs: u8,
    after: u8,
    kind: [u8; 5],
    reg: [u8; 5],
    off: [u8; 5],
    pad: [u8; 3],
    imm: i32,
}

extern "C" {
    fn oracle_sum(word: u32, out: *mut Sum);
    fn oracle_text(word: u32, buf: *mut c_char);
    fn oracle_verify(words: *const u32, n: usize) -> i32;
}

fn theirs(word: u32) -> Sum {
    let mut sum = Sum::default();
    unsafe { oracle_sum(word, &mut sum) };
    sum
}

fn text(word: u32) -> String {
    let mut buf = [0 as c_char; 128];
    unsafe { oracle_text(word, buf.as_mut_ptr()) };
    unsafe { std::ffi::CStr::from_ptr(buf.as_ptr()) }.to_string_lossy().into_owned()
}

fn ours(word: u32) -> Sum {
    let mut sum = Sum::default();
    if let Some((needs, after)) = verify::step(word) {
        sum.ok = 1;
        sum.needs = needs as u8;
        sum.after = after as u8;
    }
    if let Some(inst) = arm64::decode(word) {
        sum.known = 1;
        sum.tag = inst.tag;
        sum.nmod = inst.written;
        for (n, op) in inst.ops.iter().enumerate() {
            sum.kind[n] = op.kind;
            sum.reg[n] = op.reg;
            if op.kind == arm64::kind::MEM_REG || op.kind == arm64::kind::MEM_REG_POST {
                sum.off[n] = inst.index(word);
            }
        }
        sum.imm = inst.imm;
    }
    sum
}

// ---- the table ----

#[derive(Clone, Debug)]
struct Field {
    name: String,
    low: u32,
    width: u32,
    /// Bits of the field the description fixes: which, and to what.
    fixed: (u32, u32),
}

struct Entry {
    name: String,
    mask: u32,
    value: u32,
    fields: Vec<Field>,
}

fn entries(desc: &str) -> Vec<Entry> {
    let mut out = Vec::new();
    let mut name = String::new();
    for line in desc.lines() {
        let line = line.trim();
        if let Some(inner) = line.strip_prefix('[').and_then(|l| l.strip_suffix(']')) {
            name = inner.to_string();
        }
        let Some(pattern) = line.strip_prefix("desc: ") else { continue };
        let (mut mask, mut value, mut at, mut fields) = (0u32, 0u32, 32u32, Vec::new());
        let mut rest = pattern;
        while !rest.is_empty() {
            if let Some(inner) = rest.strip_prefix('{') {
                let end = inner.find('}').expect("a closed field");
                let (spec, after) = (&inner[..end], &inner[end + 1..]);
                let (width, named) = spec.split_once(':').expect("a width");
                let width: u32 = width.parse().expect("a number");
                let named = named.split('|').next().unwrap();
                let (field, bits) = named.split_once('=').unwrap_or((named, ""));
                at -= width;
                let mut fixed = (0u32, 0u32);
                for (k, c) in bits.chars().enumerate() {
                    let bit = width - 1 - k as u32;
                    if c == '0' || c == '1' {
                        fixed.0 |= 1 << bit;
                        fixed.1 |= ((c == '1') as u32) << bit;
                    }
                }
                assert!(bits.is_empty() || bits.len() as u32 == width, "{name}: {spec}");
                mask |= fixed.0 << at;
                value |= fixed.1 << at;
                fields.push(Field { name: field.to_string(), low: at, width, fixed });
                rest = after;
            } else {
                let c = rest.as_bytes()[0];
                assert!(c == b'0' || c == b'1', "{name}: {pattern}");
                at -= 1;
                mask |= 1 << at;
                value |= ((c == b'1') as u32) << at;
                rest = &rest[1..];
            }
        }
        assert_eq!(at, 0, "{name}: {pattern}");
        out.push(Entry { name: name.clone(), mask, value, fields });
    }
    out
}

/// What a word is apart from the registers and numbers it names: what a row of the table says.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, Default)]
struct Shape {
    known: bool,
    tag: u8,
    nmod: u8,
    /// For each operand its kind and which field its register is (0 to 3).
    ops: [(u8, u8); 5],
    /// How the offset of a memory operand is read: 0 none, 1 nine signed bits at 12, 2 seven
    /// signed bits at 15 shifted, 3 twelve bits at 10 shifted, 4 a fixed number; and the
    /// shift or the number.
    imm: (u8, u8),
    /// Operands whose register is the one after the one their field names.
    next: u8,
}

const FIELDS: [u32; 4] = [0, 5, 10, 16];

fn is_register(field: &Field) -> bool {
    field.width == 5 && field.name.starts_with('R') && FIELDS.contains(&field.low)
}

fn signed(value: u32, bits: u32) -> i32 {
    let sign = 1u32 << (bits - 1);
    ((value & ((1 << bits) - 1)) ^ sign) as i32 - sign as i32
}

/// The word with one of its fields given another number.
fn with(word: u32, field: &Field, number: u32) -> u32 {
    word & !(((1u32 << field.width) - 1) << field.low) | number << field.low
}

/// A register kind with what only 31 changes left out: a register that is the stack
/// pointer at 31 is told apart from one that is the zero register by 13, below.
fn plain_kind(kind: u8) -> u8 {
    if kind == 4 { 1 } else { kind }
}

/// The shape of a word of an entry, read from what the decoder says of it and of words
/// that differ from it in one register. `registers` are the entry's register fields.
fn shape_of(all: &[Entry], entry: &Entry, word: u32, registers: &[&Field]) -> Result<Shape, String> {
    let sum = theirs(word);
    if sum.known == 0 {
        return Ok(Shape::default());
    }
    let mut shape = Shape { known: true, tag: sum.tag, nmod: sum.nmod, ..Shape::default() };
    // The same word with a field holding another number, when that is still this entry's
    // word with the same operands.
    let other = |field: &Field, number: u32| -> Option<Sum> {
        if number & field.fixed.0 != field.fixed.1 {
            return None;
        }
        let changed = with(word, field, number);
        if changed == word || another_has(all, entry, changed) {
            return None;
        }
        let said = theirs(changed);
        let same = said.known == 1 && (0..5).all(|n| plain_kind(said.kind[n]) == plain_kind(sum.kind[n]));
        same.then_some(said)
    };
    for n in 0..5 {
        let kind = sum.kind[n];
        if kind == 0 {
            continue;
        }
        // The field the operand's register follows: the one that, given another number,
        // gives the operand that number, or the number after it.
        let mut follows: Option<(usize, bool)> = None;
        for (k, field) in registers.iter().enumerate() {
            let now = word >> field.low & 31;
            // A number no other field holds, nor the one before it.
            let free = |v: &u32| registers.iter().all(|g| g.low == field.low || { let held = word >> g.low & 31; held != *v && held + 1 != *v && held != *v + 1 });
            let Some((to, said)) = [2u32, 6, 10, 14, 18, 22, 4, 8, 12, 16, 20].iter().filter(|v| free(v)).find_map(|&v| other(field, v).map(|said| (v, said))) else { continue };
            let found = if sum.reg[n] as u32 == now && said.reg[n] as u32 == to {
                Some(false)
            } else if sum.reg[n] as u32 == now + 1 && said.reg[n] as u32 == to + 1 {
                Some(true)
            } else {
                None
            };
            if let Some(next) = found {
                if follows.is_some() {
                    return Err(format!("{}: {word:08x} {}: operand {n} follows two fields", entry.name, text(word)));
                }
                follows = Some((k, next));
            }
        }
        let Some((k, next)) = follows else {
            return Err(format!("{}: {word:08x} {}: operand {n} names register {} and follows no field", entry.name, text(word), sum.reg[n]));
        };
        let field = registers[k];
        // A general register that is the stack pointer at 31, and only then called so.
        let mut kind = kind;
        if kind == 1 || kind == 4 {
            let at_31 = if word >> field.low & 31 == 31 { Some(kind) } else { other(field, 31).map(|said| said.kind[n]) };
            let elsewhere = if word >> field.low & 31 != 31 { Some(kind) } else { other(field, 6).or_else(|| other(field, 8)).map(|said| said.kind[n]) };
            match (at_31, elsewhere) {
                (Some(4), Some(1)) => kind = 13,
                (Some(4), None) => return Err(format!("{}: {word:08x} {}: operand {n} is the stack pointer and nothing else can be asked", entry.name, text(word))),
                _ => {}
            }
        }
        shape.ops[n] = (kind, FIELDS.iter().position(|&low| low == field.low).unwrap() as u8);
        if next {
            shape.next |= 1 << n;
        }
        if (kind == 9 || kind == 10) && sum.off[n] as u32 != word >> 16 & 31 {
            return Err(format!("{}: {word:08x}: the register added is not at 16", entry.name));
        }
    }
    let memory = (0..5).find(|&n| matches!(sum.kind[n], 5 | 6 | 7 | 8 | 11));
    if memory.is_some() {
        // The offset is one of a few readings of the word, or a number of the entry's own.
        let fits = |how: (u8, u8)| -> bool {
            let field = match how.0 {
                1 => (12, 9),
                2 => (15, 7),
                3 => (10, 12),
                _ => return true,
            };
            // Only where the entry has such a field can the word's bits there be changed.
            if !entry.fields.iter().any(|f| f.low == field.0 && f.width == field.1) {
                return false;
            }
            [0u32, 1, 5, (1 << field.1) - 1, 1 << (field.1 - 1), (1 << (field.1 - 1)) - 1].iter().all(|&v| {
                let changed = word & !(((1 << field.1) - 1) << field.0) | v << field.0;
                let want = match how.0 {
                    1 => signed(v, 9),
                    2 => signed(v, 7) << how.1,
                    _ => (v << how.1) as i32,
                };
                let got = theirs(changed);
                // An unsigned offset is kept in 16 bits.
                got.known == 1 && got.imm == if how.0 == 3 { want & 0xffff } else { want }
            })
        };
        let mut found = None;
        for how in [(1u8, 0u8), (2, 0), (2, 1), (2, 2), (2, 3), (2, 4), (3, 0), (3, 1), (3, 2), (3, 3), (3, 4)] {
            if fits(how) {
                found = Some(how);
                break;
            }
        }
        shape.imm = match found {
            Some(how) => how,
            None if (0..128).contains(&sum.imm) => (4, sum.imm as u8),
            None => return Err(format!("{}: {word:08x} {}: an offset of {} read no known way", entry.name, text(word), sum.imm)),
        };
    }
    Ok(shape)
}

/// Whether a word that fits this entry is rather another's: one that fixes more of its bits.
fn another_has(all: &[Entry], entry: &Entry, word: u32) -> bool {
    all.iter().any(|e| word & e.mask == e.value && e.mask.count_ones() > entry.mask.count_ones())
}

fn rows_of(all: &[Entry], entry: &Entry) -> Result<Vec<(u32, u32, Shape)>, String> {
    // Fields whose every setting is asked about: at first the small ones that are not
    // registers. A register or a wide field joins them when the answer turns out to depend on it.
    let mut asked: Vec<bool> = entry.fields.iter().map(|f| !is_register(f) && f.width <= 6).collect();
    'again: loop {
        let bits: Vec<u32> = entry.fields.iter().zip(&asked).filter(|(_, &a)| a).flat_map(|(f, _)| (0..f.width).filter(|b| f.fixed.0 >> b & 1 == 0).map(|b| f.low + b).collect::<Vec<_>>()).collect();
        if bits.len() > 24 {
            return Err(format!("{}: {} bits to ask about", entry.name, bits.len()));
        }
        let registers: Vec<&Field> = entry.fields.iter().zip(&asked).filter(|(f, &a)| !a && is_register(f)).map(|(f, _)| f).collect();
        let every: Vec<&Field> = entry.fields.iter().filter(|f| is_register(f)).collect();
        let mut shapes = Vec::with_capacity(1 << bits.len());
        for setting in 0u32..1 << bits.len() {
            let mut word = entry.value;
            for (k, bit) in bits.iter().enumerate() {
                word |= (setting >> k & 1) << bit;
            }
            // Registers that are told apart by their numbers: even, and none that means something.
            // Four apart, so that the one after one of them is none of them.
            let taken = |v: u32| every.iter().any(|f| !registers.iter().any(|r| r.low == f.low) && (word >> f.low & 31 == v || word >> f.low & 31 == v + 1));
            let mut spare = [4u32, 8, 12, 20, 16, 2, 6, 10, 14, 18, 22].iter().copied().filter(|v| !taken(*v));
            let mut plain = word;
            for r in &registers {
                plain |= spare.next().unwrap() << r.low;
            }
            if another_has(all, entry, plain) {
                shapes.push(None);
                continue;
            }
            let shape = match shape_of(all, entry, plain, &every) {
                Ok(shape) => shape,
                Err(why) => {
                    // Two fields with one number in them: a register field that is asked about.
                    if every.iter().any(|f| asked[entry.fields.iter().position(|g| g.low == f.low).unwrap()]) {
                        // Told apart only where the numbers differ; such a setting is left to the others.
                        shapes.push(None);
                        continue;
                    }
                    return Err(why);
                }
            };
            // Does it depend on a register's number, or on a field not asked about?
            for (n, f) in entry.fields.iter().enumerate() {
                if asked[n] {
                    continue;
                }
                let tries: Vec<u32> = if is_register(f) { vec![31, 30, 0, 1, 27, 28, 25] } else { vec![(1 << f.width) - 1, 1, 0x5555_5555 & ((1 << f.width) - 1), 1 << (f.width - 1)] };
                for v in tries {
                    if v & f.fixed.0 != f.fixed.1 & f.fixed.0 && f.fixed.0 != 0 {
                        continue;
                    }
                    let other = plain & !(((1u32 << f.width) - 1) << f.low) | v << f.low;
                    let same = !another_has(all, entry, other) && match shape_of(all, entry, other, &every) {
                        Ok(s) => s == shape,
                        // The number given is one another field holds too: not told apart, which says nothing.
                        Err(_) => is_register(f),
                    };
                    if !same {
                        if std::env::var_os("DIRECT_CHECK_WHY").is_some() {
                            eprintln!("{}: {} is asked about: {plain:08x} {} is {shape:?}, and {other:08x} {} is {:?}", entry.name, f.name, text(plain), text(other), shape_of(all, entry, other, &every));
                        }
                        asked[n] = true;
                        continue 'again;
                    }
                }
            }
            shapes.push(Some(shape));
        }
        // A setting whose registers could not be told apart is what its neighbours are.
        return Ok(cubes(entry, &bits, &shapes));
    }
}

/// Rows for the settings: each is some of the asked bits fixed, and one shape for every
/// setting that has them so.
fn cubes(entry: &Entry, bits: &[u32], shapes: &[Option<Shape>]) -> Vec<(u32, u32, Shape)> {
    // Bits that change the answer most are fixed first.
    let mut order: Vec<usize> = (0..bits.len()).collect();
    let weight = |k: usize| (0..shapes.len()).filter(|s| shapes[*s] != shapes[s ^ 1 << k]).count();
    let weights: Vec<usize> = (0..bits.len()).map(weight).collect();
    order.sort_by_key(|&k| std::cmp::Reverse(weights[k]));
    let mut out = Vec::new();
    fn split(order: &[usize], depth: usize, fixed: (u32, u32), shapes: &[Option<Shape>], bits: &[u32], entry: &Entry, out: &mut Vec<(u32, u32, Shape)>) {
        // fixed: which of the settings' bits are fixed, and to what.
        let within = (0..shapes.len() as u32).filter(|s| s & fixed.0 == fixed.1);
        let mut one: Option<Option<Shape>> = None;
        let mut mixed = false;
        for s in within {
            let shape = shapes[s as usize];
            match one {
                None => one = Some(shape),
                Some(had) if had != shape => {
                    mixed = true;
                    break;
                }
                _ => {}
            }
        }
        if !mixed {
            if let Some(shape) = one.flatten().filter(|s| s.known) {
                let (mut mask, mut value) = (entry.mask, entry.value);
                for (k, bit) in bits.iter().enumerate() {
                    if fixed.0 >> k & 1 == 1 {
                        mask |= 1 << bit;
                        value |= (fixed.1 >> k & 1) << bit;
                    }
                }
                out.push((mask, value, shape));
            }
            return;
        }
        let k = order[depth];
        split(order, depth + 1, (fixed.0 | 1 << k, fixed.1), shapes, bits, entry, out);
        split(order, depth + 1, (fixed.0 | 1 << k, fixed.1 | 1 << k), shapes, bits, entry, out);
    }
    split(&order, 0, (0, 0), shapes, bits, entry, &mut out);
    out
}

fn shapes(desc: &str) {
    let mut rows: Vec<(u32, u32, Shape, String)> = Vec::new();
    let all = entries(desc);
    for entry in &all {
        match rows_of(&all, entry) {
            Ok(found) => rows.extend(found.into_iter().map(|(m, v, s)| (m, v, s, entry.name.clone()))),
            Err(why) => {
                eprintln!("{why}");
                std::process::exit(1);
            }
        }
    }
    println!("// SPDX-License-Identifier: Apache-2.0");
    println!("// Made by scripts/direct-check (`direct-check shapes`): not written by hand.");
    println!("//");
    println!("// The arm64 instructions the LFI verifier lets through, as rows: the bits a word must");
    println!("// have (which, and what they are), then what each of its five operands is and which");
    println!("// field names its register (six bits an operand: a kind of direct_arm64.rs, and 0 to");
    println!("// 3 for a field at bit 0, 5, 10 or 16), then the instruction's kind (five bits), which");
    println!("// of its first two operands count as written (two bits), and how a memory operand's");
    println!("// offset is read (three bits: 1 nine signed bits at 12, 2 seven signed bits at 15");
    println!("// shifted, 3 twelve bits at 10 shifted, 4 a fixed number; then seven bits for the");
    println!("// shift or the number), and for each operand whether its register is the one after");
    println!("// the one its field names (five bits). The name at the end is the entry of the");
    println!("// decoder's description the row was made from.");
    println!("//");
    println!("// The rows come from disarm64 (https://github.com/aengelke/disarm, BSD-3-Clause,");
    println!("// Copyright (c) 2024 Alexis Engelke), the decoder that verifier reads instructions");
    println!("// with: every row is what that decoder says of the words it covers.");
    println!("#[rustfmt::skip]");
    println!("pub(super) static SHAPES: &[(u32, u32, u32, u32)] = &[");
    for (mask, value, shape, name) in &rows {
        let mut ops = 0u32;
        for (n, (kind, field)) in shape.ops.iter().enumerate() {
            ops |= (*kind as u32 | (*field as u32) << 4) << (6 * n);
        }
        let more = shape.tag as u32 | (shape.nmod as u32) << 5 | (shape.imm.0 as u32) << 7 | (shape.imm.1 as u32) << 10 | (shape.next as u32) << 17;
        println!("    (0x{mask:08x}, 0x{value:08x}, 0x{ops:08x}, 0x{more:06x}), // {name}");
    }
    println!("];");
    eprintln!("{} rows", rows.len());
}

// ---- the comparison ----

fn all(from: u64, to: u64) {
    let threads = std::thread::available_parallelism().map_or(4, |n| n.get()) as u64;
    let piece = (to - from).div_ceil(threads);
    let found: Vec<(u64, Vec<u32>)> = std::thread::scope(|scope| {
        let running: Vec<_> = (0..threads)
            .map(|t| {
                scope.spawn(move || {
                    let (mut count, mut first) = (0u64, Vec::new());
                    let (lo, hi) = (from + t * piece, (from + (t + 1) * piece).min(to));
                    for word in lo..hi {
                        let word = word as u32;
                        if ours(word) != theirs(word) {
                            count += 1;
                            if first.len() < 2000 {
                                first.push(word);
                            }
                        }
                    }
                    (count, first)
                })
            })
            .collect();
        running.into_iter().map(|r| r.join().unwrap()).collect()
    });
    let total: u64 = found.iter().map(|(count, _)| count).sum();
    println!("{} words from {from:#x} to {to:#x}: {total} differ", to - from);
    // The ones that differ, by what the decoder calls them.
    let mut by_name: HashMap<String, (u64, u32)> = HashMap::new();
    for word in found.iter().flat_map(|(_, first)| first.iter()) {
        let name = text(*word).split_whitespace().next().unwrap_or("?").to_string();
        let (a, b) = (ours(*word), theirs(*word));
        let what = if a.known != b.known { "known" } else if (a.ok, a.needs, a.after) != (b.ok, b.needs, b.after) { "verdict" } else { "operands" };
        let slot = by_name.entry(format!("{name} ({what})")).or_insert((0, *word));
        slot.0 += 1;
    }
    let mut names: Vec<_> = by_name.into_iter().collect();
    names.sort_by_key(|(_, (count, _))| std::cmp::Reverse(*count));
    for (name, (count, word)) in names.iter().take(60) {
        println!("  {count:>6} of the first ones: {name}, such as {word:08x} {}", text(*word));
    }
}

#[cfg(probe)]
extern "C" {
    fn c_rewrite(word: u32, link: i32, words: *mut u32, count: *mut i32) -> i32;
}

/// What the C makes of a word, and what the Rust does; none where they agree. Words the
/// Rust does not know are not the C's to compare: it goes on with them and has the
/// verifier refuse the block later. Hints are made nothing here, which the C did only
/// with the ones the verifier refuses.
#[cfg(probe)]
fn rewritten_apart(word: u32, link: bool) -> Option<String> {
    let mut theirs_words = [0u32; 64];
    let mut count = 0i32;
    let how = unsafe { c_rewrite(word, link as i32, theirs_words.as_mut_ptr(), &mut count) };
    let theirs_words = &theirs_words[..count as usize];
    let mut ours_words = Vec::new();
    let ours_how = rewrite::rewrite(word, link, &mut ours_words);
    let show = |words: &[u32]| words.iter().map(|w| format!("{w:08x}")).collect::<Vec<_>>().join(" ");
    let same = if word & 0xffff_f01f == 0xd503_201f {
        ours_words == [0xd503_201f]
    } else {
        match ours_how {
            rewrite::Rewritten::Unknown => how == 2 || theirs(word).known == 0,
            rewrite::Rewritten::Same => how == 0 && ours_words == theirs_words,
            rewrite::Rewritten::Other => how == 1 && ours_words == theirs_words,
            rewrite::Rewritten::Failed(_) => how == 3,
        }
    };
    (!same).then(|| format!("{word:08x} {} (x30 kept: {link}): ours {ours_how:?} [{}], theirs {how} [{}]", text(word), show(&ours_words), show(theirs_words)))
}

#[cfg(probe)]
fn rewritten_part(from: u64, to: u64) {
    let (mut differ, mut shown) = (0u64, 0);
    for word in from..to {
        for link in [false, true] {
            if let Some(apart) = rewritten_apart(word as u32, link) {
                differ += 1;
                if shown < 40 {
                    shown += 1;
                    println!("  {apart}");
                }
            }
        }
    }
    println!("differ {differ}");
}

/// The C keeps what it makes in one place, so each part of the words is another process.
#[cfg(probe)]
fn rewritten(from: u64, to: u64) {
    let parts = std::thread::available_parallelism().map_or(4, |n| n.get()) as u64;
    let piece = (to - from).div_ceil(parts);
    let me = std::env::current_exe().expect("this program");
    let running: Vec<_> = (0..parts)
        .map(|p| {
            let (lo, hi) = (from + p * piece, (from + (p + 1) * piece).min(to));
            std::process::Command::new(&me).args(["rewritten-part", &format!("{lo:x}"), &format!("{hi:x}")]).stdout(std::process::Stdio::piped()).spawn().expect("a part")
        })
        .collect();
    let (mut total, mut lines) = (0u64, Vec::new());
    for child in running {
        let out = child.wait_with_output().expect("a part's answer");
        for line in String::from_utf8_lossy(&out.stdout).lines() {
            match line.strip_prefix("differ ") {
                Some(count) => total += count.parse::<u64>().expect("a count"),
                None => lines.push(line.to_string()),
            }
        }
    }
    println!("{} words from {from:#x} to {to:#x}, each with x30 kept both ways: {total} differ", to - from);
    for line in lines.iter().take(60) {
        println!("{line}");
    }
}

/// A number after another, the same every time (xorshift).
fn next(state: &mut u64) -> u64 {
    *state ^= *state << 13;
    *state ^= *state >> 7;
    *state ^= *state << 17;
    *state
}

fn runs(many: u64) {
    // Words to draw from: ones the verifier takes, by what they do to x30, and some it refuses.
    let mut state = 0x9e37_79b9_7f4a_7c15u64;
    let mut pool: [Vec<u32>; 5] = Default::default();
    let mut put = |word: u32, pool: &mut [Vec<u32>; 5]| {
        let sum = theirs(word);
        let kind = if sum.ok == 0 { 4 } else if sum.needs == 1 { 3 } else { sum.after as usize };
        if pool[kind].len() < 4000 {
            pool[kind].push(word);
        }
    };
    // The few words that make x30 an address again are put in by hand: add x30, x27, wN, uxtw,
    // and the loads of a way into the runtime from x27 and from below x25.
    for n in 0..32 {
        put(0x8b20_4000 | n << 16 | 27 << 5 | 30, &mut pool);
    }
    for k in 0..4 {
        put(0xf940_0000 | k << 10 | 27 << 5 | 30, &mut pool);
    }
    for k in [0u32, 8, 16, 24, 0x1f8, 0x1f0, 0x1e8, 0x1e0] {
        put(0xf840_0000 | k << 12 | 27 << 5 | 30, &mut pool);
        put(0xf840_0000 | k << 12 | 25 << 5 | 30, &mut pool);
    }
    for _ in 0..40_000_000u32 {
        if pool.iter().all(|kind| kind.len() >= 4000) {
            break;
        }
        let word = next(&mut state) as u32;
        // Half of them with x30, x28 or x27 somewhere, which is where the rules are.
        let word = if next(&mut state) & 1 == 0 { word } else { word & !0x1f | [30, 28, 27, 25, 31][next(&mut state) as usize % 5] };
        put(word, &mut pool);
    }
    println!("drawn from {} words that leave x30 as it was, {} that make it an address, {} that leave anything in it, {} that need it to be one, {} that are refused", pool[0].len(), pool[1].len(), pool[2].len(), pool[3].len(), pool[4].len());
    assert!(pool.iter().all(|kind| !kind.is_empty()));
    let mut differ = 0u64;
    for _ in 0..many {
        let len = 1 + next(&mut state) as usize % 8;
        let run: Vec<u32> = (0..len)
            .map(|_| {
                // One refused word in sixteen.
                let kind = match next(&mut state) % 16 { 0 => 4, 1..=4 => 3, 5..=8 => 2, 9..=12 => 1, _ => 0 };
                pool[kind][next(&mut state) as usize % pool[kind].len()]
            })
            .collect();
        let ours = verify::verified(&run).is_ok();
        let theirs = unsafe { oracle_verify(run.as_ptr(), run.len()) } != 0;
        if ours != theirs {
            differ += 1;
            if differ <= 10 {
                println!("  ours {ours}, theirs {theirs}: {}", run.iter().map(|w| format!("{w:08x} {}", text(*w))).collect::<Vec<_>>().join("; "));
            }
        }
    }
    println!("{many} runs of words: {differ} differ");
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    match args.get(1).map(String::as_str) {
        Some("shapes") => shapes(&std::fs::read_to_string(&args[2]).expect("the description")),
        Some("all") => {
            let number = |n: usize, or: u64| args.get(n).map_or(or, |s| u64::from_str_radix(s.trim_start_matches("0x"), 16).expect("a number in hex"));
            all(number(2, 0), number(3, 1 << 32));
        }
        #[cfg(probe)]
        Some("rewritten") | Some("rewritten-part") => {
            let number = |n: usize, or: u64| args.get(n).map_or(or, |s| u64::from_str_radix(s.trim_start_matches("0x"), 16).expect("a number in hex"));
            if args[1] == "rewritten" { rewritten(number(2, 0), number(3, 1 << 32)) } else { rewritten_part(number(2, 0), number(3, 1 << 32)) }
        }
        #[cfg(probe)]
        Some("blocks") => args[2..].iter().for_each(|path| blocks::compared(path)),
        Some("runs") => runs(args.get(2).map_or(20_000_000, |s| s.parse().expect("a number"))),
        Some("word") => {
            for arg in &args[2..] {
                let word = u32::from_str_radix(arg.trim_start_matches("0x"), 16).expect("a word in hex");
                println!("{word:08x} {}\n  ours   {:?}\n  theirs {:?}", text(word), ours(word), theirs(word));
            }
        }
        _ => eprintln!("usage: direct-check shapes DESC.TXT | all [FROM TO] | runs [HOW MANY] | word HEX..."),
    }
}
