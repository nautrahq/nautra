// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.

use wasmtime::{Caller, Error, Linker};

use super::translated::{block, frames_at, memory};
use super::ModuleCtx;

#[cfg(target_os = "linux")]
fn given_back(range: &mut [u8]) -> (usize, usize) {
    let page = usize::try_from(unsafe { libc::sysconf(libc::_SC_PAGESIZE) }).unwrap_or(65536);
    let at = range.as_ptr() as usize;
    let from = at.next_multiple_of(page) - at;
    let to = ((at + range.len()) / page * page).saturating_sub(at);
    if from >= to {
        return (0, 0);
    }
    let inner = &mut range[from..to];
    if unsafe { libc::madvise(inner.as_mut_ptr().cast(), inner.len(), libc::MADV_DONTNEED) } == 0 {
        (from, to)
    } else {
        (0, 0)
    }
}

#[cfg(all(unix, not(target_os = "linux")))]
fn given_back(range: &mut [u8]) -> (usize, usize) {
    let page = usize::try_from(unsafe { libc::sysconf(libc::_SC_PAGESIZE) }).unwrap_or(65536);
    let at = range.as_ptr() as usize;
    let from = at.next_multiple_of(page) - at;
    let to = ((at + range.len()) / page * page).saturating_sub(at);
    if from >= to {
        return (0, 0);
    }
    let inner = &mut range[from..to];
    let wanted = inner.as_mut_ptr().cast::<libc::c_void>();
    let got = unsafe { libc::mmap(wanted, inner.len(), libc::PROT_READ | libc::PROT_WRITE, libc::MAP_FIXED | libc::MAP_PRIVATE | libc::MAP_ANON, -1, 0) };
    if got == wanted {
        (from, to)
    } else {
        (0, 0)
    }
}

#[cfg(not(unix))]
fn given_back(_range: &mut [u8]) -> (usize, usize) {
    (0, 0)
}

pub(super) fn emptied(range: &mut [u8]) {
    let (from, to) = given_back(range);
    range[..from].fill(0);
    range[to..].fill(0);
}

pub(super) fn add_to_linker(linker: &mut Linker<ModuleCtx>) -> Result<(), Error> {
    linker.func_wrap("nautra_kernel", "vacate", |mut caller: Caller<'_, ModuleCtx>, m: i32, from: i64, to: i64| -> Result<i64, Error> {
        let memory = memory(&mut caller)?;
        let data = memory.data_mut(&mut caller);
        let Some((base, len)) = block(data, m) else { return Ok(0) };
        let (Ok(from), Ok(to)) = (usize::try_from(from), usize::try_from(to)) else { return Ok(0) };
        if from > to || to > len {
            return Ok(0);
        }
        emptied(&mut data[base + from..base + to]);
        Ok(1)
    })?;
    // The frames, which may be in a memory of their own (translated.rs, `Frames`).
    linker.func_wrap("nautra_kernel", "vacate_frames", |mut caller: Caller<'_, ModuleCtx>, m: i32, from: i64, to: i64| -> Result<i64, Error> {
        let held = frames_at(&mut caller, m)?;
        let (Ok(from), Ok(to)) = (usize::try_from(from), usize::try_from(to)) else { return Ok(0) };
        if from > to || to > held.len {
            return Ok(0);
        }
        let Some(range) = held.memory.data_mut(&mut caller).get_mut(held.base + from..held.base + to) else { return Ok(0) };
        emptied(range);
        Ok(1)
    })?;
    Ok(())
}
