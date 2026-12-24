// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.

use std::fs::File;
use std::path::PathBuf;

use serde_json::Value;
use wasmtime::{Caller, Error, Linker};

use super::translated::{block, memory};
use super::ModuleCtx;

#[derive(Default)]
pub(super) struct Layers {
    mounts: Vec<(String, PathBuf)>,
    open: Vec<(File, u64)>,
}

impl Layers {
    pub(super) fn of(request: &Value) -> Self {
        let mounts = request["mounts"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|mount| mount["readonly"].as_bool().unwrap_or(false))
            .filter_map(|mount| Some((mount["guest"].as_str()?.trim_end_matches('/').to_owned(), PathBuf::from(mount["host"].as_str()?))))
            .collect();
        Layers { mounts, open: Vec::new() }
    }

    fn found(&self, path: &str) -> Option<File> {
        self.mounts.iter().find_map(|(guest, host)| {
            let rest = path.strip_prefix(guest.as_str())?.strip_prefix('/')?;
            super::beneath::open_beneath(host, rest)
        })
    }

    fn opened(&mut self, path: &str) -> i64 {
        let Some(file) = self.found(path) else { return -1 };
        let Ok(meta) = file.metadata() else { return -1 };
        if !meta.is_file() {
            return -1;
        }
        let mut magic = [0u8; 2];
        if read_at(&file, &mut magic, 0) == 2 && magic == [0x1f, 0x8b] {
            return -1;
        }
        self.open.push((file, meta.len()));
        self.open.len() as i64 - 1
    }

    fn size(&self, id: i64) -> i64 {
        usize::try_from(id).ok().and_then(|id| self.open.get(id)).map_or(-1, |(_, size)| i64::try_from(*size).unwrap_or(-1))
    }
}

#[cfg(unix)]
fn read_at(file: &File, out: &mut [u8], from: u64) -> i64 {
    use std::os::unix::fs::FileExt;
    let mut done = 0;
    while done < out.len() {
        match file.read_at(&mut out[done..], from + done as u64) {
            Ok(0) => break,
            Ok(n) => done += n,
            Err(error) if error.kind() == std::io::ErrorKind::Interrupted => {}
            Err(_) => return -1,
        }
    }
    done as i64
}

#[cfg(not(unix))]
fn read_at(_file: &File, _out: &mut [u8], _from: u64) -> i64 {
    -1
}

pub(super) fn add_to_linker(linker: &mut Linker<ModuleCtx>) -> Result<(), Error> {
    linker.func_wrap("nautra_kernel", "layer_open", |mut caller: Caller<'_, ModuleCtx>, path: i32| -> Result<i64, Error> {
        let memory = memory(&mut caller)?;
        let (data, ctx) = memory.data_and_store_mut(&mut caller);
        let Some((base, len)) = block(data, path) else { return Ok(-1) };
        let Ok(path) = std::str::from_utf8(&data[base..base + len]) else { return Ok(-1) };
        Ok(ctx.layers.opened(path))
    })?;
    linker.func_wrap("nautra_kernel", "layer_size", |caller: Caller<'_, ModuleCtx>, id: i64| -> i64 { caller.data().layers.size(id) })?;
    linker.func_wrap("nautra_kernel", "layer_read", |mut caller: Caller<'_, ModuleCtx>, id: i64, out: i32, to: i64, from: i64, count: i64| -> Result<i64, Error> {
        let (Ok(id), Ok(to), Ok(from), Ok(count)) = (usize::try_from(id), usize::try_from(to), u64::try_from(from), usize::try_from(count)) else { return Ok(-1) };
        let memory = memory(&mut caller)?;
        let (data, ctx) = memory.data_and_store_mut(&mut caller);
        let Some((base, len)) = block(data, out) else { return Ok(-1) };
        let Some(end) = to.checked_add(count).filter(|&end| end <= len) else { return Ok(-1) };
        let Some((file, _)) = ctx.layers.open.get(id) else { return Ok(-1) };
        Ok(read_at(file, &mut data[base + to..base + end], from))
    })?;
    Ok(())
}
