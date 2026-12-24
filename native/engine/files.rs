// SPDX-License-Identifier: Apache-2.0
//! class: D — OS plumbing. Removed at step 6b, with the audit and the record that use it.
//! The files nautra writes about a run: its audit record, its journal and a
//! background run's log. What a run did, the requests it sent and what it
//! printed are the user's business alone, so each is made readable and
//! writable by the user only, and none is opened through a symbolic link: a
//! path somebody else pointed elsewhere does not make nautra write there.

use std::fs::{File, OpenOptions};
use std::io;

/// Opens `path` to append to it, making it when it is not there (or, with
/// `fresh`, refusing when it is).
pub(super) fn append(path: &str, fresh: bool) -> io::Result<File> {
    let mut options = OpenOptions::new();
    options.append(true);
    if fresh {
        options.create_new(true);
    } else {
        options.create(true);
    }
    private(&mut options);
    options.open(path)
}

/// Opens a file that is there, to append to it, not through a link.
pub(super) fn append_existing(path: &str) -> io::Result<File> {
    let mut options = OpenOptions::new();
    options.append(true);
    private(&mut options);
    options.open(path)
}

#[cfg(unix)]
fn private(options: &mut OpenOptions) {
    use std::os::unix::fs::OpenOptionsExt;
    options.mode(0o600).custom_flags(libc::O_NOFOLLOW);
}

#[cfg(not(unix))]
fn private(_options: &mut OpenOptions) {}

/// The user nautra runs as.
#[cfg(unix)]
pub(super) fn user() -> u32 {
    // SAFETY: getuid has no preconditions and cannot fail.
    unsafe { libc::getuid() }
}
