// SPDX-License-Identifier: Apache-2.0
//! A guest's arm64 code run on the processor itself, inside a 4 GiB sandbox
//! (c/ncpu.h says what each of these does). Linux on arm64 only: elsewhere
//! `ncpu_available` answers 0, and nothing else here may be called.

use std::os::raw::{c_int, c_void};

/// One address space of a guest's.
#[repr(C)]
pub struct Ncpu {
    _private: [u8; 0],
}

/// Where a 64 KiB page of the guest's is in the memory file: 1 with `*offset`
/// set, 0 when the page has nothing behind it. It is called from a signal's
/// handler too.
pub type Where = unsafe extern "C" fn(arg: *mut c_void, page: u32, offset: *mut u64) -> c_int;

/// How many words the registers take, as nautra's kernel keeps them.
pub const REGISTERS: usize = 128;

#[cfg(all(target_os = "linux", target_arch = "aarch64"))]
mod sys {
    use super::{c_int, c_void, Ncpu, Where};

    extern "C" {
        pub fn ncpu_available() -> c_int;
        pub fn ncpu_open(memory_fd: c_int, where_: Where, arg: *mut c_void) -> *mut Ncpu;
        pub fn ncpu_close(cpu: *mut Ncpu);
        pub fn ncpu_run(cpu: *mut Ncpu, registers: *mut u64, budget: i64) -> i64;
        pub fn ncpu_stopped_at(cpu: *mut Ncpu) -> i64;
        pub fn ncpu_pages_changed(cpu: *mut Ncpu, guest: u32, length: u64);
        pub fn ncpu_code_changed(cpu: *mut Ncpu, guest: u32, length: u64);
        pub fn ncpu_counts(cpu: *mut Ncpu, counts: *mut u64);
    }
}

#[cfg(not(all(target_os = "linux", target_arch = "aarch64")))]
#[allow(clippy::missing_safety_doc)]
mod sys {
    use super::{c_int, c_void, Ncpu, Where};

    pub unsafe fn ncpu_available() -> c_int {
        0
    }
    pub unsafe fn ncpu_open(_memory_fd: c_int, _where: Where, _arg: *mut c_void) -> *mut Ncpu {
        std::ptr::null_mut()
    }
    pub unsafe fn ncpu_close(_cpu: *mut Ncpu) {}
    pub unsafe fn ncpu_run(_cpu: *mut Ncpu, _registers: *mut u64, _budget: i64) -> i64 {
        0
    }
    pub unsafe fn ncpu_stopped_at(_cpu: *mut Ncpu) -> i64 {
        -1
    }
    pub unsafe fn ncpu_pages_changed(_cpu: *mut Ncpu, _guest: u32, _length: u64) {}
    pub unsafe fn ncpu_code_changed(_cpu: *mut Ncpu, _guest: u32, _length: u64) {}
    pub unsafe fn ncpu_counts(_cpu: *mut Ncpu, _counts: *mut u64) {}
}

pub use sys::*;
