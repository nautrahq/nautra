// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.
//!
//! An experiment, asked for with `NAUTRA_KERNEL_NATIVE=1` and there only on
//! Linux on arm64: a guest's code is run on the processor itself, every block
//! of it translated into the form the LFI verifier takes and verified before it
//! runs (direct_translate.rs, direct_verify.rs, direct_sandbox.rs), where it
//! is otherwise translated to WebAssembly. Its system calls go to the kernel as before, and so does every
//! instruction that cannot be run that way.
//!
//! The kernel's memory is then a file that is only in memory, and not pages
//! of nobody's: the frames the kernel keeps for its guests are in that memory
//! (kernel/src/frames.almd), and a guest's sandbox maps its pages from the
//! file, so the kernel and the guest read and write the same bytes.
//!
//! One address space of a guest's is one sandbox. The kernel numbers its
//! spaces (kernel/src/pages.almd, `numbered`), keeps in each a count of the
//! pages that gave their frames back and the last 64 of them, and says when a
//! space is gone.

use std::collections::HashMap;
#[cfg(target_os = "linux")]
use std::ffi::c_void;
use std::os::raw::c_int;
use std::sync::{Arc, Mutex};

use wasmtime::{Caller, Error, LinearMemory, Linker, Memory, MemoryCreator, MemoryRequest};

use super::translated::{block, frames, memory};
use super::ModuleCtx;

#[cfg(all(target_os = "linux", target_arch = "aarch64"))]
#[path = "direct_arm64.rs"]
mod arm64;
#[cfg(all(target_os = "linux", target_arch = "aarch64"))]
#[path = "direct_rewrite.rs"]
mod rewrite;
#[cfg(all(target_os = "linux", target_arch = "aarch64"))]
#[path = "direct_sandbox.rs"]
mod sandbox;
#[cfg(all(target_os = "linux", target_arch = "aarch64"))]
#[path = "direct_translate.rs"]
mod translate;
#[cfg(all(target_os = "linux", target_arch = "aarch64"))]
#[path = "direct_verify.rs"]
mod verify;

/// Where no guest can run this way: there is never a sandbox.
#[cfg(not(all(target_os = "linux", target_arch = "aarch64")))]
mod sandbox {
    pub(super) const REGISTERS: usize = 128;

    pub(super) trait Pages {
        fn place(&self, page: u32) -> Option<u64>;
    }

    pub(super) struct Sandbox<P>(P);

    impl<P: Pages> Sandbox<P> {
        pub(super) fn new(_memory: i32, pages: P, _made: Option<()>) -> Option<Box<Sandbox<P>>> {
            let _ = pages.place(0);
            None
        }
        pub(super) fn made(&self) {}
        pub(super) fn pages_mut(&mut self) -> &mut P {
            &mut self.0
        }
        pub(super) fn counts(&self) -> (u64, usize) {
            (0, 0)
        }
        pub(super) fn pages_changed(&mut self, _from: u32, _to: u32) {}
        pub(super) fn code_changed(&mut self, _from: u32, _to: u32) -> bool {
            true
        }
        pub(super) fn run(&mut self, _registers: &mut [u64; REGISTERS], _budget: i64) -> i64 {
            0
        }
    }

    pub(super) fn available() -> bool {
        false
    }
}

use sandbox::{Pages, Sandbox, REGISTERS};

/// Where a space's bytes keep its number, how many of its pages gave their
/// frames back, and which the last of them were (kernel/src/pages.almd).
const IDENT: usize = 2064;
const CHANGES: usize = 2072;
const CHANGED: usize = 2080;
/// The top table of a space's pages, whose first word is where the table of
/// its first 4 GiB starts.
const TOP: usize = 65536;
/// What a sandbox has for the guest: its first GiB.
const REACH: u32 = 1 << 30;

/// The run asked for this, and it can be done here.
pub(super) fn wanted() -> bool {
    std::env::var("NAUTRA_KERNEL_NATIVE").as_deref() == Ok("1") && sandbox::available()
}

/// The memories that are files: where each starts, and its file.
static BACKED: Mutex<Vec<(usize, c_int)>> = Mutex::new(Vec::new());

/// One thread at a time is in the translator.
static RUNNING: Mutex<()> = Mutex::new(());

/// The file behind the memory that starts at `whole`, if it is one of these.
pub(super) fn backing(whole: usize) -> Option<c_int> {
    let backed = BACKED.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    backed.iter().find(|(at, _)| *at == whole).map(|(_, fd)| *fd)
}

/// A memory that is a file in memory, mapped shared: all of what it may grow
/// to is reserved at once and nothing of it is readable until it has grown
/// that far, with room nothing is in before it and after.
struct Shared {
    map: usize,
    whole: usize,
    base: usize,
    room: usize,
    size: usize,
    fd: c_int,
}

#[cfg(target_os = "linux")]
impl Shared {
    fn new(minimum: usize, room: usize, guard: usize) -> Result<Shared, Error> {
        let failed = |what: &str| Error::msg(format!("the kernel's memory as a file: {what}: {}", std::io::Error::last_os_error()));
        let whole = guard + room + guard;
        unsafe {
            let map = libc::mmap(std::ptr::null_mut(), whole, libc::PROT_NONE, libc::MAP_PRIVATE | libc::MAP_ANONYMOUS | libc::MAP_NORESERVE, -1, 0);
            if map == libc::MAP_FAILED {
                return Err(failed("no room for it"));
            }
            let fd = libc::memfd_create(c"nautra-kernel".as_ptr(), libc::MFD_CLOEXEC);
            let mut made = Shared { map: map as usize, whole, base: map as usize + guard, room, size: 0, fd };
            if fd < 0 || libc::ftruncate(fd, room as libc::off_t) != 0 {
                return Err(failed("no file"));
            }
            if libc::mmap(made.base as *mut c_void, room, libc::PROT_NONE, libc::MAP_SHARED | libc::MAP_FIXED, fd, 0) == libc::MAP_FAILED {
                return Err(failed("the file cannot be mapped"));
            }
            made.grow(minimum)?;
            BACKED.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).push((made.base, fd));
            Ok(made)
        }
    }

    fn grow(&mut self, to: usize) -> Result<(), Error> {
        if to > self.room {
            return Err(Error::msg("the kernel's memory cannot grow that far"));
        }
        if to > self.size && unsafe { libc::mprotect((self.base + self.size) as *mut c_void, to - self.size, libc::PROT_READ | libc::PROT_WRITE) } != 0 {
            return Err(Error::msg(format!("the kernel's memory cannot grow: {}", std::io::Error::last_os_error())));
        }
        self.size = self.size.max(to);
        Ok(())
    }
}

#[cfg(target_os = "linux")]
impl Drop for Shared {
    fn drop(&mut self) {
        BACKED.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).retain(|(at, _)| *at != self.base);
        unsafe {
            libc::munmap(self.map as *mut c_void, self.whole);
            if self.fd >= 0 {
                libc::close(self.fd);
            }
        }
    }
}

#[cfg(not(target_os = "linux"))]
impl Shared {
    fn new(_minimum: usize, _room: usize, _guard: usize) -> Result<Shared, Error> {
        Err(Error::msg("the kernel's memory is a file only on Linux"))
    }

    fn grow(&mut self, _to: usize) -> Result<(), Error> {
        Err(Error::msg("the kernel's memory is a file only on Linux"))
    }
}

unsafe impl LinearMemory for Shared {
    fn byte_size(&self) -> usize {
        self.size
    }

    fn byte_capacity(&self) -> usize {
        self.room
    }

    fn grow_to(&mut self, new_size: usize) -> Result<(), Error> {
        self.grow(new_size)
    }

    fn as_ptr(&self) -> *mut u8 {
        self.base as *mut u8
    }
}

struct Files;

unsafe impl MemoryCreator for Files {
    fn new_memory(&self, request: &MemoryRequest<'_>) -> Result<Box<dyn LinearMemory>, Error> {
        let room = request.reserved_size_in_bytes().max(request.minimum());
        Ok(Box::new(Shared::new(request.minimum(), room, request.guard_size_in_bytes())?))
    }
}

/// What makes the memories of an engine whose kernel runs its guests this way.
pub(super) fn memories() -> Arc<dyn MemoryCreator> {
    Arc::new(Files)
}

/// The bytes of a memory that is a file become zeros that hold no memory: the
/// pages wholly inside are cut out of the file, which every mapping of them
/// then reads as zeros, and the rest is written.
#[cfg(target_os = "linux")]
pub(super) fn emptied(fd: c_int, data: &mut [u8], from: usize, to: usize) {
    let page = usize::try_from(unsafe { libc::sysconf(libc::_SC_PAGESIZE) }).unwrap_or(65536);
    let (inner, end) = (from.next_multiple_of(page), to / page * page);
    let cut = inner < end && unsafe { libc::fallocate(fd, libc::FALLOC_FL_PUNCH_HOLE | libc::FALLOC_FL_KEEP_SIZE, inner as libc::off_t, (end - inner) as libc::off_t) } == 0;
    if cut {
        data[from..inner].fill(0);
        data[end..to].fill(0);
    } else {
        data[from..to].fill(0);
    }
}

#[cfg(not(target_os = "linux"))]
pub(super) fn emptied(_fd: c_int, data: &mut [u8], from: usize, to: usize) {
    data[from..to].fill(0);
}

/// How far into the block of frames a frame may start, for every frame to
/// start where a page of the file does: the kernel is told when it makes the
/// block (kernel/src/frames.almd, `widened`).
pub(super) fn pad(frames: i32) -> i64 {
    let starts = frames as u32 as usize + super::translated::PAYLOAD;
    ((65536 - starts % 65536) % 65536) as i64
}

/// What the function that answers where a page is reads: the kernel's memory,
/// where in it the space's bytes are, and where the frames are. It is read in
/// a signal's handler, while the guest runs and the kernel does not.
#[derive(Clone, Copy)]
struct View {
    memory: *const u8,
    table: usize,
    table_len: usize,
    frames: usize,
    frames_len: usize,
}

impl Pages for View {
    fn place(&self, page: u32) -> Option<u64> {
        let word = |at: usize| -> i64 {
            if at.checked_add(8).is_none_or(|end| end > self.table_len) {
                return 0;
            }
            unsafe { std::ptr::read_unaligned(self.memory.add(self.table + at) as *const i64) }
        };
        let lower = word(TOP);
        if lower <= 0 {
            return None;
        }
        let frame = word(lower as usize + (page as usize >> 16) * 8);
        if frame <= 0 || frame as usize + 65536 > self.frames_len {
            return None;
        }
        let at = self.frames + frame as usize;
        (at % 65536 == 0).then_some(at as u64)
    }
}

struct Space {
    sandbox: Box<Sandbox<View>>,
    /// How many of its pages had given their frames back when it last ran.
    seen: i64,
    /// Which code the kernel said it runs (kernel/src/jit.almd, `space`).
    code: i64,
    /// How many times it was entered.
    entered: u64,
}

/// The sandboxes of one kernel, by the numbers it gave its spaces.
#[derive(Default)]
pub(super) struct Direct {
    spaces: HashMap<i64, Space>,
    /// Children that were forked and have not run yet.
    children: HashMap<i64, Child>,
    /// The memory file of the kernel, once a space ran.
    file: Option<c_int>,
}

/// What a child goes on with: its parent's code, as it was at the fork. Its
/// return addresses are places in it.
struct Child {
    sandbox: Box<Sandbox<View>>,
    code: i64,
}

// The sandboxes are reached only through the store they belong to.
unsafe impl Send for Direct {}

impl Space {
    /// The sandbox is closed; with NAUTRA_KERNEL_NATIVE_STATS a line on stderr
    /// says first how much was translated in it.
    fn closed(self, ident: i64) {
        if std::env::var_os("NAUTRA_KERNEL_NATIVE_STATS").is_some() {
            let (guest, words) = self.sandbox.counts();
            eprintln!("[direct] space {ident}: entered {} times; its code: {guest} guest instructions translated, {words} words of cache", self.entered);
        }
    }
}

impl Drop for Direct {
    fn drop(&mut self) {
        let _one = RUNNING.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        for (ident, space) in self.spaces.drain() {
            space.closed(ident);
        }
    }
}

fn long(data: &[u8], at: usize) -> i64 {
    data.get(at..at + 8).map_or(0, |b| i64::from_le_bytes([b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7]]))
}

/// The guest whose space's bytes are the block `m` runs on the processor from
/// the registers those bytes begin with. It answers about how many
/// instructions ran; 0 when none did, and the one at pc is the kernel's to run;
/// -1 when this cannot be done at all.
fn entered(caller: &mut Caller<'_, ModuleCtx>, memory: Memory, code: i64, m: i32, budget: i64) -> i64 {
    let whole = memory.data_ptr(&*caller) as usize;
    let Some(fd) = backing(whole) else { return -1 };
    let (frames_at, frames_len) = frames(caller, memory);
    let (data, ctx) = memory.data_and_store_mut(&mut *caller);
    let Some((table, table_len)) = block(data, m) else { return -1 };
    if table_len < TOP + 8 || frames_len == 0 {
        return -1;
    }
    let (ident, changes) = (long(data, table + IDENT), long(data, table + CHANGES));
    let _one = RUNNING.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    let view = View { memory: whole as *const u8, table, table_len, frames: frames_at, frames_len };
    ctx.direct.file = Some(fd);
    // Without translated code the kernel does not number the code either, and
    // programs could not be told apart by it.
    if code <= 0 {
        return -1;
    }
    let child = ctx.direct.children.remove(&ident);
    let space = match ctx.direct.spaces.entry(ident) {
        std::collections::hash_map::Entry::Occupied(had) => had.into_mut(),
        std::collections::hash_map::Entry::Vacant(none) => {
            let (sandbox, code) = match child {
                Some(child) => (Some(child.sandbox), child.code),
                None => (Sandbox::new(fd, view, None), code),
            };
            let Some(sandbox) = sandbox else { return -1 };
            none.insert(Space { sandbox, seen: 0, code, entered: 0 })
        }
    };
    *space.sandbox.pages_mut() = view;
    // Pages that gave their frames back since it last ran are in the sandbox
    // no longer, and what was translated from them is found no longer.
    let missed = changes - space.seen;
    let mut kept = true;
    if !(0..=64).contains(&missed) {
        space.sandbox.pages_changed(0, REACH);
        kept = space.sandbox.code_changed(0, REACH);
    } else {
        for k in space.seen..changes {
            let page = long(data, table + CHANGED + (k & 63) as usize * 8);
            if (0..REACH as i64).contains(&page) {
                space.sandbox.pages_changed(page as u32, page as u32 + 65536);
                kept &= space.sandbox.code_changed(page as u32, page as u32 + 65536);
            }
        }
    }
    space.seen = changes;
    space.entered += 1;
    if space.code != code {
        kept &= space.sandbox.code_changed(0, REACH);
        space.code = code;
    }
    if !kept {
        return -1;
    }
    // The registers go in and out as words that start where a word may: the
    // block they are in starts anywhere.
    let mut registers = [0u64; REGISTERS];
    let Some(kept) = data.get_mut(table..table + REGISTERS * 8) else { return -1 };
    for (word, bytes) in registers.iter_mut().zip(kept.chunks_exact(8)) {
        *word = u64::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7]]);
    }
    let ran = space.sandbox.run(&mut registers, budget);
    for (word, bytes) in registers.iter().zip(kept.chunks_exact_mut(8)) {
        bytes.copy_from_slice(&word.to_le_bytes());
    }
    ran
}

/// The kernel says the code of one of its spaces changed between two
/// addresses (kernel/src/jit.almd, `clear`): what was translated from there
/// is found no longer, in every sandbox that runs that code.
pub(super) fn cleared(direct: &mut Direct, code: i64, lo: i64, hi: i64) {
    if direct.spaces.is_empty() || hi <= lo || lo >= REACH as i64 {
        return;
    }
    let _one = RUNNING.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    let (lo, hi) = (lo.max(0) as u32, hi.min(REACH as i64) as u32);
    for space in direct.spaces.values_mut().filter(|space| space.code == code) {
        if !space.sandbox.code_changed(lo, hi) {
            // No memory to go on apart from the others: it is as if all its code
            // were new, which the next entry finds and refuses.
            space.code = -1;
        }
    }
}

/// The kernel made one space a copy of another.
fn forked(direct: &mut Direct, parent: i64, child: i64) -> i64 {
    let (Some(fd), Some(space)) = (direct.file, direct.spaces.get_mut(&parent)) else { return 0 };
    let nowhere = View { memory: std::ptr::null(), table: 0, table_len: 0, frames: 0, frames_len: 0 };
    let Some(sandbox) = Sandbox::new(fd, nowhere, Some(space.sandbox.made())) else { return -1 };
    direct.children.insert(child, Child { sandbox, code: space.code });
    1
}

pub(super) fn add_to_linker(linker: &mut Linker<ModuleCtx>) -> Result<(), Error> {
    linker.func_wrap("nautra_kernel", "direct_enter", |mut caller: Caller<'_, ModuleCtx>, space: i64, m: i32, budget: i64| -> Result<i64, Error> {
        let memory = memory(&mut caller)?;
        Ok(entered(&mut caller, memory, space, m, budget))
    })?;
    linker.func_wrap("nautra_kernel", "direct_forked", |mut caller: Caller<'_, ModuleCtx>, parent: i64, child: i64| -> i64 {
        let _one = RUNNING.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        forked(&mut caller.data_mut().direct, parent, child)
    })?;
    linker.func_wrap("nautra_kernel", "direct_gone", |mut caller: Caller<'_, ModuleCtx>, ident: i64| -> i64 {
        caller.data_mut().direct.children.remove(&ident);
        match caller.data_mut().direct.spaces.remove(&ident) {
            Some(space) => {
                let _one = RUNNING.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
                space.closed(ident);
                1
            }
            None => 0,
        }
    })?;
    Ok(())
}
