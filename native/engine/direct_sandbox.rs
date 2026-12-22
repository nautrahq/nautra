// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.
//!
//! The 4 GiB a guest's translated code runs in, on Linux on arm64: where
//! things are in it, how the guest's pages come to be there, how translated
//! code is entered and left, and what happens when it faults.
//!
//! From the sandbox's base: a page of the runtime's own, with the ways into
//! it; the guest's memory, up to 1 GiB; two tables of the same length that say
//! where each instruction's translation is, which the guest can read and not
//! write; the translations at 3 GiB, which it can run and not write; and the
//! thread's block at 3.5 GiB. Nothing else in the 4 GiB, nor for a good way on
//! both sides of it, is mapped.
//!
//! The guest's pages are mapped from the file the kernel's memory is, each
//! when it is first touched: the fault brings it. Every other fault ends the
//! run at the instruction that made it, with the guest's registers as they
//! were before that instruction, which is then the kernel's to run.
//!
//! A guest that has computed for a while without a system call is sent out
//! too, so that its other threads, its signals and its time limit are seen to:
//! a thread of this program's signals the one the guest is on (`tick`), and
//! the handler takes the guest out where one of its instructions begins.

use std::arch::{asm, global_asm};
use std::cell::UnsafeCell;
use std::ffi::c_void;
use std::os::raw::c_int;
use std::rc::Rc;
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicPtr, AtomicU64, Ordering};
use std::sync::{Once, OnceLock};
use std::time::Duration;

use super::rewrite::{home_of, HOME_LINK, THREAD_POINTER};
use super::translate::{has_home, host_of, Code, To, Translations, CACHE_AT, CACHE_SIZE, GUEST_HI, GUEST_LO, SPILL};

const WHOLE: usize = 1 << 32;
const TABLES_AT: usize = 0x4000_0000;
const TABLES_SIZE: usize = 2 * GUEST_HI as usize;
const BLOCK_AT: usize = 0xe000_0000;
const BLOCK_SIZE: usize = 0x1_0000;
const PAGE: u32 = 65536;

/// How many words the registers take, as the kernel keeps them (kernel/src/cpu.almd):
/// x0 to x30, the stack pointer, pc, the flags, the thread pointer, why it
/// stopped, fpcr and fpsr, and from 64 v0 to v31.
pub(super) const REGISTERS: usize = 128;
const PC: usize = 32;
const FLAGS: usize = 33;
const TLS: usize = 34;
const STOP: usize = 35;
const DETAIL: usize = 36;
const FPCR: usize = 38;
const FPSR: usize = 39;
const VECTORS: usize = 64;
const SYSTEM_CALL: u64 = 3;

/// What x25 points at while translated code runs. The verifier lets the guest
/// read the one word at 16 and nothing else. The offsets are the assembly's.
#[repr(C, align(16))]
struct Context {
    _unused: [u64; 2],
    /// The thread's block.
    thread: u64,
    _pad: u64,
    /// The guest's x0 to x30, by the processor's numbers.
    general: [u64; 31],
    sp: u64,
    nzcv: u64,
    _pad2: u64,
    vectors: [u64; 64],
    /// What the host's own registers held.
    host: [u64; 12],
    host_sp: u64,
    resume: u64,
    reason: u64,
    /// Where the runtime was called from; 0 when a signal's handler left.
    link: u64,
    host_vectors: [u64; 8],
    base: u64,
}

const _: () = {
    assert!(std::mem::offset_of!(Context, thread) == 16);
    assert!(std::mem::offset_of!(Context, general) == 32);
    assert!(std::mem::offset_of!(Context, sp) == 280);
    assert!(std::mem::offset_of!(Context, nzcv) == 288);
    assert!(std::mem::offset_of!(Context, vectors) == 304);
    assert!(std::mem::offset_of!(Context, host) == 816);
    assert!(std::mem::offset_of!(Context, resume) == 920);
    assert!(std::mem::offset_of!(Context, reason) == 928);
    assert!(std::mem::offset_of!(Context, link) == 936);
    assert!(std::mem::offset_of!(Context, base) == 1008);
};

unsafe extern "C" {
    fn nautra_direct_enter(context: *mut Context);
    fn nautra_direct_way();
    fn nautra_direct_signal();
    fn nautra_direct_pop();
}

// Into translated code and out of it. x25 holds the context throughout: the
// guest's registers when it is not running, and the host's while it is.
global_asm!(
    ".text",
    ".p2align 2",
    ".globl nautra_direct_enter, nautra_direct_way, nautra_direct_signal, nautra_direct_pop",
    "nautra_direct_enter:",
    "add x9, x0, #816",
    "stp x19, x20, [x9]",
    "stp x21, x22, [x9, #16]",
    "stp x23, x24, [x9, #32]",
    "stp x25, x26, [x9, #48]",
    "stp x27, x28, [x9, #64]",
    "stp x29, x30, [x9, #80]",
    "mov x10, sp",
    "str x10, [x9, #96]",
    "stp d8, d9, [x9, #128]",
    "stp d10, d11, [x9, #144]",
    "stp d12, d13, [x9, #160]",
    "stp d14, d15, [x9, #176]",
    "mov x25, x0",
    "ldr x27, [x25, #1008]",
    "2:",
    "isb",
    "add x9, x25, #304",
    "ldp q0, q1, [x9]",
    "ldp q2, q3, [x9, #32]",
    "ldp q4, q5, [x9, #64]",
    "ldp q6, q7, [x9, #96]",
    "ldp q8, q9, [x9, #128]",
    "ldp q10, q11, [x9, #160]",
    "ldp q12, q13, [x9, #192]",
    "ldp q14, q15, [x9, #224]",
    "ldp q16, q17, [x9, #256]",
    "ldp q18, q19, [x9, #288]",
    "ldp q20, q21, [x9, #320]",
    "ldp q22, q23, [x9, #352]",
    "ldp q24, q25, [x9, #384]",
    "ldp q26, q27, [x9, #416]",
    "ldp q28, q29, [x9, #448]",
    "ldp q30, q31, [x9, #480]",
    "ldr x9, [x25, #288]",
    "msr nzcv, x9",
    "ldr x9, [x25, #280]",
    "mov sp, x9",
    "ldr x28, [x25, #920]",
    "ldp x0, x1, [x25, #32]",
    "ldp x2, x3, [x25, #48]",
    "ldp x4, x5, [x25, #64]",
    "ldp x6, x7, [x25, #80]",
    "ldp x8, x9, [x25, #96]",
    "ldp x10, x11, [x25, #112]",
    "ldp x12, x13, [x25, #128]",
    "ldp x14, x15, [x25, #144]",
    "ldp x16, x17, [x25, #160]",
    "ldp x18, x19, [x25, #176]",
    "ldp x20, x21, [x25, #192]",
    "ldp x22, x23, [x25, #208]",
    "ldr x24, [x25, #224]",
    "ldr x26, [x25, #240]",
    "ldp x29, x30, [x25, #264]",
    "br x28",
    // A way out of translated code calls this: x30 says which.
    "nautra_direct_way:",
    "str x0, [x25, #32]",
    "str x30, [x25, #936]",
    "mov x0, #0",
    "b 3f",
    // Where a signal's handler sends translated code that cannot go on: every
    // register is as the guest left it, and there is no way out to name.
    "nautra_direct_signal:",
    "str x0, [x25, #32]",
    "str x30, [x25, #272]",
    "str xzr, [x25, #936]",
    "mov x0, #1",
    "3:",
    "str x0, [x25, #928]",
    "str x1, [x25, #40]",
    "stp x2, x3, [x25, #48]",
    "stp x4, x5, [x25, #64]",
    "stp x6, x7, [x25, #80]",
    "stp x8, x9, [x25, #96]",
    "stp x10, x11, [x25, #112]",
    "stp x12, x13, [x25, #128]",
    "stp x14, x15, [x25, #144]",
    "stp x16, x17, [x25, #160]",
    "stp x18, x19, [x25, #176]",
    "stp x20, x21, [x25, #192]",
    "stp x22, x23, [x25, #208]",
    "str x24, [x25, #224]",
    "str x26, [x25, #240]",
    "str x29, [x25, #264]",
    // The way out saved the guest's x30 on the stack before it called; a
    // signal's handler did not. Code that got here another way may have no
    // stack: the handler then steps over the load.
    "ldr x9, [x25, #936]",
    "cbz x9, 4f",
    "mov x9, #0",
    "nautra_direct_pop:",
    "ldr x9, [sp], #16",
    "str x9, [x25, #272]",
    "4:",
    "mov x9, sp",
    "str x9, [x25, #280]",
    "mrs x9, nzcv",
    "str x9, [x25, #288]",
    "add x9, x25, #304",
    "stp q0, q1, [x9]",
    "stp q2, q3, [x9, #32]",
    "stp q4, q5, [x9, #64]",
    "stp q6, q7, [x9, #96]",
    "stp q8, q9, [x9, #128]",
    "stp q10, q11, [x9, #160]",
    "stp q12, q13, [x9, #192]",
    "stp q14, q15, [x9, #224]",
    "stp q16, q17, [x9, #256]",
    "stp q18, q19, [x9, #288]",
    "stp q20, q21, [x9, #320]",
    "stp q22, q23, [x9, #352]",
    "stp q24, q25, [x9, #384]",
    "stp q26, q27, [x9, #416]",
    "stp q28, q29, [x9, #448]",
    "stp q30, q31, [x9, #480]",
    "ldr x10, [x25, #912]",
    "mov sp, x10",
    "mov x19, x25",
    "bl {asked}",
    "mov x25, x19",
    "ldr x27, [x25, #1008]",
    "cbnz x0, 2b",
    "add x9, x25, #816",
    "ldp d8, d9, [x9, #128]",
    "ldp d10, d11, [x9, #144]",
    "ldp d12, d13, [x9, #160]",
    "ldp d14, d15, [x9, #176]",
    "ldp x19, x20, [x9]",
    "ldp x21, x22, [x9, #16]",
    "ldp x23, x24, [x9, #32]",
    "ldp x27, x28, [x9, #64]",
    "ldp x29, x30, [x9, #80]",
    "ldp x25, x26, [x9, #48]",
    "ret",
    asked = sym asked,
);

/// Where a 64 KiB page of the guest's is in the memory file, if it has
/// anything behind it. It is asked in a signal's handler too.
pub(super) trait Pages {
    fn place(&self, page: u32) -> Option<u64>;
}

fn map(at: usize, len: usize, rights: c_int, flags: c_int, fd: c_int, offset: u64) -> Option<usize> {
    let got = unsafe { libc::mmap(at as *mut c_void, len, rights, flags, fd, offset as libc::off_t) };
    (got != libc::MAP_FAILED).then_some(got as usize)
}

const READ_WRITE: c_int = libc::PROT_READ | libc::PROT_WRITE;

/// A file in memory that two places see: this program, which writes it, and
/// the sandboxes, which run or read it.
struct Seen {
    fd: c_int,
    at: usize,
    len: usize,
}

impl Seen {
    fn new(len: usize) -> Option<Seen> {
        let fd = unsafe { libc::memfd_create(c"nautra-direct".as_ptr(), libc::MFD_CLOEXEC) };
        if fd < 0 {
            return None;
        }
        let at = if unsafe { libc::ftruncate(fd, len as libc::off_t) } == 0 { map(0, len, READ_WRITE, libc::MAP_SHARED | libc::MAP_NORESERVE, fd, 0) } else { None };
        match at {
            Some(at) => Some(Seen { fd, at, len }),
            None => {
                unsafe { libc::close(fd) };
                None
            }
        }
    }
}

impl Drop for Seen {
    fn drop(&mut self) {
        unsafe {
            libc::munmap(self.at as *mut c_void, self.len);
            libc::close(self.fd);
        }
    }
}

/// The translations of one program, which the sandboxes of a parent and its
/// children run together until the code of one of them changes.
pub(super) struct Made {
    translations: Translations,
    cache: Seen,
    tables: Seen,
    /// Which of the guest's pages an instruction was read from.
    read: [u8; 2048],
    /// How many words of the cache the processor was told are code.
    told: usize,
}

impl Made {
    fn new() -> Option<Made> {
        let (cache, tables) = (Seen::new(CACHE_SIZE as usize)?, Seen::new(TABLES_SIZE)?);
        let translations = unsafe { Translations::new(cache.at as *mut u32, tables.at as *mut u32) };
        Some(Made { translations, cache, tables, read: [0; 2048], told: 0 })
    }

    /// The same, apart from now on: every place in it is where it was, since the
    /// guest's stack holds places in it.
    fn copied(&self) -> Option<Made> {
        let (cache, tables) = (Seen::new(self.cache.len)?, Seen::new(self.tables.len)?);
        unsafe {
            std::ptr::copy_nonoverlapping(self.cache.at as *const u8, cache.at as *mut u8, self.translations.used() * 4);
            for page in (0..GUEST_HI).step_by(PAGE as usize).filter(|&page| has(&self.read, page)) {
                for table in [0, GUEST_HI as usize] {
                    let at = page as usize + table;
                    std::ptr::copy_nonoverlapping((self.tables.at + at) as *const u8, (tables.at + at) as *mut u8, PAGE as usize);
                }
            }
        }
        let translations = unsafe { self.translations.copied(cache.at as *mut u32, tables.at as *mut u32) };
        Some(Made { translations, cache, tables, read: self.read, told: 0 })
    }
}

fn has(bits: &[u8; 2048], page: u32) -> bool {
    bits[(page >> 19) as usize] >> (page >> 16 & 7) & 1 == 1
}

fn put(bits: &mut [u8; 2048], page: u32, on: bool) {
    let (byte, bit) = (&mut bits[(page >> 19) as usize], 1 << (page >> 16 & 7));
    if on { *byte |= bit } else { *byte &= !bit }
}

/// Why the last run ended.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Left {
    SystemCall,
    Elsewhere,
    /// It ran long enough.
    Slice,
}

/// What a signal's handler found.
#[derive(Clone, Copy)]
enum Signalled {
    Nothing,
    /// The guest jumped or returned to one of its own addresses.
    RanTo(u32),
    /// An instruction could not finish: where, and what x30 and the lending
    /// were there.
    Cannot(u32, u8, Option<super::translate::Lending>),
    /// The guest ran long enough, and is where an instruction begins.
    Enough(u32, u8, Option<super::translate::Lending>),
}

pub(super) struct Sandbox<P> {
    context: Context,
    base: usize,
    whole: usize,
    memory: c_int,
    pages: P,
    /// Which of the guest's pages are mapped.
    here: [u8; 2048],
    made: Rc<UnsafeCell<Made>>,
    left: (Left, u32, u8),
    signalled: Signalled,
    before: *const Handled,
}

/// The part of a sandbox that the handler and the assembly's call reach, for
/// whatever its `Pages` is.
struct Handled {
    base: usize,
    sandbox: *mut c_void,
    asked: unsafe fn(*mut c_void) -> bool,
    faulted: unsafe fn(*mut c_void, c_int, usize, &mut libc::ucontext_t),
}

/// The sandbox that runs now. One at a time (direct.rs, `RUNNING`).
static NOW: AtomicPtr<Handled> = AtomicPtr::new(std::ptr::null_mut());

/// Translated code asked for something, or a handler sent it out: whether it
/// goes on, at `resume`.
extern "C" fn asked() -> u64 {
    let now = NOW.load(Ordering::Relaxed);
    unsafe { ((*now).asked)((*now).sandbox) as u64 }
}

struct Reader<'a, P> {
    sandbox: &'a mut Sandbox<P>,
    read: &'a mut [u8; 2048],
}

impl<P: Pages> Code for Reader<'_, P> {
    fn word(&mut self, at: u32) -> Option<u32> {
        if at % 4 != 0 || !(GUEST_LO..GUEST_HI).contains(&at) || !(has(&self.sandbox.here, at) || self.sandbox.brought(at)) {
            return None;
        }
        put(self.read, at, true);
        Some(unsafe { ((self.sandbox.base + at as usize) as *const u32).read_volatile() })
    }
}

impl<P: Pages> Sandbox<P> {
    /// A sandbox for the guest whose pages are in `memory`, a file, with the
    /// translations of another or its own.
    pub(super) fn new(memory: c_int, pages: P, made: Option<Rc<UnsafeCell<Made>>>) -> Option<Box<Sandbox<P>>> {
        let made = match made {
            Some(made) => made,
            None => Rc::new(UnsafeCell::new(Made::new()?)),
        };
        // 4 GiB at an address whose low half is zeros, with room that nothing is in on both sides.
        let whole = map(0, 3 * WHOLE, libc::PROT_NONE, libc::MAP_PRIVATE | libc::MAP_ANONYMOUS | libc::MAP_NORESERVE, -1, 0)?;
        let base = (whole + (1 << 20)).next_multiple_of(WHOLE);
        let context = unsafe { std::mem::zeroed() };
        let mut s = Box::new(Sandbox { context, base, whole, memory, pages, here: [0; 2048], made, left: (Left::Elsewhere, 0, 0), signalled: Signalled::Nothing, before: std::ptr::null() });
        let private = libc::MAP_PRIVATE | libc::MAP_ANONYMOUS | libc::MAP_FIXED;
        let ways = map(base, 4096, READ_WRITE, private, -1, 0)?;
        unsafe {
            (ways as *mut [usize; 4]).write([nautra_direct_way as *const () as usize; 4]);
            if libc::mprotect(ways as *mut c_void, 4096, libc::PROT_READ) != 0 {
                return None;
            }
        }
        map(base + BLOCK_AT, BLOCK_SIZE, READ_WRITE, private, -1, 0)?;
        s.sees()?;
        s.context.thread = (base + BLOCK_AT) as u64;
        s.context.base = base as u64;
        Some(s)
    }

    /// The translations are mapped where the guest runs them.
    fn sees(&mut self) -> Option<()> {
        let made = unsafe { &*self.made.get() };
        let shared = libc::MAP_SHARED | libc::MAP_FIXED | libc::MAP_NORESERVE;
        map(self.base + TABLES_AT, TABLES_SIZE, libc::PROT_READ, shared, made.tables.fd, 0)?;
        map(self.base + CACHE_AT as usize, CACHE_SIZE as usize, libc::PROT_READ | libc::PROT_EXEC, shared, made.cache.fd, 0)?;
        Some(())
    }

    /// The translations, for the sandbox of a child that is forked now.
    pub(super) fn made(&self) -> Rc<UnsafeCell<Made>> {
        self.made.clone()
    }

    pub(super) fn pages_mut(&mut self) -> &mut P {
        &mut self.pages
    }

    /// How many of the guest's instructions were translated, and into how many words.
    pub(super) fn counts(&self) -> (u64, usize) {
        let made = unsafe { &*self.made.get() };
        (made.translations.guest_words, made.translations.used())
    }

    fn block(&self, at: u32) -> *mut u64 {
        (self.base + BLOCK_AT + at as usize) as *mut u64
    }

    /// The guest's page that holds an address, mapped from the memory file if it
    /// has anything behind it. This runs in a signal's handler too.
    fn brought(&mut self, at: u32) -> bool {
        let page = at & !(PAGE - 1);
        // The first 4 KiB are the runtime's.
        let skip = if page == 0 { GUEST_LO } else { 0 };
        if !(GUEST_LO..GUEST_HI).contains(&at) {
            return false;
        }
        let Some(offset) = self.pages.place(page) else { return false };
        let mapped = map(self.base + (page + skip) as usize, (PAGE - skip) as usize, READ_WRITE, libc::MAP_SHARED | libc::MAP_FIXED, self.memory, offset + skip as u64).is_some();
        if mapped {
            put(&mut self.here, page, true);
        }
        mapped
    }

    /// The guest's pages between two addresses are no longer where they were,
    /// or are gone.
    pub(super) fn pages_changed(&mut self, from: u32, to: u32) {
        for page in (from & !(PAGE - 1)..to.min(GUEST_HI)).step_by(PAGE as usize) {
            if has(&self.here, page) {
                let skip = if page == 0 { GUEST_LO } else { 0 };
                let private = libc::MAP_PRIVATE | libc::MAP_ANONYMOUS | libc::MAP_FIXED | libc::MAP_NORESERVE;
                // Where even this cannot be done the old page must not stay.
                if map(self.base + (page + skip) as usize, (PAGE - skip) as usize, libc::PROT_NONE, private, -1, 0).is_none() {
                    unsafe { libc::munmap((self.base + (page + skip) as usize) as *mut c_void, (PAGE - skip) as usize) };
                }
                put(&mut self.here, page, false);
            }
        }
    }

    /// The guest's code between two addresses may have changed: translations of
    /// it are found no longer. Where others run the same translations and have
    /// not changed, this sandbox goes on with a copy. False when there is no
    /// memory for one.
    ///
    /// A branch that was already joined to a translation still reaches it: code
    /// that changes under a running program is not followed yet.
    pub(super) fn code_changed(&mut self, from: u32, to: u32) -> bool {
        let to = to.min(GUEST_HI);
        let pages = || (from & !(PAGE - 1)..to).step_by(PAGE as usize);
        if !pages().any(|page| has(unsafe { &(*self.made.get()).read }, page)) {
            return true;
        }
        if Rc::strong_count(&self.made) > 1 {
            let Some(copy) = unsafe { &*self.made.get() }.copied() else { return false };
            self.made = Rc::new(UnsafeCell::new(copy));
            if self.sees().is_none() {
                return false;
            }
        }
        let made = unsafe { &mut *self.made.get() };
        for page in pages() {
            if has(&made.read, page) {
                let (lo, hi) = (page.max(from), (page + PAGE).min(to));
                made.translations.forget(lo, hi);
                if lo == page && hi == page + PAGE {
                    put(&mut made.read, page, false);
                }
            }
        }
        true
    }

    /// The place of a guest instruction's translation, ready to run.
    fn translated(&mut self, at: u32, mode: u8) -> Option<u32> {
        let made = unsafe { &mut *self.made.get() };
        let place = made.translations.translate(&mut Reader { sandbox: self, read: &mut made.read }, at, mode)?;
        self.tell();
        Some(place)
    }

    /// The processor is told of the code made since it last was.
    fn tell(&mut self) {
        let made = unsafe { &mut *self.made.get() };
        let used = made.translations.used();
        if used > made.told {
            self.flush(made.told, used);
            made.told = used;
        }
    }

    fn flush(&self, from: usize, to: usize) {
        let at = |word: usize| self.base + CACHE_AT as usize + word * 4;
        unsafe {
            let sizes: usize;
            asm!("mrs {}, ctr_el0", out(reg) sizes, options(nomem, nostack));
            let (data, code) = (4 << (sizes >> 16 & 15), 4 << (sizes & 15));
            for line in (at(from) & !(data - 1)..at(to)).step_by(data) {
                asm!("dc cvau, {}", in(reg) line, options(nostack));
            }
            asm!("dsb ish", options(nostack));
            for line in (at(from) & !(code - 1)..at(to)).step_by(code) {
                asm!("ic ivau, {}", in(reg) line, options(nostack));
            }
            asm!("dsb ish", "isb", options(nostack));
        }
    }

    fn leave(&mut self, why: Left, at: u32, mode: u8) -> bool {
        self.left = (why, at, mode);
        false
    }

    /// What translated code asked for when it left through a way out, or what a
    /// handler found. True when it goes on.
    fn answered(&mut self) -> bool {
        let made = self.made.get();
        let place = if self.context.reason == 1 {
            let found = std::mem::replace(&mut self.signalled, Signalled::Nothing);
            match found {
                Signalled::Nothing => return self.leave(Left::Elsewhere, 0, 0),
                Signalled::RanTo(at) => match self.translated(at, 0) {
                    Some(place) => place,
                    None => return self.leave(Left::Elsewhere, at, 0),
                },
                Signalled::Cannot(at, mode, lending) | Signalled::Enough(at, mode, lending) => {
                    // What the block was lent goes back.
                    if let Some(l) = lending {
                        for k in 0..l.n {
                            let lent = l.lent[k] as usize;
                            unsafe {
                                self.block(home_of(l.kept[k] as u32)).write(self.context.general[lent]);
                                self.context.general[lent] = self.block(SPILL + 8 * k as u32).read();
                            }
                        }
                    }
                    return self.leave(if matches!(found, Signalled::Enough(..)) { Left::Slice } else { Left::Elsewhere }, at, mode);
                }
            }
        } else {
            let word = (self.context.link as usize).wrapping_sub(self.base + CACHE_AT as usize) / 4;
            // Only a way out can call the runtime, so there always is one.
            let Some(way) = (unsafe { (*made).translations.way_at(word) }) else { return self.leave(Left::Elsewhere, 0, 0) };
            match way.to {
                To::System => return self.leave(Left::SystemCall, way.target, way.mode),
                To::Elsewhere => return self.leave(Left::Elsewhere, way.target, way.mode),
                To::Address => {
                    let Some(place) = self.translated(way.target, way.mode) else { return self.leave(Left::Elsewhere, way.target, way.mode) };
                    // From now on the branch goes there itself.
                    let site = unsafe { (*made).translations.join(&way, place) };
                    self.flush(site, site + 1);
                    place
                }
                To::Register => {
                    let held = if has_home(way.reg as u32) { unsafe { self.block(home_of(way.reg as u32)).read() } } else { self.context.general[way.reg as usize] };
                    if way.call {
                        self.context.general[30] = self.base as u64 + way.back as u64;
                    }
                    let mode = if way.call { 0 } else { way.mode };
                    match self.to_run(held as u32, mode) {
                        Some(place) => place,
                        None => return self.leave(Left::Elsewhere, held as u32, mode),
                    }
                }
            }
        };
        self.context.resume = self.base as u64 + place as u64;
        true
    }

    /// Where to run for a place the guest names: one of its own addresses, or
    /// one in translated code, which its return addresses are.
    fn to_run(&mut self, at: u32, mode: u8) -> Option<u32> {
        if self.is_made(at) { Some(at) } else { self.translated(at, mode) }
    }

    /// The place is in translated code.
    fn is_made(&self, at: u32) -> bool {
        at % 4 == 0 && at >= CACHE_AT && ((at - CACHE_AT) / 4) as usize >= 16 && (((at - CACHE_AT) / 4) as usize) < unsafe { (*self.made.get()).translations.used() }
    }

    /// Runs from the registers until the guest makes a system call (they then
    /// say so, with pc after it) or reaches something that cannot run here. It
    /// answers how long that was, as a count of instructions that is an
    /// estimate; 0 when nothing ran: the instruction at pc is the kernel's.
    pub(super) fn run(&mut self, r: &mut [u64; REGISTERS], budget: i64) -> i64 {
        ready();
        // An address in translated code may have been another sandbox's, whose
        // translations these were: its low half is what it is here.
        let pc = r[PC] as u32;
        if r[PC] >> 32 != 0 && !self.is_made(pc) {
            return 0;
        }
        // x30 is kept as data unless it is a return address.
        let mode = !self.is_made(r[30] as u32) as u8;
        let Some(place) = self.to_run(pc, mode) else { return 0 };
        self.tell();
        // Translated code after a call runs the first way whatever x30 holds.
        for g in 0..31u32 {
            let h = host_of(g);
            if has_home(h) {
                unsafe { self.block(home_of(h)).write(r[g as usize]) };
            } else {
                self.context.general[h as usize] = r[g as usize];
            }
        }
        unsafe {
            self.block(HOME_LINK).write(r[30]);
            self.block(THREAD_POINTER).write(r[TLS]);
        }
        // x30 and the stack pointer are places in the sandbox, as the verifier counts on.
        self.context.general[30] = self.base as u64 + (r[30] as u32) as u64;
        self.context.sp = self.base as u64 + (r[31] as u32) as u64;
        self.context.nzcv = (r[FLAGS] & 15) << 28;
        self.context.vectors.copy_from_slice(&r[VECTORS..]);
        self.context.resume = self.base as u64 + place as u64;
        self.signalled = Signalled::Nothing;
        let me: *mut Sandbox<P> = self;
        let handled = Handled { base: self.base, sandbox: me.cast(), asked: |s| unsafe { (*s.cast::<Sandbox<P>>()).answered() }, faulted: |s, sig, at, uc| unsafe { (*s.cast::<Sandbox<P>>()).faulted(sig, at, uc) } };
        let began = std::time::Instant::now();
        unsafe {
            let (fpcr, fpsr): (u64, u64);
            (*me).before = &handled;
            THREAD.store(libc::gettid(), Ordering::Relaxed);
            ENTRIES.fetch_add(1, Ordering::Relaxed);
            NOW.store((&raw const handled).cast_mut(), Ordering::SeqCst);
            if RESTING.swap(false, Ordering::SeqCst) {
                wake();
            }
            asm!("mrs {}, fpcr", "mrs {}, fpsr", "msr fpcr, {}", "msr fpsr, {}", out(reg) fpcr, out(reg) fpsr, in(reg) r[FPCR], in(reg) r[FPSR]);
            nautra_direct_enter(&raw mut (*me).context);
            asm!("mrs {}, fpcr", "mrs {}, fpsr", "msr fpcr, {}", "msr fpsr, {}", out(reg) r[FPCR], out(reg) r[FPSR], in(reg) fpcr, in(reg) fpsr);
            NOW.store(std::ptr::null_mut(), Ordering::SeqCst);
            (*me).before = std::ptr::null();
        }
        let took = began.elapsed();
        let (why, at, mode) = self.left;
        for g in 0..30u32 {
            let h = host_of(g);
            r[g as usize] = if has_home(h) { unsafe { self.block(home_of(h)).read() } } else { self.context.general[h as usize] };
        }
        r[30] = if mode == 1 { unsafe { self.block(HOME_LINK).read() } } else { self.context.general[30] };
        r[31] = self.context.sp - self.base as u64;
        r[FLAGS] = self.context.nzcv >> 28 & 15;
        r[TLS] = unsafe { self.block(THREAD_POINTER).read() };
        r[VECTORS..].copy_from_slice(&self.context.vectors);
        r[PC] = at as u64;
        if why == Left::SystemCall {
            r[STOP] = SYSTEM_CALL;
            r[DETAIL] = 0;
        } else if why == Left::Slice {
            return budget.max(1);
        } else if at == pc {
            return 0;
        }
        // About two instructions a nanosecond, which is all that is known of how many ran.
        (took.as_nanos() as i64 * 2).clamp(1, budget.max(1))
    }

    /// In a signal's handler: translated code faulted at an address.
    fn faulted(&mut self, sig: c_int, address: usize, uc: &mut libc::ucontext_t) {
        let m = &mut uc.uc_mcontext;
        let at = (m.pc as usize - self.base) as u32;
        let word = (at.wrapping_sub(CACHE_AT) / 4) as usize;
        let made = unsafe { &*self.made.get() };
        if sig == ENOUGH {
            // Only where an instruction's translation begins is the guest all there; at
            // another place it goes on, and is asked again shortly.
            if at >= CACHE_AT && word < made.translations.used() {
                if let Some((from, mode, lending, _)) = made.translations.origin(word).filter(|&(_, _, _, start)| start == word) {
                    self.signalled = Signalled::Enough(from, mode, lending);
                    m.pc = nautra_direct_signal as *const () as u64;
                }
            }
            return;
        }
        if at < CACHE_AT || word >= made.translations.used() {
            self.signalled = Signalled::RanTo(at);
        } else {
            // A page of the guest's that is not here yet: brought, and the instruction runs again.
            let to = address.wrapping_sub(self.base);
            if matches!(sig, libc::SIGSEGV | libc::SIGBUS) && to < GUEST_HI as usize && !has(&self.here, to as u32) && self.brought(to as u32) {
                return;
            }
            self.signalled = match made.translations.origin(word) {
                Some((from, mode, lending, start)) => {
                    self.undone(&made.translations, m, start, word);
                    Signalled::Cannot(from, mode, lending)
                }
                None => Signalled::Nothing,
            };
        }
        m.pc = nautra_direct_signal as *const () as u64;
    }

    /// An instruction that cannot finish has, on its way there, moved the stack
    /// pointer or saved below it the registers it borrowed. The words of its
    /// translation that ran say which, and all of it is put back: the guest's
    /// registers are then what they were before the instruction.
    fn undone(&self, t: &Translations, m: &mut libc::mcontext_t, from: usize, to: usize) {
        let (mut moved, mut saved) = (0i64, [None::<i64>; 32]);
        for at in from..to {
            let w = t.word(at);
            if w >> 5 & 31 != 31 {
                continue;
            }
            let (a, b) = ((w & 31) as usize, (w >> 10 & 31) as usize);
            let pair = (((w >> 15 & 0x7f) as i64 ^ 0x40) - 0x40) * 8;
            let one = ((w >> 12 & 0x1ff) as i64 ^ 0x100) - 0x100;
            match (w & 0xffc0_0000, w & 0xffe0_0c00) {
                (0xa980_0000, _) => {
                    moved += pair;
                    (saved[a], saved[b]) = (Some(moved), Some(moved + 8));
                }
                (0xa900_0000, _) => (saved[a], saved[b]) = (Some(moved + pair), Some(moved + pair + 8)),
                (_, 0xf800_0c00) => {
                    moved += one;
                    saved[a] = Some(moved);
                }
                (0xf900_0000, _) => saved[a] = Some(moved + (w >> 10 & 0xfff) as i64 * 8),
                (0xa8c0_0000, _) => {
                    (saved[a], saved[b]) = (None, None);
                    moved += pair;
                }
                (0xa940_0000, _) => (saved[a], saved[b]) = (None, None),
                (_, 0xf840_0400) => {
                    saved[a] = None;
                    moved += one;
                }
                (0xf940_0000, _) => saved[a] = None,
                _ => {}
            }
        }
        let was = m.sp as i64 - moved;
        for (reg, at) in saved.iter().enumerate().take(31) {
            if let Some(at) = at {
                let at = (was + at) as usize;
                let from_base = at.wrapping_sub(self.base);
                if (GUEST_LO as usize..=GUEST_HI as usize - 8).contains(&from_base) && has(&self.here, from_base as u32) {
                    m.regs[reg] = unsafe { (at as *const u64).read_unaligned() };
                }
            }
        }
        m.sp = was as u64;
    }
}

impl<P> Drop for Sandbox<P> {
    fn drop(&mut self) {
        unsafe { libc::munmap(self.whole as *mut c_void, 3 * WHOLE) };
    }
}

/// How long a guest may compute before it is sent out: at least one, at most two of these.
const TICK: Duration = Duration::from_millis(5);
/// How soon it is asked again when it was in the middle of an instruction.
const AGAIN: Duration = Duration::from_micros(100);
/// What it is asked with: a signal that does nothing where nobody handles it.
const ENOUGH: c_int = libc::SIGURG;

/// The thread the guest is on, how often guests were entered, and whether the
/// thread that watches them rests.
static THREAD: AtomicI32 = AtomicI32::new(0);
static ENTRIES: AtomicU64 = AtomicU64::new(0);
static RESTING: AtomicBool = AtomicBool::new(false);
static WATCHER: OnceLock<std::thread::Thread> = OnceLock::new();

#[cold]
fn wake() {
    if let Some(watcher) = WATCHER.get() {
        watcher.unpark();
    }
}

/// Watches the guest that runs, and rests once none has run for a while.
fn tick() {
    let (mut seen, mut idle) = (0, 0);
    loop {
        std::thread::sleep(TICK);
        let entries = ENTRIES.load(Ordering::Relaxed);
        if entries != seen {
            (seen, idle) = (entries, 0);
            continue;
        }
        while !NOW.load(Ordering::SeqCst).is_null() && ENTRIES.load(Ordering::Relaxed) == seen {
            idle = 0;
            unsafe { libc::syscall(libc::SYS_tgkill, libc::getpid(), THREAD.load(Ordering::Relaxed), ENOUGH) };
            std::thread::sleep(AGAIN);
        }
        idle += 1;
        if idle > 20 {
            RESTING.store(true, Ordering::SeqCst);
            // A guest entered just before that did not see it.
            while RESTING.load(Ordering::SeqCst) && NOW.load(Ordering::SeqCst).is_null() {
                std::thread::park();
            }
            RESTING.store(false, Ordering::SeqCst);
            idle = 0;
        }
    }
}

static SIGNALS: [c_int; 5] = [libc::SIGSEGV, libc::SIGBUS, libc::SIGILL, libc::SIGTRAP, ENOUGH];
static mut BEFORE_US: [std::mem::MaybeUninit<libc::sigaction>; 5] = [const { std::mem::MaybeUninit::zeroed() }; 5];

extern "C" fn on_signal(sig: c_int, info: *mut libc::siginfo_t, uc: *mut c_void) {
    let now = NOW.load(Ordering::Relaxed);
    let context = unsafe { &mut *uc.cast::<libc::ucontext_t>() };
    let pc = context.uc_mcontext.pc as usize;
    if !now.is_null() {
        let now = unsafe { &*now };
        if pc >= now.base && pc - now.base < WHOLE {
            return unsafe { (now.faulted)(now.sandbox, sig, (*info).si_addr() as usize, context) };
        }
        if pc == nautra_direct_pop as *const () as usize {
            context.uc_mcontext.pc += 4;
            return;
        }
    }
    // Not ours: whoever handled this signal before does.
    let Some(k) = SIGNALS.iter().position(|&s| s == sig) else { return };
    let old = unsafe { (*(&raw const BEFORE_US))[k].assume_init() };
    match old.sa_sigaction {
        libc::SIG_IGN => {}
        libc::SIG_DFL if sig == ENOUGH => {}
        libc::SIG_DFL => unsafe {
            libc::signal(sig, libc::SIG_DFL);
            libc::raise(sig);
        },
        handler if old.sa_flags & libc::SA_SIGINFO != 0 => unsafe {
            std::mem::transmute::<usize, extern "C" fn(c_int, *mut libc::siginfo_t, *mut c_void)>(handler)(sig, info, uc)
        },
        handler => unsafe { std::mem::transmute::<usize, extern "C" fn(c_int)>(handler)(sig) },
    }
}

/// The handlers are set, once, and this thread has a stack for them: the
/// guest's may be anything.
fn ready() {
    thread_local!(static STACK: () = {
        unsafe {
            let mut has: libc::stack_t = std::mem::zeroed();
            if libc::sigaltstack(std::ptr::null(), &mut has) != 0 || has.ss_flags & libc::SS_DISABLE != 0 || has.ss_size < 65536 {
                const SIZE: usize = 1 << 20;
                if let Some(at) = map(0, SIZE, READ_WRITE, libc::MAP_PRIVATE | libc::MAP_ANONYMOUS, -1, 0) {
                    libc::sigaltstack(&libc::stack_t { ss_sp: at as *mut c_void, ss_flags: 0, ss_size: SIZE }, std::ptr::null_mut());
                }
            }
        }
    });
    STACK.with(|_| {});
    static HANDLERS: Once = Once::new();
    HANDLERS.call_once(|| {
        for (k, &sig) in SIGNALS.iter().enumerate() {
            unsafe {
                let mut ours: libc::sigaction = std::mem::zeroed();
                ours.sa_sigaction = on_signal as *const () as usize;
                ours.sa_flags = libc::SA_SIGINFO | libc::SA_ONSTACK | if sig == ENOUGH { libc::SA_RESTART } else { libc::SA_NODEFER };
                libc::sigemptyset(&mut ours.sa_mask);
                libc::sigaction(sig, &ours, (*(&raw mut BEFORE_US))[k].as_mut_ptr());
            }
        }
        if let Ok(watcher) = std::thread::Builder::new().name("nautra-direct".into()).spawn(tick) {
            let _ = WATCHER.set(watcher.thread().clone());
        }
    });
}

/// This can run at all: the sandbox is laid out for pages of 4 KiB.
pub(super) fn available() -> bool {
    unsafe { libc::sysconf(libc::_SC_PAGESIZE) == 4096 }
}
