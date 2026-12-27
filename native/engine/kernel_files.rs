// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.
//! What a Linux guest changed of a file in a directory it may write to goes to
//! this machine's file where it changed, and nowhere else: a run that is killed
//! at any moment leaves the rest of the file as it was.

use std::path::PathBuf;

use cap_std::fs::Dir;
use serde_json::Value;
use wasmtime::{Caller, Error, Linker};

use super::in_place::{changed, told, Change};
use super::translated::{block, memory};
use super::ModuleCtx;

/// The kernel is to write the file itself.
const NOT_HERE: i64 = -38;

#[derive(Default)]
pub(super) struct Files {
    mounts: Vec<(String, PathBuf, Option<Dir>)>,
}

impl Files {
    pub(super) fn of(request: &Value) -> Self {
        let mut mounts: Vec<_> = request["mounts"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|mount| !mount["readonly"].as_bool().unwrap_or(false))
            .filter_map(|mount| Some((mount["guest"].as_str()?.trim_end_matches('/').to_owned(), PathBuf::from(mount["host"].as_str()?), None)))
            .collect();
        // The mount deepest down is the one a path is in.
        mounts.sort_by_key(|(guest, _, _)| std::cmp::Reverse(guest.len()));
        Files { mounts }
    }

    fn put(&mut self, path: &str, change: &Change) -> i64 {
        let found = self.mounts.iter_mut().find_map(|(guest, host, dir)| Some((path.strip_prefix(guest.as_str())?.strip_prefix('/')?, host, dir)));
        let Some((rest, host, dir)) = found else { return NOT_HERE };
        if dir.is_none() {
            *dir = Dir::open_ambient_dir(&*host, cap_std::ambient_authority()).ok();
        }
        let Some(dir) = dir else { return NOT_HERE };
        changed(dir, rest, change).map_or_else(|error| told(&error), |()| 0)
    }
}

pub(super) fn add_to_linker(linker: &mut Linker<ModuleCtx>) -> Result<(), Error> {
    linker.func_wrap("nautra_kernel", "file_put", |mut caller: Caller<'_, ModuleCtx>, path: i32, data: i32, at: i64, had: i64, size: i64, sync: i64| -> Result<i64, Error> {
        let memory = memory(&mut caller)?;
        let (bytes, ctx) = memory.data_and_store_mut(&mut caller);
        let (Some((from, len)), Some((base, count)), Ok(at)) = (block(bytes, path), block(bytes, data), u64::try_from(at)) else { return Ok(NOT_HERE) };
        let Ok(path) = std::str::from_utf8(&bytes[from..from + len]) else { return Ok(NOT_HERE) };
        Ok(ctx.files.put(path, &Change { data: &bytes[base..base + count], at, had, size, sync: sync != 0 }))
    })?;
    Ok(())
}
