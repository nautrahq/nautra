// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest. Judgment still here: a debugging print and two errors' wording (step 7).

use std::collections::{HashMap, HashSet};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{Receiver, TryRecvError};

use sha2::{Digest, Sha256};
use wasmtime::{Caller, Error, Extern, Func, Linker, Memory, Module, Ref, RefType, Table, TableType, TypedFunc};
use wasmtime_wasi::{clocks::WasiClocksView, p2::bindings::clocks::monotonic_clock::Host};

use super::compiled::{self, Mark};
use super::ModuleCtx;

type Entry = TypedFunc<(i32, i64, i64, i64, i64), i64>;

#[derive(Default, Clone, Copy)]
struct Quick(u64);

impl std::hash::Hasher for Quick {
    fn finish(&self) -> u64 {
        self.0
    }
    fn write(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.0 = (self.0.rotate_left(5) ^ b as u64).wrapping_mul(0x51_7c_c1_b7_27_22_0a_95);
        }
    }
    fn write_i64(&mut self, n: i64) {
        self.0 = (self.0.rotate_left(5) ^ n as u64).wrapping_mul(0x51_7c_c1_b7_27_22_0a_95);
    }
    fn write_u64(&mut self, n: u64) {
        self.write_i64(n as i64);
    }
}

type Fast<K, V> = HashMap<K, V, std::hash::BuildHasherDefault<Quick>>;

#[derive(Clone)]
struct Known {
    wasm: Mark,
    guest: Mark,
    k: i64,
    at: std::sync::Arc<Covered>,
}

#[derive(PartialEq)]
struct Covered {
    heads: Box<[u32]>,
    spans: Box<[(u32, u32)]>,
}

impl Covered {
    fn of(heads: &[i64], spans: &[(i64, i64)]) -> Option<Self> {
        let small = |at: i64| u32::try_from(at).ok();
        Some(Covered {
            heads: heads.iter().map(|&head| small(head)).collect::<Option<_>>()?,
            spans: spans.iter().map(|&(lo, hi)| Some((small(lo)?, small(hi)?))).collect::<Option<_>>()?,
        })
    }
}

impl Known {
    fn heads(&self) -> impl Iterator<Item = i64> + '_ {
        self.at.heads.iter().map(|&head| i64::from(head))
    }

    fn spans(&self) -> Vec<(i64, i64)> {
        self.at.spans.iter().map(|&(lo, hi)| (i64::from(lo), i64::from(hi))).collect()
    }
}

#[derive(Default)]
struct Heads(Fast<i64, Box<[u64; 256]>>);

impl Heads {
    fn add(&mut self, known: &Known) {
        for pc in known.heads() {
            self.0.entry(shard_of(pc)).or_insert_with(|| Box::new([0; 256]))[(pc >> 8 & 255) as usize] |= 1 << (pc >> 2 & 63);
        }
    }

    fn has(&self, pc: i64) -> bool {
        self.0.get(&shard_of(pc)).is_some_and(|bits| bits[(pc >> 8 & 255) as usize] >> (pc >> 2 & 63) & 1 == 1)
    }
}

struct Waiting {
    first: u64,
    count: u64,
    learned: Vec<(i64, Known)>,
    made: Receiver<Result<Module, String>>,
}

type Job = Box<dyn FnOnce(bool) + Send>;

#[derive(Default)]
struct Queue {
    urgent: std::collections::VecDeque<(usize, Job)>,
    later: std::collections::VecDeque<(usize, Job)>,
    closed: bool,
    left: bool,
    running: usize,
    at_once: usize,
    threads: usize,
}

/// How many bytes of Wasm are compiled at once for each thread there is, or one
/// unit if that is larger. A unit has 30 KB on average, and what Cranelift holds
/// goes by the size of what it compiles: this keeps the large ones from being
/// compiled all together.
const FOR_A_THREAD: usize = 48 << 10;

impl Queue {
    /// The next job, unless it is to wait for those that run.
    fn next(&mut self) -> Option<(usize, Job)> {
        let size = self.urgent.back().or_else(|| self.later.front())?.0;
        if self.running > 0 && self.at_once + size > self.threads * FOR_A_THREAD {
            return None;
        }
        self.running += 1;
        self.at_once += size;
        self.urgent.pop_back().or_else(|| self.later.pop_front())
    }
}

#[derive(Default)]
struct Pool {
    shared: std::sync::Arc<(std::sync::Mutex<Queue>, std::sync::Condvar)>,
    workers: Vec<std::thread::JoinHandle<()>>,
}

impl Pool {
    fn submit(&mut self, urgent: bool, size: usize, job: Job) {
        if self.workers.is_empty() {
            let cores = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(2);
            let most = std::env::var("NAUTRA_COMPILE_THREADS").ok().and_then(|n| n.parse::<usize>().ok()).unwrap_or(usize::MAX);
            for _ in 0..cores.saturating_sub(1).max(1).min(most.max(1)) {
                let shared = self.shared.clone();
                self.workers.push(std::thread::spawn(move || work(&shared)));
            }
        }
        let (lock, ready) = &*self.shared;
        let Ok(mut queue) = lock.lock() else { return };
        queue.threads = self.workers.len();
        if urgent {
            queue.urgent.push_back((size, job));
        } else {
            queue.later.push_back((size, job));
        }
        ready.notify_one();
    }

    fn finish(&mut self, wait: bool) -> bool {
        if self.workers.is_empty() {
            return false;
        }
        self.workers.clear();
        let (lock, ready) = &*self.shared;
        let Ok(mut queue) = lock.lock() else { return true };
        queue.closed = true;
        ready.notify_all();
        if wait {
            while queue.running > 0 || !queue.urgent.is_empty() || !queue.later.is_empty() {
                queue = match ready.wait(queue) {
                    Ok(queue) => queue,
                    Err(_) => return true,
                };
            }
            return false;
        }
        queue.left = true;
        let mut queued: Vec<(usize, Job)> = queue.urgent.drain(..).collect();
        queued.extend(queue.later.drain(..));
        let behind = queue.running > 0 || !queued.is_empty();
        drop(queue);
        for (_, job) in queued.drain(..) {
            job(false);
        }
        behind
    }
}

fn work(shared: &(std::sync::Mutex<Queue>, std::sync::Condvar)) {
    let (lock, ready) = shared;
    loop {
        let (size, job, whole) = {
            let Ok(mut queue) = lock.lock() else { return };
            loop {
                if let Some((size, job)) = queue.next() {
                    break (size, job, !queue.left);
                }
                if queue.closed && queue.urgent.is_empty() && queue.later.is_empty() {
                    return;
                }
                queue = match ready.wait(queue) {
                    Ok(queue) => queue,
                    Err(_) => return,
                };
            }
        };
        let running = Running(shared, size);
        job(whole);
        // What a unit took to compile goes back before the next one: held until
        // there was nothing left to do, it was 40 to 60 MiB more at the most.
        give_back();
        drop(running);
    }
}

struct Running<'a>(&'a (std::sync::Mutex<Queue>, std::sync::Condvar), usize);

impl Drop for Running<'_> {
    fn drop(&mut self) {
        let (lock, ready) = self.0;
        let mut queue = lock.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        queue.running -= 1;
        queue.at_once -= self.1;
        ready.notify_all();
    }
}

#[cfg(all(target_os = "linux", target_env = "gnu"))]
pub(super) fn give_back() {
    unsafe {
        libc::malloc_trim(0);
    }
}

#[cfg(target_env = "musl")]
pub(super) fn give_back() {
    unsafe extern "C" {
        fn mi_collect(force: bool);
    }
    unsafe { mi_collect(true) };
}

#[cfg(not(any(target_env = "musl", all(target_os = "linux", target_env = "gnu"))))]
pub(super) fn give_back() {}

#[derive(Default)]
struct Space {
    entries: Fast<i64, u64>,
    heads: Fast<u64, Vec<i64>>,
    pages: Fast<i64, Vec<u64>>,
    placed: HashSet<u64>,
    tried: HashSet<i64>,
    bundled: HashSet<i64>,
}

#[derive(Default)]
pub(super) struct Translated {
    spaces: Fast<i64, Space>,
    units: HashMap<Mark, u64>,
    modules: Vec<Option<Entry>>,
    shared: Option<(Table, Func)>,
    kept: Option<PathBuf>,
    waiting: Vec<Waiting>,
    space: i64,
    shards: Fast<i64, Vec<Known>>,
    all_heads: Heads,
    bundles: Fast<i64, Option<Vec<(u64, Known)>>>,
    pool: Pool,
    flags: (bool, bool),
    wants_bundles: bool,
    spans: Fast<u64, Vec<(i64, i64)>>,
    cache: Option<(Memory, usize, usize, i64)>,
    unwritten: Fast<i64, String>,
    frames: Option<i32>,
    keeps: Keeps,
}

const WHOLE: i64 = 1 << 40;

impl Translated {
    fn slot(&self, space: i64, pc: i64) -> Option<u64> {
        self.spaces.get(&space)?.entries.get(&pc).copied()
    }

    fn run_at(&self, space: i64, pc: i64) -> Option<Entry> {
        self.modules.get(self.slot(space, pc)? as usize)?.clone()
    }

    fn enter(&mut self, space: i64, head: i64, slot: u64, spans: &[(i64, i64)]) {
        self.spans.entry(slot).or_insert_with(|| spans.to_vec());
        let here = self.spaces.entry(space).or_default();
        if here.entries.insert(head, slot) != Some(slot) {
            here.heads.entry(slot).or_default().push(head);
        }
        if here.placed.insert(slot) {
            for &(lo, hi) in spans {
                for page in (lo >> 12)..=((hi.max(lo + 1) - 1) >> 12) {
                    here.pages.entry(page).or_default().push(slot);
                }
            }
        }
    }

    fn clear(&mut self, space: i64, lo: i64, hi: i64) -> i64 {
        if hi <= lo {
            return 0;
        }
        let touches = |spans: &[(i64, i64)]| spans.iter().any(|&(a, b)| a < hi && lo < b);
        let mut gone = 0i64;
        for waiting in &mut self.waiting {
            let before = waiting.learned.len();
            waiting.learned.retain(|(at, known)| *at != space || !touches(&known.spans()));
            gone += (before - waiting.learned.len()) as i64;
        }
        if lo <= 0 && hi >= WHOLE {
            return gone + self.spaces.remove(&space).map_or(0, |here| here.heads.len() as i64);
        }
        let Some(here) = self.spaces.get_mut(&space) else { return gone };
        let first = lo >> 12;
        let last = (hi - 1) >> 12;
        let spans = &self.spans;
        let hit = |slot: &u64| spans.get(slot).is_some_and(|spans| touches(spans));
        let slots: HashSet<u64> = if last - first > 1 << 16 {
            here.placed.iter().copied().filter(hit).collect()
        } else {
            (first..=last).filter_map(|page| here.pages.get(&page)).flatten().copied().filter(hit).collect()
        };
        for slot in &slots {
            if let Some(heads) = here.heads.remove(slot) {
                gone += 1;
                for head in heads {
                    if here.entries.get(&head) == Some(slot) {
                        here.entries.remove(&head);
                    }
                }
            }
        }
        if gone > 0 {
            here.tried.clear();
        }
        gone
    }
}

pub(super) static PROBE: [std::sync::atomic::AtomicU64; 16] = [const { std::sync::atomic::AtomicU64::new(0) }; 16];

pub(super) static BUNDLE_IN_PLACE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

fn probe(i: usize) {
    PROBE[i].fetch_add(1, std::sync::atomic::Ordering::Relaxed);
}

impl Drop for Translated {
    fn drop(&mut self) {
        if std::env::var_os("NAUTRA_TRANSLATED_PROBE").is_some() {
            let v: Vec<u64> = PROBE.iter().map(|a| a.load(std::sync::atomic::Ordering::Relaxed)).collect();
            eprintln!("probe tried {} nocand {} shamiss {} nokept {} hit {} bundle_regions {} bundle_loaded {} bundle_built {} load_heads {} load_heads_known {} enter_stuck {} enter_calls {} compiled {} wasm_bytes {} compile_ms {} load_calls {}", v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9], v[10], v[11], v[12], v[13], v[14] / 1000000, v[15]);
        }
        seeded();
        let in_place = BUNDLE_IN_PLACE.load(std::sync::atomic::Ordering::Relaxed);
        let behind = self.pool.finish(in_place);
        self.write_down();
        if (self.wants_bundles || behind) && !in_place {
            if let (Some(dir), Ok(me)) = (&self.kept, std::env::current_exe()) {
                let _ = std::process::Command::new(me)
                    .arg("__bundle")
                    .arg(dir)
                    .arg(if self.flags.0 { "1" } else { "0" })
                    .arg(if self.flags.1 { "1" } else { "0" })
                    .stdin(std::process::Stdio::null())
                    .stdout(std::process::Stdio::null())
                    .stderr(std::process::Stdio::null())
                    .spawn();
            }
        }
    }
}

impl Translated {
    pub(super) fn kept_in(dir: Option<&Path>, flags: (bool, bool), keeps: Keeps, kernel: &[u8]) -> Self {
        let mut made = Translated::default();
        made.kept = dir.map(|dir| dir.join(keeps.dir(kernel)));
        if let (Some(dir), Some(kept)) = (dir, &made.kept) {
            if !kept.exists() {
                forget_old(dir);
            }
        }
        made.flags = flags;
        made.keeps = keeps;
        made
    }

    fn write_down(&mut self) {
        let Some(dir) = self.kept.clone() else { return };
        if self.unwritten.is_empty() {
            return;
        }
        private_dir(&dir.join("index"));
        for (s, text) in std::mem::take(&mut self.unwritten) {
            let mut options = std::fs::OpenOptions::new();
            options.create(true).append(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                options.mode(0o600);
            }
            if let Ok(mut file) = options.open(shard_file(&dir, s)) {
                let _ = file.write_all(text.as_bytes());
            }
        }
    }
}

const PAYLOAD: usize = 12;
const AT_CACHE: usize = 400;
const CACHE_SLOTS: usize = 65536;
const AT_PC: usize = 256;
const AT_STOP: usize = 280;
const AT_RUNNABLE: usize = 2080;
const MOST_RUNNABLE: usize = 125;

#[cfg(unix)]
fn private_dir(dir: &Path) {
    use std::os::unix::fs::DirBuilderExt;
    let _ = std::fs::DirBuilder::new().recursive(true).mode(0o700).create(dir);
}

#[cfg(not(unix))]
fn private_dir(dir: &Path) {
    let _ = std::fs::create_dir_all(dir);
}

#[cfg(target_os = "macos")]
fn clone_tree(from: &Path, to: &Path) -> bool {
    use std::os::unix::ffi::OsStrExt;
    let (Ok(a), Ok(b)) = (std::ffi::CString::new(from.as_os_str().as_bytes()), std::ffi::CString::new(to.as_os_str().as_bytes())) else { return false };
    unsafe { libc::clonefile(a.as_ptr(), b.as_ptr(), 0) == 0 }
}

#[cfg(not(target_os = "macos"))]
fn clone_tree(_: &Path, _: &Path) -> bool {
    false
}

pub(super) fn memory(caller: &mut Caller<'_, ModuleCtx>) -> Result<Memory, Error> {
    match caller.get_export("memory") {
        Some(Extern::Memory(memory)) => Ok(memory),
        _ => Err(Error::msg("the kernel exports no memory")),
    }
}

/// Where the block the kernel keeps guests' frames in (kernel/src/frames.almd)
/// starts in its memory, and how long it is. The kernel says where the block
/// is each time it is made or grows; until then there is none, and it is empty.
///
/// A kernel built to keep them in a memory of their own, with 64-bit
/// addresses, exports it (`APART`). The handle and the place are then the same
/// as in the other build, and the length is a global of its own (`APART_LEN`),
/// since it may not fit the header's 32 bits.
#[derive(Clone, Copy)]
pub(super) struct Frames {
    pub memory: Memory,
    pub base: usize,
    pub len: usize,
}

impl Frames {
    fn bytes<'a>(&self, store: impl Into<wasmtime::StoreContext<'a, ModuleCtx>>) -> &'a [u8] {
        self.memory.data(store).get(self.base..self.base + self.len).unwrap_or(&[])
    }
}

/// The name of the memory a kernel exports for its frames alone.
pub(super) const APART: &str = "buf:FRAMES";
const APART_LEN: &str = "buf:FRAMES.len";

/// How a kernel keeps its frames.
#[derive(Clone, Copy, Default, PartialEq, Eq)]
pub(super) enum Keeps {
    /// In its one memory.
    #[default]
    Together,
    /// In a memory of their own with 64-bit addresses.
    Wide,
}

impl Keeps {
    pub(super) fn of(module: &Module) -> Keeps {
        match module.get_export(APART) {
            Some(wasmtime::ExternType::Memory(_)) => Keeps::Wide,
            _ => Keeps::Together,
        }
    }

    /// Where what this kernel translates is kept. Translated code reads what
    /// the kernel that made it laid out, so it is for that very kernel: the name
    /// has a part of its digest.
    fn dir(self, kernel: &[u8]) -> String {
        let digest = compiled::written(&compiled::mark(kernel));
        let wide = if self == Keeps::Wide { WIDE_KEPT } else { "" };
        format!("{KEPT}{}{wide}", &digest[..16])
    }

    fn of_dir(dir: &Path) -> Keeps {
        match dir.file_name().and_then(|name| name.to_str()) {
            Some(name) if name.ends_with(WIDE_KEPT) => Keeps::Wide,
            _ => Keeps::Together,
        }
    }
}

const KEPT: &str = "translated-";
const WIDE_KEPT: &str = "-wide";

/// What kernels translated and is kept in a directory of compiled code.
fn all_kept(dir: &Path) -> Vec<PathBuf> {
    let entries = std::fs::read_dir(dir).into_iter().flatten().filter_map(|entry| entry.ok());
    entries.filter(|entry| entry.file_name().to_str().is_some_and(|name| name.starts_with(KEPT))).map(|entry| entry.path()).collect()
}

/// What one kernel translated, when dir is that, and else all that is in dir.
pub(super) fn kept_at(dir: &Path) -> Vec<PathBuf> {
    match dir.file_name().and_then(|name| name.to_str()) {
        Some(name) if name.starts_with(KEPT) => vec![dir.to_path_buf()],
        _ => all_kept(dir),
    }
}

/// A kernel that starts to keep what it translates forgets what others kept
/// and have added nothing to for this long: they are of versions of nautra
/// nobody runs any more, or could not be read again.
const FORGOTTEN_AFTER: std::time::Duration = std::time::Duration::from_secs(30 * 24 * 60 * 60);

fn forget_old(dir: &Path) {
    for kept in all_kept(dir) {
        let changed = [kept.join("index"), kept.clone()].iter().filter_map(|dir| dir.metadata().ok()?.modified().ok()).max();
        if changed.and_then(|at| at.elapsed().ok()).is_some_and(|age| age > FORGOTTEN_AFTER) {
            let _ = std::fs::remove_dir_all(&kept);
        }
    }
}

pub(super) fn frames_at(caller: &mut Caller<'_, ModuleCtx>, handle: i32) -> Result<Frames, Error> {
    let first = memory(caller)?;
    let at = handle as u32 as usize;
    // Asked each time translated code is entered, so the exports are looked for
    // only in a kernel that has them.
    if caller.data().translated.keeps == Keeps::Together {
        let len = word(first.data(&*caller), at + 4).unwrap_or(0) as usize;
        return Ok(Frames { memory: first, base: at + PAYLOAD, len });
    }
    let (Some(Extern::Memory(memory)), Some(Extern::Global(len))) = (caller.get_export(APART), caller.get_export(APART_LEN)) else {
        return Err(Error::msg("the kernel does not export its frames"));
    };
    let len = len.get(&mut *caller).i64().and_then(|len| usize::try_from(len).ok()).unwrap_or(0);
    Ok(Frames { memory, base: at + PAYLOAD, len })
}

fn frames(caller: &mut Caller<'_, ModuleCtx>, memory: Memory) -> Result<Frames, Error> {
    match caller.data().translated.frames {
        Some(handle) => frames_at(caller, handle),
        None => Ok(Frames { memory, base: 0, len: 0 }),
    }
}

fn word(data: &[u8], at: usize) -> Option<u32> {
    data.get(at..at + 4).map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
}

fn long(data: &[u8], at: usize) -> Option<i64> {
    data.get(at..at + 8).map(|b| i64::from_le_bytes([b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7]]))
}

pub(super) fn block(data: &[u8], handle: i32) -> Option<(usize, usize)> {
    let at = handle as u32 as usize;
    let len = word(data, at + 4)? as usize;
    let base = at + PAYLOAD;
    data.get(base..base + len)?;
    Some((base, len))
}

fn longs(data: &[u8], base: usize, len: usize) -> Vec<i64> {
    (0..len / 8).filter_map(|k| long(data, base + k * 8)).collect()
}

/// Where guest address `at` is among the frames: the kernel's block for the
/// space holds its tables (kernel/src/pages.almd), a top one at 16384 with an
/// entry for every 256 GiB, each naming one with an entry for every 128 MiB,
/// each naming one with an entry for every page of 64 KiB, which names the
/// page's frame. None for a page with no frame.
fn guest_at(guest: &[u8], at: u64) -> Option<usize> {
    if !(4096..1 << 48).contains(&at) {
        return None;
    }
    let entry = |at: usize| guest.get(at..at + 8).map(|b| i64::from_le_bytes(b.try_into().unwrap()));
    let below = |table: i64, index: u64| if table <= 0 { None } else { entry(usize::try_from(table).ok()? + index as usize * 8) };
    let lower = below(below(TOP_TABLE, at >> 38)?, (at >> 27) & 2047)?;
    let frame = below(lower, (at >> 16) & 2047)?;
    let offset = (at & 65535) as usize;
    if frame > 0 {
        return Some(usize::try_from(frame).ok()? + offset);
    }
    // A page whose 4 KiB pieces differ in rights, or whose frame another space
    // may hold too: its frame's number in bits 32 to 60 (all ones for none), and
    // two bits for each piece, 2 or 3 where the guest may read.
    let number = (frame >> 32) & NO_FRAME;
    let may = (frame >> ((offset >> 12) * 2)) & 3;
    if frame == 0 || number == NO_FRAME || may < 2 {
        return None;
    }
    Some(usize::try_from(number).ok()? * 65536 + FRAMES_PAST + offset)
}

/// pages.top(), pages.NO_FRAME and frames.PAST of the kernel.
const TOP_TABLE: i64 = 16384;
const NO_FRAME: i64 = (1 << 29) - 1;
const FRAMES_PAST: usize = 4;

fn guest_digest(guest: &[u8], frames: &[u8], spans: &[(i64, i64)]) -> Option<Mark> {
    let mut hash = Sha256::new();
    for &(lo, hi) in spans {
        let (mut at, hi) = (u64::try_from(lo).ok()?, u64::try_from(hi).ok()?);
        while at < hi {
            let end = hi.min((at | 4095) + 1);
            let from = guest_at(guest, at)?;
            hash.update(frames.get(from..from + (end - at) as usize)?);
            at = end;
        }
    }
    Some(hash.finalize().into())
}

fn wasm_file(dir: &Path, digest: &str) -> PathBuf {
    dir.join("wasm").join(digest)
}

/// A module as it was kept. One that is not what its name says is taken away, to
/// be kept again when it is made again.
fn kept_wasm(dir: &Path, digest: &str) -> Option<Vec<u8>> {
    let file = wasm_file(dir, digest);
    let wasm = std::fs::read(&file).ok()?;
    if compiled::written(&compiled::mark(&wasm)) != digest {
        let _ = std::fs::remove_file(&file);
        return None;
    }
    Some(wasm)
}

fn keep_wasm(dir: &Path, digest: &str, wasm: &[u8]) {
    let file = wasm_file(dir, digest);
    if file.exists() {
        return;
    }
    private_dir(&dir.join("wasm"));
    let scratch = dir.join("wasm").join(format!(".{}.{digest}", std::process::id()));
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    if let Ok(mut out) = options.open(&scratch) {
        if out.write_all(wasm).is_ok() {
            let _ = std::fs::rename(&scratch, &file);
            return;
        }
    }
    let _ = std::fs::remove_file(&scratch);
}

fn leb(bytes: &[u8], at: &mut usize) -> Option<usize> {
    let mut value = 0usize;
    let mut shift = 0;
    loop {
        let b = *bytes.get(*at)?;
        *at += 1;
        value |= ((b & 127) as usize) << shift;
        if b < 128 {
            return Some(value);
        }
        shift += 7;
        if shift > 35 {
            return None;
        }
    }
}

fn put_leb(out: &mut Vec<u8>, mut value: usize) {
    loop {
        let b = (value & 127) as u8;
        value >>= 7;
        if value == 0 {
            out.push(b);
            return;
        }
        out.push(b | 128);
    }
}

fn sections(wasm: &[u8]) -> Option<Vec<(u8, &[u8])>> {
    if wasm.get(..8)? != [0, 97, 115, 109, 1, 0, 0, 0] {
        return None;
    }
    let mut at = 8;
    let mut found = Vec::new();
    while at < wasm.len() {
        let id = wasm[at];
        at += 1;
        let len = leb(wasm, &mut at)?;
        found.push((id, wasm.get(at..at + len)?));
        at += len;
    }
    Some(found)
}

fn bodies(wasm: &[u8]) -> Option<Vec<Vec<u8>>> {
    let (_, code) = sections(wasm)?.into_iter().find(|(id, _)| *id == 10)?;
    let mut at = 0;
    let count = leb(code, &mut at)?;
    let mut found = Vec::with_capacity(count);
    for _ in 0..count {
        let len = leb(code, &mut at)?;
        found.push(code.get(at..at + len)?.to_vec());
        at += len;
    }
    Some(found)
}

fn section(out: &mut Vec<u8>, id: u8, body: &[u8]) {
    out.push(id);
    put_leb(out, body.len());
    out.extend_from_slice(body);
}

// The layout of kernel/src/wasm.almd's assemble: its types, the imports, of which
// two are functions, then the functions all units may call (the lookup of an
// address in the table of pages, and sums WebAssembly has no instruction for),
// then the units, exported by number.
const IMPORTED: usize = 2;

/// What a module has besides its units: the same for all the kernel makes.
struct Frame {
    types: Vec<u8>,
    /// The type of each function all units may call, and its body.
    helpers: Vec<(u8, Vec<u8>)>,
}

impl Frame {
    fn of(wasm: &[u8]) -> Option<Frame> {
        let all = sections(wasm)?;
        let of = |id| all.iter().find(|(own, _)| *own == id).map(|(_, body)| *body);
        let (funcs, exports) = (of(3)?, of(7)?);
        let (mut at, mut from) = (0, 0);
        let own = leb(funcs, &mut at)?.checked_sub(leb(exports, &mut from)?)?;
        let kinds = funcs.get(at..at + own)?;
        Some(Frame { types: of(1)?.to_vec(), helpers: kinds.iter().copied().zip(bodies(wasm)?).collect() })
    }

    fn first_unit(&self) -> usize {
        IMPORTED + self.helpers.len()
    }
}

fn imports(keeps: Keeps) -> Vec<u8> {
    let all = [("memory", &[2u8, 0, 0][..]), ("code", &[1, 112, 0, 0][..]), ("find", &[0, 1][..]), ("crypto", &[0, 2][..]), ("frames", &[2, 4, 0][..])];
    let used = &all[..if keeps == Keeps::Together { 4 } else { 5 }];
    let mut out = vec![used.len() as u8];
    for (name, kind) in used {
        out.extend_from_slice(&[3, b'e', b'n', b'v']);
        put_leb(&mut out, name.len());
        out.extend_from_slice(name.as_bytes());
        out.extend_from_slice(kind);
    }
    out
}

/// The same module, with what its units say of their branches (hints.rs).
pub(super) fn hinted(wasm: &[u8]) -> std::borrow::Cow<'_, [u8]> {
    let said = || {
        let helpers = Frame::of(wasm)?.helpers.len();
        let units: Vec<_> = bodies(wasm)?.iter().enumerate().skip(helpers).filter_map(|(k, body)| Some((k + IMPORTED, super::hints::of(body)?))).filter(|(_, said)| !said.is_empty()).collect();
        let name = "metadata.code.branch_hint";
        let mut hints = Vec::new();
        put_leb(&mut hints, name.len());
        hints.extend_from_slice(name.as_bytes());
        put_leb(&mut hints, units.len());
        for (func, said) in units {
            put_leb(&mut hints, func);
            put_leb(&mut hints, said.len());
            for (at, taken) in said {
                put_leb(&mut hints, at as usize);
                hints.extend_from_slice(&[1, u8::from(taken)]);
            }
        }
        let mut out = wasm[..8].to_vec();
        for (id, body) in sections(wasm)? {
            if id == 10 {
                section(&mut out, 0, &hints);
            }
            section(&mut out, id, body);
        }
        Some(out)
    };
    said().map_or(wasm.into(), Into::into)
}

fn combine(frame: &Frame, parts: &[Vec<u8>], keeps: Keeps) -> Vec<u8> {
    let mut out = vec![0, 97, 115, 109, 1, 0, 0, 0];
    section(&mut out, 1, &frame.types);
    section(&mut out, 2, &imports(keeps));
    let mut funcs = Vec::new();
    put_leb(&mut funcs, parts.len() + frame.helpers.len());
    funcs.extend(frame.helpers.iter().map(|(kind, _)| kind));
    funcs.extend(std::iter::repeat_n(0u8, parts.len()));
    section(&mut out, 3, &funcs);
    let mut exports = Vec::new();
    put_leb(&mut exports, parts.len());
    for k in 0..parts.len() {
        let name = k.to_string();
        put_leb(&mut exports, name.len());
        exports.extend_from_slice(name.as_bytes());
        exports.push(0);
        put_leb(&mut exports, k + frame.first_unit());
    }
    section(&mut out, 7, &exports);
    let mut code = Vec::new();
    put_leb(&mut code, parts.len() + frame.helpers.len());
    for part in frame.helpers.iter().map(|(_, body)| body).chain(parts) {
        put_leb(&mut code, part.len());
        code.extend_from_slice(part);
    }
    section(&mut out, 10, &code);
    out
}

fn bundle_file(dir: &Path, shard: i64, kind: &str) -> PathBuf {
    dir.join("index").join(format!("{shard:x}.{kind}"))
}

fn read_bundle(dir: &Path, shard: i64, kind: &str) -> Option<(String, usize, usize, Vec<Known>)> {
    let text = std::fs::read_to_string(bundle_file(dir, shard, kind)).ok()?;
    let mut lines = text.lines();
    let mut head = lines.next()?.split(' ');
    let digest = head.next()?.to_string();
    let considered = head.next()?.parse().ok()?;
    let base = head.next().and_then(|b| b.parse().ok()).unwrap_or(0);
    Some((digest, considered, base, lines.filter_map(parse).collect()))
}

/// How many bytes of units one module of a bundle has at the most, or one unit if
/// that is larger. All of a module is held while it is compiled, since units are
/// inlined into one another: 2.7 MB of them took about 600 MB.
const MOST_IN_A_MODULE: usize = 512 << 10;

fn build_bundle(dir: PathBuf, engine: wasmtime::Engine, shard: i64, known: Vec<Known>, considered: usize, base: usize, kind: &'static str) {
    let mut modules: Vec<(Vec<Vec<u8>>, Vec<Known>)> = Vec::new();
    let mut size = 0;
    let mut frame = None;
    for region in known {
        let Some(wasm) = kept_wasm(&dir, &compiled::written(&region.wasm)) else { continue };
        let Some(found) = bodies(&wasm) else { continue };
        let Some(own) = Frame::of(&wasm) else { continue };
        let Some(body) = usize::try_from(region.k).ok().and_then(|k| found.get(k + own.helpers.len())) else { continue };
        if frame.is_none() {
            frame = Some(own);
        }
        if modules.is_empty() || size + body.len() > MOST_IN_A_MODULE {
            modules.push(Default::default());
            size = 0;
        }
        size += body.len();
        if let Some((parts, listed)) = modules.last_mut() {
            listed.push(Known { k: parts.len() as i64, ..region });
            parts.push(body.clone());
        }
    }
    let Some(frame) = frame else { return };
    let mut digests = Vec::new();
    let mut lines = String::new();
    for (parts, listed) in modules {
        let combined = combine(&frame, &parts, Keeps::of_dir(&dir));
        let digest = compiled::mark(&combined);
        let made = compiled::code::<compiled::Small>(Some(&dir), &engine, &combined).is_ok();
        give_back();
        if !made {
            return;
        }
        digests.push(compiled::written(&digest));
        for region in listed {
            lines.push_str(&line(&Known { wasm: digest, ..region }));
        }
    }
    let text = format!("{} {considered} {base}\n{lines}", digests.join(","));
    let file = bundle_file(&dir, shard, kind);
    let scratch = dir.join("index").join(format!(".{}.{shard:x}.{kind}", std::process::id()));
    if std::fs::write(&scratch, text).is_ok() {
        let _ = std::fs::rename(&scratch, &file);
    }
}

const MOST_IN_A_SHARD: usize = 4096;

fn shard_of(pc: i64) -> i64 {
    pc >> 16
}

fn shard_file(dir: &Path, shard: i64) -> PathBuf {
    dir.join("index").join(format!("{shard:x}"))
}

/// A line of an index ends in what is worked out from the rest of it: one that
/// was changed on the disk would have a place in the guest run as another.
fn check(line: &str) -> String {
    compiled::written(&compiled::mark(line.as_bytes()))[..12].to_owned()
}

fn parse(line: &str) -> Option<Known> {
    let (line, said) = line.rsplit_once(' ')?;
    if check(line) != said {
        return None;
    }
    let mut parts = line.split(' ');
    let wasm = compiled::read(parts.next()?)?;
    let k = parts.next()?.parse().ok()?;
    let guest = compiled::read(parts.next()?)?;
    let heads = parts.next()?.split(',').map(|h| h.parse().ok()).collect::<Option<Box<[u32]>>>()?;
    let spans = parts
        .next()?
        .split(',')
        .map(|span| {
            let (lo, hi) = span.split_once('-')?;
            Some((lo.parse().ok()?, hi.parse().ok()?))
        })
        .collect::<Option<Box<[(u32, u32)]>>>()?;
    Some(Known { wasm, guest, k, at: std::sync::Arc::new(Covered { heads, spans }) })
}

/// The module a line of an index names, when it is a line as `line` writes one.
pub(super) fn unit_of(text: &str) -> Option<String> {
    let known = parse(text)?;
    (line(&known).trim_end() == text).then(|| compiled::written(&known.wasm))
}

/// Where what this program's kernels translate is kept, by name.
pub(super) fn own_dirs(together: &[u8], wide: &[u8]) -> Vec<String> {
    vec![Keeps::Together.dir(together), Keeps::Wide.dir(wide)]
}

fn line(known: &Known) -> String {
    let heads: Vec<String> = known.at.heads.iter().map(|h| h.to_string()).collect();
    let spans: Vec<String> = known.at.spans.iter().map(|(lo, hi)| format!("{lo}-{hi}")).collect();
    let line = format!("{} {} {} {} {}", compiled::written(&known.wasm), known.k, compiled::written(&known.guest), heads.join(","), spans.join(","));
    let check = check(&line);
    line + " " + &check + "\n"
}

fn read_shard(dir: &Path, shard: i64) -> Vec<Known> {
    let Ok(text) = std::fs::read_to_string(shard_file(dir, shard)) else { return Vec::new() };
    let mut seen = HashSet::new();
    let mut known: Vec<Known> = text.lines().filter_map(parse).filter(|known| seen.insert((known.guest, known.at.heads.clone()))).collect();
    known.shrink_to_fit();
    known
}

fn shard<'a>(state: &'a mut Translated, dir: &Path, shard: i64) -> &'a mut Vec<Known> {
    if !state.shards.contains_key(&shard) {
        let read = read_shard(dir, shard);
        for known in &read {
            state.all_heads.add(known);
        }
        state.shards.insert(shard, read);
    }
    state.shards.entry(shard).or_default()
}

fn remember(state: &mut Translated, dir: &Path, learned: &[Known]) {
    for known in learned {
        let home = known.heads().next().map(shard_of).unwrap_or(0);
        let shards: HashSet<i64> = known.heads().map(shard_of).filter(|s| (s - home).abs() <= 1).collect();
        for s in shards {
            let held = shard(state, dir, s);
            if held.iter().any(|k| k.guest == known.guest && k.at.heads == known.at.heads) {
                continue;
            }
            if held.len() >= MOST_IN_A_SHARD {
                continue;
            }
            held.push(known.clone());
            state.unwritten.entry(s).or_default().push_str(&line(known));
        }
        state.all_heads.add(known);
    }
}

fn shared(caller: &mut Caller<'_, ModuleCtx>) -> Result<(Table, Func), Error> {
    if let Some(both) = caller.data().translated.shared {
        return Ok(both);
    }
    let table = Table::new(&mut *caller, TableType::new(RefType::FUNCREF, 0, None)?, Ref::Func(None))?;
    let find = Func::wrap(&mut *caller, |mut caller: Caller<'_, ModuleCtx>, pc: i64| -> i32 {
        let state = &caller.data().translated;
        let Some(slot) = state.slot(state.space, pc) else { return -1 };
        if let Some((memory, base, len, _)) = state.cache {
            let at = base + (((pc as u64 >> 2) as usize) & (CACHE_SLOTS - 1)) * 16;
            if at + 16 <= base + len {
                if let Some(cell) = memory.data_mut(&mut caller).get_mut(at..at + 16) {
                    cell[..8].copy_from_slice(&pc.to_le_bytes());
                    cell[8..].copy_from_slice(&(slot as i64).to_le_bytes());
                }
            }
        }
        slot as i32
    });
    caller.data_mut().translated.shared = Some((table, find));
    Ok((table, find))
}

fn wipe(caller: &mut Caller<'_, ModuleCtx>) {
    if let Some((memory, base, len, _)) = caller.data().translated.cache {
        if let Some(area) = memory.data_mut(&mut *caller).get_mut(base..base + len) {
            area.fill(0);
        }
    }
}

fn reserve(caller: &mut Caller<'_, ModuleCtx>, table: Table, count: u64) -> Result<u64, Error> {
    let first = table.grow(&mut *caller, count, Ref::Func(None))?;
    let state = &mut caller.data_mut().translated;
    if state.modules.len() as u64 != first {
        return Err(Error::msg("the table of translated code is out of step"));
    }
    state.modules.extend((0..count).map(|_| None));
    Ok(first)
}

async fn link(caller: &mut Caller<'_, ModuleCtx>, memory: Memory, module: &Module, first: u64) -> Result<u64, Error> {
    let (table, find) = shared(caller)?;
    let mut linker: Linker<ModuleCtx> = Linker::new(caller.engine());
    linker.define(&mut *caller, "env", "memory", memory)?;
    linker.define(&mut *caller, "env", "code", table)?;
    linker.define(&mut *caller, "env", "find", find)?;
    let sealed = Func::wrap(&mut *caller, move |mut caller: Caller<'_, ModuleCtx>, op: i32, rb: i32, d: i32, n: i32, m: i32| {
        // The counter (CNTVCT_EL0): the clock the kernel reads too.
        if op == 32 {
            let now = Host::now(&mut caller.data_mut().wasi.clocks()).unwrap_or(0);
            let at = rb as u32 as usize + d as u32 as usize;
            if let Some(cell) = memory.data_mut(&mut caller).get_mut(at..at + 8) {
                cell.copy_from_slice(&now.to_le_bytes());
            }
            return;
        }
        let data = memory.data_mut(&mut caller);
        let at = rb as u32 as usize + 512;
        if let Some(v) = data.get_mut(at..at + 512) {
            super::sealed::run(op, v, d, n, m);
        }
    });
    linker.define(&mut *caller, "env", "crypto", sealed)?;
    if let Some(Extern::Memory(apart)) = caller.get_export(APART) {
        linker.define(&mut *caller, "env", "frames", apart)?;
    }
    let instance = linker.instantiate_async(&mut *caller, module).await?;
    let count = module.exports().count() as u64;
    for k in 0..count {
        let slot = first + k;
        if slot >= caller.data().translated.modules.len() as u64 {
            continue;
        }
        let run = instance.get_typed_func::<(i32, i64, i64, i64, i64), i64>(&mut *caller, &k.to_string())?;
        table.set(&mut *caller, slot, Ref::Func(Some(*run.func())))?;
        caller.data_mut().translated.modules[slot as usize] = Some(run);
    }
    Ok(count)
}

async fn settle(caller: &mut Caller<'_, ModuleCtx>, memory: Memory) -> Result<(), Error> {
    if caller.data().translated.waiting.is_empty() {
        return Ok(());
    }
    let mut ready = Vec::new();
    let mut still = Vec::new();
    for waiting in std::mem::take(&mut caller.data_mut().translated.waiting) {
        match waiting.made.try_recv() {
            Ok(made) => ready.push((waiting, made)),
            Err(TryRecvError::Empty) => still.push(waiting),
            Err(TryRecvError::Disconnected) => {}
        }
    }
    caller.data_mut().translated.waiting = still;
    for (waiting, made) in ready {
        let Ok(module) = made else { continue };
        let count = link(caller, memory, &module, waiting.first).await?;
        let state = &mut caller.data_mut().translated;
        for (space, known) in &waiting.learned {
            if (0..count as i64).contains(&known.k) {
                for head in known.heads() {
                    state.enter(*space, head, waiting.first + known.k as u64, &known.spans());
                }
            }
        }
    }
    Ok(())
}

fn bundle_job(known: &[Known], main: usize, covered: usize) -> Option<(Vec<Known>, usize, &'static str)> {
    if known.len() >= main + (main / 8).max(8) {
        Some((known.to_vec(), 0, "bundle"))
    } else if known.len() > covered {
        Some((known[main.min(known.len())..].to_vec(), main, "extra"))
    } else {
        None
    }
}

static SEEDING: std::sync::Mutex<Option<std::thread::JoinHandle<()>>> = std::sync::Mutex::new(None);

pub(super) fn seed_later(from: PathBuf, to: PathBuf, mark: PathBuf) {
    let handle = std::thread::spawn(move || {
        seed(&from, &to);
        if let Some(parent) = mark.parent() {
            private_dir(parent);
        }
        let _ = std::fs::write(&mark, "");
    });
    if let Ok(mut held) = SEEDING.lock() {
        *held = Some(handle);
    }
}

fn seeded() {
    let handle = SEEDING.lock().ok().and_then(|mut held| held.take());
    if let Some(handle) = handle {
        let _ = handle.join();
    }
}

fn seed(from: &Path, to: &Path) {
    for kept in all_kept(from) {
        if let Some(name) = kept.file_name() {
            seed_kept(&kept, &to.join(name));
        }
    }
}

fn seed_kept(from: &Path, to: &Path) {
    let (from, to) = (from.to_path_buf(), to.to_path_buf());
    if !to.exists() {
        if let Some(parent) = to.parent() {
            private_dir(parent);
        }
        if clone_tree(&from, &to) {
            return;
        }
    }
    let names =|dir: &Path| -> Vec<String> {
        std::fs::read_dir(dir)
            .map(|entries| entries.filter_map(|e| e.ok()).filter(|e| e.file_type().is_ok_and(|t| t.is_file())).filter_map(|e| e.file_name().into_string().ok()).collect())
            .unwrap_or_default()
    };
    let place = |a: &Path, b: &Path| {
        if !b.exists() && std::fs::hard_link(a, b).is_err() {
            let _ = std::fs::copy(a, b);
        }
    };
    for sub in ["", "wasm"] {
        private_dir(&to.join(sub));
        for name in names(&from.join(sub)).into_iter().filter(|n| !n.starts_with('.')) {
            place(&from.join(sub).join(&name), &to.join(sub).join(&name));
        }
    }
    private_dir(&to.join("index"));
    for name in names(&from.join("index")).into_iter().filter(|n| !n.starts_with('.')) {
        let (a, b) = (from.join("index").join(&name), to.join("index").join(&name));
        if name.contains('.') {
            if !b.exists() {
                let _ = std::fs::copy(&a, &b);
            }
            continue;
        }
        let Ok(text) = std::fs::read_to_string(&a) else { continue };
        let held: HashSet<String> = std::fs::read_to_string(&b).unwrap_or_default().lines().map(str::to_string).collect();
        let more: String = text.lines().filter(|l| !held.contains(*l)).map(|l| format!("{l}\n")).collect();
        if more.is_empty() {
            continue;
        }
        let mut options = std::fs::OpenOptions::new();
        options.create(true).append(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        if let Ok(mut file) = options.open(&b) {
            let _ = file.write_all(more.as_bytes());
        }
    }
}

fn compile_left(dir: &Path, engine: &wasmtime::Engine) {
    let Ok(entries) = std::fs::read_dir(dir.join("wasm")) else { return };
    for entry in entries.filter_map(|e| e.ok()) {
        let Ok(name) = entry.file_name().into_string() else { continue };
        if name.starts_with('.') || compiled::has_sealed(dir, engine, &name) {
            continue;
        }
        let Ok(wasm) = std::fs::read(entry.path()) else { continue };
        if compiled::written(&compiled::mark(&wasm)) != name {
            continue;
        }
        let _ = compiled::code::<compiled::Sealed>(Some(dir), engine, &wasm);
        give_back();
    }
}

pub(super) fn build_bundles(dir: &Path, engine: &wasmtime::Engine) {
    let index = dir.join("index");
    let lock = index.join(".bundling");
    let fresh = std::fs::metadata(&lock).and_then(|m| m.modified()).map(|t| t.elapsed().map(|e| e.as_secs() < 600).unwrap_or(true)).unwrap_or(false);
    if fresh {
        return;
    }
    let _ = std::fs::remove_file(&lock);
    if std::fs::OpenOptions::new().write(true).create_new(true).open(&lock).is_err() {
        return;
    }
    compile_left(dir, engine);
    let shards: Vec<i64> = std::fs::read_dir(&index)
        .map(|entries| entries.filter_map(|e| e.ok()).filter_map(|e| e.file_name().to_str().and_then(|n| i64::from_str_radix(n, 16).ok())).collect())
        .unwrap_or_default();
    for sh in shards {
        let known = read_shard(dir, sh);
        // A bundle made for runs of the other kind is compiled for this one too:
        // the same units in the same order, so that it stays the same module.
        for kind in ["bundle", "extra"] {
            if let Some((digest, seen, base, _)) = read_bundle(dir, sh, kind) {
                if let Some(regions) = known.get(base..seen).filter(|_| !digest.split(',').all(|digest| compiled::has_small(dir, engine, digest))) {
                    build_bundle(dir.to_path_buf(), engine.clone(), sh, regions.to_vec(), seen, base, kind);
                }
            }
        }
        let main = read_bundle(dir, sh, "bundle").map(|(_, seen, _, _)| seen).unwrap_or(0);
        let covered = read_bundle(dir, sh, "extra").filter(|(_, seen, base, _)| *base == main && *seen > main).map(|(_, seen, _, _)| seen).unwrap_or(main);
        if let Some((regions, base, kind)) = bundle_job(&known, main, covered) {
            build_bundle(dir.to_path_buf(), engine.clone(), sh, regions, known.len(), base, kind);
        }
    }
    let _ = std::fs::remove_file(&lock);
}

async fn load_bundle(caller: &mut Caller<'_, ModuleCtx>, memory: Memory, dir: &Path, digests: &str, regions: Vec<Known>) -> Result<Vec<(u64, Known)>, Error> {
    let mut placed = Vec::new();
    for digest in digests.split(',') {
        let Some(module) = compiled::kept_mapped(dir, caller.engine(), digest) else { continue };
        let Some(mark) = compiled::read(digest) else { continue };
        let count = module.exports().count() as u64;
        let (table, _) = shared(caller)?;
        let first = reserve(caller, table, count)?;
        link(caller, memory, &module, first).await?;
        probe(6);
        placed.extend(regions.iter().filter(|r| r.wasm == mark && r.k >= 0 && (r.k as u64) < count).map(|r| (first + r.k as u64, r.clone())));
    }
    Ok(placed)
}

async fn bundled(caller: &mut Caller<'_, ModuleCtx>, memory: Memory, dir: &Path, sh: i64, guest: (usize, usize)) -> Result<(), Error> {
    let space = caller.data().translated.space;
    if !caller.data_mut().translated.spaces.entry(space).or_default().bundled.insert(sh) {
        return Ok(());
    }
    if !caller.data().translated.bundles.contains_key(&sh) {
        let mut loaded = Vec::new();
        let mut main = 0;
        if let Some((digest, seen, _, regions)) = read_bundle(dir, sh, "bundle") {
            main = seen;
            loaded.extend(load_bundle(caller, memory, dir, &digest, regions).await?);
        }
        let mut covered = main;
        if let Some((digest, seen, base, regions)) = read_bundle(dir, sh, "extra") {
            if base == main && seen > main {
                covered = seen;
                loaded.extend(load_bundle(caller, memory, dir, &digest, regions).await?);
            }
        }
        let known = shard(&mut caller.data_mut().translated, dir, sh).clone();
        if bundle_job(&known, main, covered).is_some() {
            probe(7);
            caller.data_mut().translated.wants_bundles = true;
        }
        caller.data_mut().translated.bundles.insert(sh, Some(loaded));
    }
    let regions = caller.data().translated.bundles.get(&sh).cloned().flatten().unwrap_or_default();
    let frames = frames(caller, memory)?;
    for (slot, region) in regions {
        let matches = {
            let data = memory.data(&caller);
            let (base, len) = guest;
            let held = frames.bytes(&*caller);
            data.get(base..base + len).filter(|bytes| may_run(bytes, &region.spans())).and_then(|bytes| guest_digest(bytes, held, &region.spans())) == Some(region.guest)
        };
        if matches {
            probe(5);
            let state = &mut caller.data_mut().translated;
            for head in region.heads() {
                if state.slot(space, head).is_none() {
                    state.enter(space, head, slot, &region.spans());
                }
            }
        }
    }
    Ok(())
}

/// Whether the guest may run all of these addresses. What it may run is kept by the
/// kernel in the space's own bytes (kernel/src/pages.almd, may_only_run): one more than
/// how many stretches there are, then each. A kernel that says nothing leaves 0.
fn may_run(space: &[u8], spans: &[(i64, i64)]) -> bool {
    match long(space, AT_RUNNABLE) {
        Some(said) if said > 0 => {
            let all = longs(space, AT_RUNNABLE + 8, ((said - 1) as usize).min(MOST_RUNNABLE) * 16);
            spans.iter().all(|&(lo, hi)| all.chunks_exact(2).any(|s| s[0] <= lo && hi <= s[1]))
        }
        _ => true,
    }
}

async fn recall(caller: &mut Caller<'_, ModuleCtx>, memory: Memory, pc: i64, guest: (usize, usize)) -> Result<bool, Error> {
    let space = caller.data().translated.space;
    let Some(dir) = caller.data().translated.kept.clone() else { return Ok(false) };
    seeded();
    bundled(caller, memory, &dir, shard_of(pc), guest).await?;
    if caller.data().translated.slot(space, pc).is_some() {
        return Ok(true);
    }
    if !caller.data_mut().translated.spaces.entry(space).or_default().tried.insert(pc) {
        return Ok(false);
    }
    probe(0);
    shard(&mut caller.data_mut().translated, &dir, shard_of(pc));
    if !caller.data().translated.all_heads.has(pc) {
        probe(1);
        return Ok(false);
    }
    let candidates: Vec<Known> = shard(&mut caller.data_mut().translated, &dir, shard_of(pc)).iter().filter(|known| known.heads().any(|head| head == pc)).cloned().collect();
    if candidates.is_empty() {
        probe(1);
    }
    let frames = frames(caller, memory)?;
    for known in candidates {
        let matches = {
            let data = memory.data(&caller);
            let (base, len) = guest;
            let held = frames.bytes(&*caller);
            data.get(base..base + len).filter(|bytes| may_run(bytes, &known.spans())).and_then(|bytes| guest_digest(bytes, held, &known.spans())) == Some(known.guest)
        };
        if !matches {
            probe(2);
            continue;
        }
        let first = match caller.data().translated.units.get(&known.wasm).copied() {
            Some(first) => {
                let state = &mut caller.data_mut().translated;
                if let Some(waiting) = state.waiting.iter_mut().find(|waiting| waiting.first == first) {
                    waiting.learned.push((space, known));
                    return Ok(false);
                }
                first
            }
            None => {
                let Some(module) = compiled::kept_sealed(&dir, caller.engine(), &compiled::written(&known.wasm)) else {
                    probe(3);
                    continue;
                };
                let count = module.0.exports().count() as u64;
                let (table, _) = shared(caller)?;
                let first = reserve(caller, table, count)?;
                link(caller, memory, &module.0, first).await?;
                caller.data_mut().translated.units.insert(known.wasm, first);
                first
            }
        };
        let state = &mut caller.data_mut().translated;
        let Some(slot) = u64::try_from(known.k).ok().map(|k| first + k).filter(|&slot| state.modules.get(slot as usize).is_some_and(|run| run.is_some())) else { continue };
        for head in known.heads() {
            state.enter(space, head, slot, &known.spans());
        }
        probe(4);
        return Ok(true);
    }
    Ok(false)
}

pub(super) fn add_to_linker(linker: &mut Linker<ModuleCtx>) -> Result<(), Error> {
    linker.func_wrap_async(
        "nautra_kernel",
        "load",
        |mut caller: Caller<'_, ModuleCtx>, (space, mem, code, heads, spans): (i64, i32, i32, i32, i32)| {
            Box::new(async move {
                probe(15);
                let memory = memory(&mut caller)?;
                let frames = frames(&mut caller, memory)?;
                let (wasm, starts, learned) = {
                    let data = memory.data(&caller);
                    let held = frames.bytes(&caller);
                    let Some((base, len)) = block(data, code) else { return Ok(-1i64) };
                    let Some((hbase, hlen)) = block(data, heads) else { return Ok(-1i64) };
                    let Some((sbase, slen)) = block(data, spans) else { return Ok(-1i64) };
                    let Some((gbase, glen)) = block(data, mem) else { return Ok(-1i64) };
                    let wasm = data[base..base + len].to_vec();
                    let pairs = longs(data, hbase, hlen);
                    let starts: Vec<(i64, i64)> = pairs.chunks(2).filter(|c| c.len() == 2).map(|c| (c[0], c[1])).collect();
                    let triples = longs(data, sbase, slen);
                    let digest = compiled::mark(&wasm);
                    let guest = &data[gbase..gbase + glen];
                    let mut learned = Vec::new();
                    for &(pc, _) in &starts {
                        probe(8);
                        if caller.data().translated.slot(space, pc).is_some() {
                            probe(9);
                        }
                    }
                    let ks: HashSet<i64> = starts.iter().map(|&(_, k)| k).collect();
                    for k in ks {
                        let spans: Vec<(i64, i64)> = triples.chunks(3).filter(|c| c.len() == 3 && c[0] == k).map(|c| (c[1], c[2])).collect();
                        let heads: Vec<i64> = starts.iter().filter(|&&(_, kk)| kk == k).map(|&(pc, _)| pc).collect();
                        if let (Some(guest), Some(at)) = (guest_digest(guest, held, &spans), Covered::of(&heads, &spans)) {
                            learned.push(Known { wasm: digest, guest, k, at: std::sync::Arc::new(at) });
                        }
                    }
                    (wasm, starts, learned)
                };
                let count = starts.iter().map(|&(_, k)| k + 1).max().unwrap_or(0).max(0) as u64;
                caller.data_mut().translated.space = space;
                let (table, _) = shared(&mut caller)?;
                let digest = compiled::mark(&wasm);
                let learned: Vec<(i64, Known)> = learned.into_iter().map(|known| (space, known)).collect();
                if let Some(first) = caller.data().translated.units.get(&digest).copied() {
                    let state = &mut caller.data_mut().translated;
                    if let Some(waiting) = state.waiting.iter_mut().find(|waiting| waiting.first == first) {
                        waiting.learned.extend(learned);
                    } else {
                        for (space, known) in &learned {
                            let slot = first + known.k as u64;
                            if state.modules.get(slot as usize).is_some_and(|run| run.is_some()) {
                                for head in known.heads() {
                                    state.enter(*space, head, slot, &known.spans());
                                }
                            }
                        }
                    }
                    return Ok(first as i64);
                }
                let first = reserve(&mut caller, table, count)?;
                caller.data_mut().translated.units.insert(digest, first);
                seeded();
                let kept = caller.data().translated.kept.clone();
                let engine = caller.engine().clone();
                let (sent, made) = std::sync::mpsc::channel();
                let size = wasm.len();
                let job: Job = Box::new(move |whole| {
                    if let Some(dir) = &kept {
                        private_dir(dir);
                        keep_wasm(dir, &compiled::written(&digest), &wasm);
                    }
                    if !whole {
                        return;
                    }
                    let begun = std::time::Instant::now();
                    let made = compiled::code::<compiled::Sealed>(kept.as_deref(), &engine, &wasm).map(|sealed| sealed.0).map_err(|error| error.to_string());
                    probe(12);
                    PROBE[13].fetch_add(wasm.len() as u64, std::sync::atomic::Ordering::Relaxed);
                    PROBE[14].fetch_add(begun.elapsed().as_nanos() as u64, std::sync::atomic::Ordering::Relaxed);
                    let _ = sent.send(made);
                });
                caller.data_mut().translated.pool.submit(true, size, job);
                if let Some(dir) = caller.data().translated.kept.clone() {
                    let state = &caller.data().translated;
                    let known: Vec<Known> = learned.iter().filter(|(space, known)| known.heads().any(|head| state.slot(*space, head).is_none())).map(|(_, known)| known.clone()).collect();
                    remember(&mut caller.data_mut().translated, &dir, &known);
                }
                caller.data_mut().translated.waiting.push(Waiting { first, count, learned, made });
                settle(&mut caller, memory).await?;
                Ok(first as i64)
            })
        },
    )?;
    linker.func_wrap("nautra_kernel", "placed", |mut caller: Caller<'_, ModuleCtx>, frames: i32| -> i64 {
        caller.data_mut().translated.frames = Some(frames);
        if caller.data().translated.keeps == Keeps::Wide { 2 } else { 1 }
    })?;
    linker.func_wrap_async("nautra_kernel", "enter", |mut caller: Caller<'_, ModuleCtx>, (space, mem, regs, cache, budget): (i64, i32, i32, i32, i64)| {
        Box::new(async move {
            let memory = memory(&mut caller)?;
            caller.data_mut().translated.space = space;
            let area = block(memory.data(&caller), cache).filter(|&(_, len)| len >= CACHE_SLOTS * 16);
            let had = caller.data().translated.cache;
            match area {
                Some((base, len)) if base <= u32::MAX as usize => {
                    let same = had.is_some_and(|(_, b, l, s)| b == base && l == len && s == space);
                    caller.data_mut().translated.cache = Some((memory, base, len, space));
                    if !same {
                        wipe(&mut caller);
                    }
                }
                _ => caller.data_mut().translated.cache = None,
            }
            settle(&mut caller, memory).await?;
            let (mbase, msize, rbase) = {
                let data = memory.data(&caller);
                let (Some((mbase, msize)), Some((rbase, rlen))) = (block(data, mem), block(data, regs)) else { return Ok(0i64) };
                if rlen < 1024 || mbase > u32::MAX as usize || rbase != mbase {
                    return Ok(0);
                }
                (mbase, msize, rbase)
            };
            // Where the frames start: what a region adds to a place among them. The
            // block does not move while translated code runs, only in the kernel.
            let fbase = frames(&mut caller, memory)?.base;
            let at = caller.data().translated.cache.map(|(_, base, _, _)| base as u32).unwrap_or(0);
            if let Some(cell) = memory.data_mut(&mut caller).get_mut(rbase + AT_CACHE..rbase + AT_CACHE + 4) {
                cell.copy_from_slice(&at.to_le_bytes());
            }
            let mut done = 0i64;
            while done < budget {
                let (pc, stop) = {
                    let data = memory.data(&caller);
                    (long(data, rbase + AT_PC).unwrap_or(0), long(data, rbase + AT_STOP).unwrap_or(1))
                };
                if stop != 0 {
                    break;
                }
                let found = caller.data().translated.run_at(space, pc);
                probe(11);
                let run = match found {
                    Some(run) => run,
                    None => {
                        if !recall(&mut caller, memory, pc, (mbase, msize)).await? {
                            break;
                        }
                        let Some(run) = caller.data().translated.run_at(space, pc) else { break };
                        run
                    }
                };
                let gave = run.call_async(&mut caller, (mbase as u32 as i32, fbase as i64, budget - done, pc, 0)).await?;
                let total = budget - (gave >> 1);
                if total <= done {
                    probe(10);
                    break;
                }
                done = total;
            }
            Ok(done)
        })
    })?;
    linker.func_wrap_async("nautra_kernel", "ready", |mut caller: Caller<'_, ModuleCtx>, (id,): (i64,)| {
        Box::new(async move {
            let memory = memory(&mut caller)?;
            settle(&mut caller, memory).await?;
            let state = &caller.data().translated;
            let Some(slot) = usize::try_from(id).ok().filter(|&slot| slot < state.modules.len()) else { return Ok(-1i64) };
            if state.modules[slot].is_some() {
                return Ok(1);
            }
            let waits = state.waiting.iter().any(|w| w.first <= slot as u64 && (slot as u64) < w.first + w.count);
            Ok(if waits { 0 } else { -1 })
        })
    })?;
    linker.func_wrap("nautra_kernel", "clear", |mut caller: Caller<'_, ModuleCtx>, space: i64, lo: i64, hi: i64| -> i64 {
        let gone = caller.data_mut().translated.clear(space, lo, hi);
        if gone > 0 {
            wipe(&mut caller);
        }
        gone
    })?;
    linker.func_wrap("nautra_kernel", "drop", |caller: Caller<'_, ModuleCtx>, id: i64| -> i64 {
        let known = usize::try_from(id).is_ok_and(|id| id < caller.data().translated.modules.len());
        if known { 0 } else { -1 }
    })?;
    Ok(())
}
