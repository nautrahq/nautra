// SPDX-License-Identifier: Apache-2.0
//! class: A — wasmtime/WASI host plumbing. Removed at step 6a, measured by wasmhost instead.
//! What one run used, measured where only wasmtime can see it: the CPU time
//! of the thread that ran the guest, the time since the run began, the most
//! linear memory the guest held, and whether the memory ceiling refused it.
//! Nautra (src/audit.almd) decides what is written about it.

use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Instant;

use serde_json::{json, Value};
use wasmtime::{ResourceLimiter, StoreLimits};

pub(super) struct Usage {
    began: Instant,
    /// The thread's CPU time, in nanoseconds, when the guest was about to
    /// start; `u64::MAX` until then.
    cpu_at_start: AtomicU64,
    memory: AtomicUsize,
    memory_refused: AtomicBool,
}

impl Usage {
    pub(super) fn new() -> Arc<Usage> {
        Arc::new(Usage { began: Instant::now(), cpu_at_start: AtomicU64::new(u64::MAX), memory: AtomicUsize::new(0), memory_refused: AtomicBool::new(false) })
    }

    /// Called on the thread that is about to instantiate and run the guest.
    pub(super) fn guest_starts(&self) {
        self.cpu_at_start.store(thread_cpu_ns(), Ordering::Relaxed);
    }

    /// The measures, read on the thread that ran the guest, once it ended.
    /// `timed_out` is whether the deadline stopped it.
    pub(super) fn report(&self, timed_out: bool) -> Value {
        let start = self.cpu_at_start.load(Ordering::Relaxed);
        let cpu_ns = if start == u64::MAX { 0 } else { thread_cpu_ns().saturating_sub(start) };
        json!({
            "cpu_us": cpu_ns / 1_000,
            "wall_us": self.began.elapsed().as_micros() as u64,
            "memory_peak_bytes": self.memory.load(Ordering::Relaxed),
            "timeout_hit": timed_out,
            "memory_limit_hit": self.memory_refused.load(Ordering::Relaxed),
        })
    }
}

/// The store's limits, with what the guest's memories grew to counted. A
/// linear memory never shrinks while its store lives, so the sum of what was
/// granted is the most the guest held at once.
pub(super) struct Measured {
    pub(super) inner: StoreLimits,
    pub(super) usage: Arc<Usage>,
    /// `-m`, in bytes; 0 for none.
    pub(super) ceiling: usize,
}

impl ResourceLimiter for Measured {
    fn memory_growing(&mut self, current: usize, desired: usize, maximum: Option<usize>) -> wasmtime::Result<bool> {
        let allowed = self.inner.memory_growing(current, desired, maximum)?;
        if allowed {
            self.usage.memory.fetch_add(desired.saturating_sub(current), Ordering::Relaxed);
        } else if self.ceiling > 0 && desired > self.ceiling {
            self.usage.memory_refused.store(true, Ordering::Relaxed);
        }
        Ok(allowed)
    }

    fn table_growing(&mut self, current: usize, desired: usize, maximum: Option<usize>) -> wasmtime::Result<bool> {
        self.inner.table_growing(current, desired, maximum)
    }

    fn instances(&self) -> usize {
        self.inner.instances()
    }

    fn tables(&self) -> usize {
        self.inner.tables()
    }

    fn memories(&self) -> usize {
        self.inner.memories()
    }
}

fn thread_cpu_ns() -> u64 {
    let mut now = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    // SAFETY: `now` is a valid timespec for the call to write.
    if unsafe { libc::clock_gettime(libc::CLOCK_THREAD_CPUTIME_ID, &mut now) } != 0 {
        return 0;
    }
    now.tv_sec as u64 * 1_000_000_000 + now.tv_nsec as u64
}
