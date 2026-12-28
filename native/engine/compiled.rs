// SPDX-License-Identifier: Apache-2.0
//! class: A — wasmtime/WASI host plumbing. Judgment still here: one error's wording (step 7).
//! A guest's compiled code, kept on disk between runs (ADR-0009).
//!
//! Compiling is most of a run's start: DuckDB's 43 MB takes about six
//! seconds, every time. The code wasmtime makes is kept in the directory the
//! request names, under the SHA-256 of the bytes it was made from and the
//! engine it was made for, and loaded from there the next time.
//!
//! What is loaded is native code, and is run as it is: nothing about it can
//! be checked against a digest the way a blob is. So it is read only from a
//! directory and a file that belong to the user nautra runs as and that no
//! other user can write, and only when wasmtime agrees it was made by this
//! version for this configuration. Anything else — no directory, a file
//! somebody else could have written, one that does not load — is passed
//! over, and the guest is compiled as it would have been. A file is written
//! whole and then renamed into place, so a reader never sees half of one.

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

use sha2::{Digest, Sha256};
use wasmtime::component::Component;
use wasmtime::{Engine, Module};

/// What a guest is compiled as.
pub(super) trait Code: Sized {
    const KIND: &'static str;
    const SEALED: bool = false;
    fn compile(engine: &Engine, bytes: &[u8]) -> wasmtime::Result<Self>;
    fn serialize(&self) -> wasmtime::Result<Vec<u8>>;
    /// # Safety
    /// The file is native code for `engine`; see the module's note.
    unsafe fn load(engine: &Engine, file: &Path) -> wasmtime::Result<Self>;
    fn built_in(_: &Engine, _: &[u8]) -> Option<Self> {
        None
    }
}

impl Code for Module {
    const KIND: &'static str = "module";
    fn compile(engine: &Engine, bytes: &[u8]) -> wasmtime::Result<Self> {
        Module::from_binary(engine, bytes)
    }
    fn serialize(&self) -> wasmtime::Result<Vec<u8>> {
        Module::serialize(self)
    }
    unsafe fn load(engine: &Engine, file: &Path) -> wasmtime::Result<Self> {
        unsafe { Module::deserialize_file(engine, file) }
    }
    fn built_in(engine: &Engine, bytes: &[u8]) -> Option<Self> {
        super::kernel_code(engine, bytes)
    }
}

pub(super) struct Small(pub(super) Module);

#[cfg(target_os = "linux")]
fn thinned(module: Module) -> Small {
    let range = module.image_range();
    let page = usize::try_from(unsafe { libc::sysconf(libc::_SC_PAGESIZE) }).unwrap_or(65536);
    let (first, last) = ((range.start as usize).next_multiple_of(page), range.end as usize / page * page);
    let empty = |at: usize| unsafe { std::slice::from_raw_parts(at as *const u64, page / 8) }.iter().all(|&word| word == 0);
    let mut at = first;
    while at < last {
        let from = at;
        while at < last && empty(at) {
            at += page;
        }
        if at > from {
            unsafe { libc::madvise(from as *mut libc::c_void, at - from, libc::MADV_DONTNEED) };
        }
        at += page;
    }
    Small(module)
}

#[cfg(not(target_os = "linux"))]
fn thinned(module: Module) -> Small {
    Small(module)
}

impl Code for Small {
    const KIND: &'static str = "module";
    fn compile(engine: &Engine, bytes: &[u8]) -> wasmtime::Result<Self> {
        Module::from_binary(engine, &super::translated::hinted(bytes)).map(thinned)
    }
    fn serialize(&self) -> wasmtime::Result<Vec<u8>> {
        self.0.serialize()
    }
    unsafe fn load(engine: &Engine, file: &Path) -> wasmtime::Result<Self> {
        let bytes = fs::read(file)?;
        unsafe { Module::deserialize(engine, bytes) }.map(thinned)
    }
}

pub(super) struct Sealed(pub(super) Module);

impl Code for Sealed {
    const KIND: &'static str = "sealed";
    const SEALED: bool = true;
    fn compile(engine: &Engine, bytes: &[u8]) -> wasmtime::Result<Self> {
        Module::from_binary(engine, &super::translated::hinted(bytes)).map(|module| Sealed(thinned(module).0))
    }
    fn serialize(&self) -> wasmtime::Result<Vec<u8>> {
        self.0.serialize()
    }
    unsafe fn load(engine: &Engine, file: &Path) -> wasmtime::Result<Self> {
        let bytes = unsealed(fs::read(file)?).ok_or_else(|| wasmtime::Error::msg("kept code does not match its seal"))?;
        unsafe { Module::deserialize(engine, bytes) }.map(|module| Sealed(thinned(module).0))
    }
}

fn sealed(mut data: Vec<u8>) -> Vec<u8> {
    let seal = ring::digest::digest(&ring::digest::SHA256, &data);
    data.extend_from_slice(seal.as_ref());
    data
}

fn unsealed(mut data: Vec<u8>) -> Option<Vec<u8>> {
    let body = data.len().checked_sub(32)?;
    if ring::digest::digest(&ring::digest::SHA256, &data[..body]).as_ref() != &data[body..] {
        return None;
    }
    data.truncate(body);
    Some(data)
}

impl Code for Component {
    const KIND: &'static str = "component";
    fn compile(engine: &Engine, bytes: &[u8]) -> wasmtime::Result<Self> {
        Component::from_binary(engine, bytes)
    }
    fn serialize(&self) -> wasmtime::Result<Vec<u8>> {
        Component::serialize(self)
    }
    unsafe fn load(engine: &Engine, file: &Path) -> wasmtime::Result<Self> {
        unsafe { Component::deserialize_file(engine, file) }
    }
}

/// The file a guest's code is kept in: its bytes' digest, and the engine's
/// compatibility with what made it, so that another configuration or
/// another version of wasmtime finds another file.
fn file_for<C: Code>(dir: &Path, engine: &Engine, bytes: &[u8]) -> PathBuf {
    let mut made_by = Sha256::new();
    std::hash::Hash::hash(&engine.precompile_compatibility_hash(), &mut Hasher(&mut made_by));
    let engine_id = hex(&made_by.finalize()[..8]);
    dir.join(format!("{}-{}-{engine_id}.cwasm", C::KIND, hex(&mark(bytes))))
}

pub(super) fn has_sealed(dir: &Path, engine: &Engine, digest: &str) -> bool {
    has::<Sealed>(dir, engine, digest)
}

pub(super) fn has_small(dir: &Path, engine: &Engine, digest: &str) -> bool {
    has::<Small>(dir, engine, digest)
}

fn has<C: Code>(dir: &Path, engine: &Engine, digest: &str) -> bool {
    let mut made_by = Sha256::new();
    std::hash::Hash::hash(&engine.precompile_compatibility_hash(), &mut Hasher(&mut made_by));
    let engine_id = hex(&made_by.finalize()[..8]);
    dir.join(format!("{}-{digest}-{engine_id}.cwasm", C::KIND)).is_file()
}

pub(super) fn kept_mapped(dir: &Path, engine: &Engine, digest: &str) -> Option<Module> {
    let mut made_by = Sha256::new();
    std::hash::Hash::hash(&engine.precompile_compatibility_hash(), &mut Hasher(&mut made_by));
    let engine_id = hex(&made_by.finalize()[..8]);
    let file = dir.join(format!("{}-{digest}-{engine_id}.cwasm", Small::KIND));
    if !(trusted(dir) && trusted(&file)) {
        return None;
    }
    unsafe { Module::deserialize_file(engine, &file) }.ok()
}

pub(super) fn kept_sealed(dir: &Path, engine: &Engine, digest: &str) -> Option<Sealed> {
    let mut made_by = Sha256::new();
    std::hash::Hash::hash(&engine.precompile_compatibility_hash(), &mut Hasher(&mut made_by));
    let engine_id = hex(&made_by.finalize()[..8]);
    let file = dir.join(format!("{}-{digest}-{engine_id}.cwasm", Sealed::KIND));
    if !(trusted(dir) && trusted(&file)) {
        return None;
    }
    unsafe { Sealed::load(engine, &file) }.ok()
}

pub(super) type Mark = [u8; 32];

pub(super) fn mark(bytes: &[u8]) -> Mark {
    let mut out = [0; 32];
    out.copy_from_slice(ring::digest::digest(&ring::digest::SHA256, bytes).as_ref());
    out
}

pub(super) fn written(mark: &Mark) -> String {
    hex(mark)
}

pub(super) fn read(text: &str) -> Option<Mark> {
    let mut out = [0; 32];
    if text.len() != 64 || !text.is_ascii() {
        return None;
    }
    for (k, byte) in out.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&text[k * 2..k * 2 + 2], 16).ok()?;
    }
    Some(out)
}

/// The guest compiled for `engine`: loaded from `dir` when it was kept
/// there, else compiled and kept for the next run. With no directory, it is
/// compiled and nothing is kept.
pub(super) fn code<C: Code>(dir: Option<&Path>, engine: &Engine, bytes: &[u8]) -> wasmtime::Result<C> {
    if let Some(made) = C::built_in(engine, bytes) {
        return Ok(made);
    }
    let Some(dir) = dir else { return C::compile(engine, bytes) };
    let file = file_for::<C>(dir, engine, bytes);
    if trusted(dir) && trusted(&file) {
        // SAFETY: the file is the user's own, in a directory only the user
        // can write, and wasmtime refuses one made by another version or
        // for another configuration.
        if let Ok(loaded) = unsafe { C::load(engine, &file) } {
            return Ok(loaded);
        }
    }
    let made = C::compile(engine, bytes)?;
    // Keeping it is a convenience: a run does not fail for want of it.
    let _ = keep(dir, &file, &made);
    Ok(made)
}

fn keep<C: Code>(dir: &Path, file: &Path, made: &C) -> std::io::Result<()> {
    make_private_dir(dir)?;
    if !trusted(dir) {
        return Ok(());
    }
    let data = made.serialize().map_err(std::io::Error::other)?;
    let data = if C::SEALED { sealed(data) } else { data };
    let scratch = dir.join(format!(".{}.{}", std::process::id(), file.file_name().and_then(|n| n.to_str()).unwrap_or("code")));
    {
        let mut out = private_file(&scratch)?;
        out.write_all(&data)?;
        if !C::SEALED {
            out.sync_all()?;
        }
    }
    fs::rename(&scratch, file).or_else(|error| {
        let _ = fs::remove_file(&scratch);
        Err(error)
    })
}

#[cfg(unix)]
fn make_private_dir(dir: &Path) -> std::io::Result<()> {
    use std::os::unix::fs::DirBuilderExt;
    match fs::DirBuilder::new().recursive(true).mode(0o700).create(dir) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => Ok(()),
        Err(error) => Err(error),
    }
}

#[cfg(not(unix))]
fn make_private_dir(dir: &Path) -> std::io::Result<()> {
    fs::create_dir_all(dir)
}

#[cfg(unix)]
fn private_file(path: &Path) -> std::io::Result<fs::File> {
    use std::os::unix::fs::OpenOptionsExt;
    fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(path)
}

#[cfg(not(unix))]
fn private_file(path: &Path) -> std::io::Result<fs::File> {
    fs::OpenOptions::new().write(true).create_new(true).open(path)
}

/// Whether a path is the user's own and no other user can write it: not a
/// link, owned by this user, and writable by neither group nor others.
#[cfg(unix)]
fn trusted(path: &Path) -> bool {
    use std::os::unix::fs::MetadataExt;
    match fs::symlink_metadata(path) {
        Ok(meta) => !meta.file_type().is_symlink() && meta.uid() == super::files::user() && meta.mode() & 0o022 == 0,
        Err(_) => false,
    }
}

#[cfg(not(unix))]
fn trusted(path: &Path) -> bool {
    fs::symlink_metadata(path).map(|meta| !meta.file_type().is_symlink()).unwrap_or(false)
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Feeds what `Hash` writes into a SHA-256.
struct Hasher<'a>(&'a mut Sha256);

impl std::hash::Hasher for Hasher<'_> {
    fn finish(&self) -> u64 {
        0
    }
    fn write(&mut self, bytes: &[u8]) {
        self.0.update(bytes);
    }
}
