// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.
//! Part of a file is written where it is, and the rest is left alone.

use std::fs::File;
use std::io::{Error as Failure, ErrorKind};
use std::path::{Component, Path};

use cap_std::fs::{Dir, OpenOptions};

/// What the kernel is told in place of an error number: the file is not there,
/// or is not as long as it was when the kernel last wrote it.
const NOT_THE_SAME: i64 = -116;

/// What to do to a file: the bytes go to `at`, then it is `size` long (if not
/// below 0), then it is on the disk (`sync`). `had` is how long it was, or below 0.
pub(crate) struct Change<'a> {
    pub data: &'a [u8],
    pub at: u64,
    pub had: i64,
    pub size: i64,
    pub sync: bool,
}

/// Changes the file at `rest` in `dir`. Nothing outside `dir` is reached.
pub(crate) fn changed(dir: &Dir, rest: &str, change: &Change) -> std::io::Result<()> {
    let rest = Path::new(rest);
    if rest.as_os_str().is_empty() || !rest.components().all(|part| matches!(part, Component::Normal(_))) {
        return Err(ErrorKind::NotFound.into());
    }
    let file = dir.open_with(rest, OpenOptions::new().write(true))?.into_std();
    let meta = file.metadata()?;
    if !meta.is_file() || u64::try_from(change.had).is_ok_and(|had| had != meta.len()) {
        return Err(ErrorKind::NotFound.into());
    }
    write_at(&file, change.data, change.at)?;
    if let Ok(size) = u64::try_from(change.size) {
        if file.metadata()?.len() != size {
            file.set_len(size)?;
        }
    }
    if change.sync {
        synced(&file)?;
    }
    Ok(())
}

/// As a program's own fsync is on this system. On macOS that leaves the bytes to
/// the drive, which `sync_data` would wait for, for tens of milliseconds.
#[cfg(target_os = "macos")]
fn synced(file: &File) -> std::io::Result<()> {
    use std::os::fd::AsRawFd;
    // SAFETY: the descriptor is the file's own, open for as long as `file` is.
    if unsafe { libc::fsync(file.as_raw_fd()) } == 0 { Ok(()) } else { Err(Failure::last_os_error()) }
}

#[cfg(not(target_os = "macos"))]
fn synced(file: &File) -> std::io::Result<()> {
    file.sync_data()
}

#[cfg(unix)]
fn write_at(file: &File, data: &[u8], at: u64) -> std::io::Result<()> {
    std::os::unix::fs::FileExt::write_all_at(file, data, at)
}

#[cfg(not(unix))]
fn write_at(mut file: &File, data: &[u8], at: u64) -> std::io::Result<()> {
    use std::io::{Seek, SeekFrom, Write};
    file.seek(SeekFrom::Start(at))?;
    file.write_all(data)
}

/// An error as the number Linux has for it.
pub(crate) fn told(error: &Failure) -> i64 {
    match error.kind() {
        ErrorKind::NotFound => NOT_THE_SAME,
        ErrorKind::PermissionDenied => -13,
        ErrorKind::StorageFull => -28,
        ErrorKind::QuotaExceeded => -122,
        ErrorKind::FileTooLarge => -27,
        ErrorKind::ReadOnlyFilesystem => -30,
        _ => -5,
    }
}

#[cfg(test)]
mod tests {
    use super::{changed, told, Change};
    use cap_std::fs::Dir;

    fn place(name: &str) -> std::path::PathBuf {
        let place = std::env::temp_dir().join(format!("nautra-in-place-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&place);
        std::fs::create_dir_all(place.join("root/sub")).unwrap();
        std::fs::write(place.join("root/sub/db"), b"0123456789").unwrap();
        std::fs::write(place.join("outside"), b"outside").unwrap();
        place
    }

    fn put(place: &std::path::Path, rest: &str, data: &[u8], at: u64, had: i64, size: i64) -> i64 {
        let dir = Dir::open_ambient_dir(place.join("root"), cap_std::ambient_authority()).unwrap();
        changed(&dir, rest, &Change { data, at, had, size, sync: true }).map_or_else(|error| told(&error), |()| 0)
    }

    #[test]
    fn only_what_changed_is_written() {
        let place = place("part");
        let now = || std::fs::read(place.join("root/sub/db")).unwrap();
        assert_eq!(put(&place, "sub/db", b"ab", 3, 10, -1), 0);
        assert_eq!(now(), b"012ab56789");
        assert_eq!(put(&place, "sub/db", b"", 0, 10, 4), 0);
        assert_eq!(now(), b"012a");
        assert_eq!(put(&place, "sub/db", b"z", 6, -1, 8), 0);
        assert_eq!(now(), b"012a\0\0z\0");
        let _ = std::fs::remove_dir_all(&place);
    }

    #[test]
    fn a_file_of_another_length_or_gone_is_left_alone() {
        let place = place("other");
        assert_eq!(put(&place, "sub/db", b"ab", 3, 9, -1), -116);
        assert_eq!(put(&place, "sub/none", b"ab", 0, -1, -1), -116);
        assert_eq!(std::fs::read(place.join("root/sub/db")).unwrap(), b"0123456789");
        assert!(!place.join("root/sub/none").exists());
        let _ = std::fs::remove_dir_all(&place);
    }

    #[cfg(unix)]
    #[test]
    fn nothing_outside_is_reached() {
        let place = place("out");
        std::os::unix::fs::symlink(place.join("outside"), place.join("root/link")).unwrap();
        for rest in ["../outside", "sub/../../outside", "link", "", place.join("outside").to_str().unwrap()] {
            assert_ne!(put(&place, rest, b"changed", 0, -1, -1), 0, "{rest}");
        }
        assert_eq!(std::fs::read(place.join("outside")).unwrap(), b"outside");
        let _ = std::fs::remove_dir_all(&place);
    }
}
