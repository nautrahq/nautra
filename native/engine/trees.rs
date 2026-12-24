// SPDX-License-Identifier: Apache-2.0
//! class: D — OS plumbing. Judgment still here: one error's wording (step 7).
//! Whole directories: copied, listed, compared and changed, for a directory
//! a workload is given a copy of (src/staged.almd). What counts as a change
//! and what is put back are decided there.
//!
//! What a workload left in its copy is whatever it likes, so nothing here
//! follows a symbolic link, in the copy or in the directory it goes back to.

use std::ffi::OsString;
use std::fs;
use std::io::{self, Error, ErrorKind, Read, Write};
use std::os::unix::fs::{DirBuilderExt, MetadataExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};

use cap_fs_ext::{DirExt, FollowSymlinks, OpenOptionsFollowExt};
use cap_std::fs::{Dir, OpenOptions, OpenOptionsExt};
use serde_json::{json, Value};

/// Copies a directory to a path where nothing is: links as links, with modes
/// and times. Sockets, pipes and devices are left out.
pub(super) fn copy(from: &Path, to: &Path) -> io::Result<()> {
    if clone(from, to).is_ok() {
        return Ok(());
    }
    fs::create_dir(to)?;
    for entry in fs::read_dir(from)? {
        let entry = entry?;
        let (from, to) = (entry.path(), to.join(entry.file_name()));
        copy_one(&from, &to).map_err(|error| match error.kind() {
            ErrorKind::Other => error,
            _ => Error::other(format!("{}: {error}", from.display())),
        })?;
    }
    let facts = fs::symlink_metadata(from)?;
    fs::File::open(to)?.set_modified(facts.modified()?)?;
    fs::set_permissions(to, facts.permissions())
}

fn copy_one(from: &Path, to: &Path) -> io::Result<()> {
    let facts = fs::symlink_metadata(from)?;
    if facts.is_dir() {
        copy(from, to)
    } else if facts.is_symlink() {
        std::os::unix::fs::symlink(fs::read_link(from)?, to)
    } else if facts.is_file() {
        fs::copy(from, to)?;
        fs::set_permissions(to, fs::Permissions::from_mode(facts.mode() & 0o777 | 0o200))?;
        fs::OpenOptions::new().append(true).open(to)?.set_modified(facts.modified()?)?;
        fs::set_permissions(to, facts.permissions())
    } else {
        Ok(())
    }
}

/// The whole directory at once, sharing its blocks until either is written.
#[cfg(target_os = "macos")]
fn clone(from: &Path, to: &Path) -> io::Result<()> {
    use std::os::unix::ffi::OsStrExt;
    let path = |path: &Path| std::ffi::CString::new(path.as_os_str().as_bytes()).map_err(|_| Error::from(ErrorKind::InvalidInput));
    let (from, to) = (path(from)?, path(to)?);
    // SAFETY: both are paths that end in a NUL and live through the call.
    match unsafe { libc::clonefile(from.as_ptr(), to.as_ptr(), 0) } {
        0 => Ok(()),
        _ => Err(Error::last_os_error()),
    }
}

#[cfg(not(target_os = "macos"))]
fn clone(_from: &Path, _to: &Path) -> io::Result<()> {
    Err(ErrorKind::Unsupported.into())
}

/// Everything in a directory, each as `[path, kind, mode, mark, target]`. The
/// mark is another one after anything was written to a file: the system keeps
/// the time of the last change itself, and no program sets it.
pub(super) fn list(root: &Path) -> io::Result<Value> {
    let mut found = Vec::new();
    list_into(root, Path::new(""), &mut found)?;
    Ok(Value::Array(found))
}

fn text(path: &Path) -> io::Result<&str> {
    path.to_str().ok_or_else(|| Error::other(format!("{}: its name is not UTF-8", path.display())))
}

fn list_into(root: &Path, under: &Path, found: &mut Vec<Value>) -> io::Result<()> {
    let mut entries = fs::read_dir(root.join(under))?.collect::<io::Result<Vec<_>>>()?;
    entries.sort_by_key(fs::DirEntry::file_name);
    for entry in entries {
        let path = under.join(entry.file_name());
        let facts = fs::symlink_metadata(root.join(&path))?;
        let mark = format!("{}.{}.{}.{}", facts.ino(), facts.len(), facts.ctime(), facts.ctime_nsec());
        let mode = facts.mode() & 0o777;
        if facts.is_dir() {
            found.push(json!([text(&path)?, "directory", mode, "", ""]));
            list_into(root, &path, found)?;
        } else if facts.is_symlink() {
            let target = fs::read_link(root.join(&path))?;
            found.push(json!([text(&path)?, "link", 0, mark, text(&target)?]));
        } else if facts.is_file() {
            found.push(json!([text(&path)?, "file", mode, mark, ""]));
        }
    }
    Ok(())
}

/// Whether two files hold the same bytes.
pub(super) fn same(one: &Path, other: &Path) -> io::Result<bool> {
    let open = |path: &Path| {
        let mut options = fs::OpenOptions::new();
        std::os::unix::fs::OpenOptionsExt::custom_flags(options.read(true), libc::O_NOFOLLOW | libc::O_NONBLOCK);
        options.open(path)
    };
    let (mut one, mut other) = (open(one)?, open(other)?);
    if one.metadata()?.len() != other.metadata()?.len() {
        return Ok(false);
    }
    let (mut left, mut right) = (vec![0; 1 << 16], vec![0; 1 << 16]);
    loop {
        let read = one.read(&mut left)?;
        if read == 0 {
            return Ok(other.read(&mut right[..1])? == 0);
        }
        if other.read_exact(&mut right[..read]).is_err() || left[..read] != right[..read] {
            return Ok(false);
        }
    }
}

/// The directory that holds `path`, and its name in it, walked from `root`
/// without following a link.
fn within(root: &Dir, path: &str) -> io::Result<(Dir, OsString)> {
    let mut at = root.try_clone()?;
    let mut parts = Path::new(path).components().peekable();
    while let Some(part) = parts.next() {
        let Component::Normal(name) = part else { break };
        if parts.peek().is_none() {
            return Ok((at, name.to_owned()));
        }
        at = at.open_dir_nofollow(name)?;
    }
    Err(ErrorKind::InvalidInput.into())
}

/// Makes one change in `to`: `["remove", path]`, `["remove-directory", path]`,
/// `["directory", path, mode]`, `["link", path, target]` or `["file", path,
/// mode]`, whose bytes are those of the same path in `from`.
fn change(from: &Dir, to: &Dir, asked: &Value) -> io::Result<()> {
    let part = |at: usize| asked[at].as_str().unwrap_or_default();
    let mode = asked[2].as_u64().unwrap_or_default() as u32 & 0o777;
    let (directory, name) = within(to, part(1))?;
    match part(0) {
        "remove" => directory.remove_file(name),
        "remove-directory" => directory.remove_dir(name),
        "directory" => {
            if !directory.symlink_metadata(&name).is_ok_and(|facts| facts.is_dir()) {
                directory.create_dir(&name)?;
            }
            let mode = cap_std::fs::Permissions::from_std(fs::Permissions::from_mode(mode));
            directory.open_dir_nofollow(&name)?.set_permissions(".", mode)
        }
        "link" => directory.symlink_contents(part(2), name),
        "file" => {
            let (source, source_name) = within(from, part(1))?;
            let mut options = OpenOptions::new();
            options.read(true).follow(FollowSymlinks::No).custom_flags(libc::O_NONBLOCK);
            let mut source = source.open_with(source_name, &options)?.into_std();
            if !source.metadata()?.is_file() {
                return Err(ErrorKind::InvalidInput.into());
            }
            // A reader of the directory sees the old file or the new one.
            let beside = format!(".nautra-{}.new", std::process::id());
            let mut options = OpenOptions::new();
            options.write(true).create_new(true).mode(0o600);
            let mut file = directory.open_with(&beside, &options)?.into_std();
            io::copy(&mut source, &mut file)
                .and_then(|_| file.flush())
                .and_then(|()| file.set_permissions(fs::Permissions::from_mode(mode)))
                .and_then(|()| directory.rename(&beside, &directory, &name))
                .inspect_err(|_| {
                    let _ = directory.remove_file(&beside);
                })
        }
        _ => Err(ErrorKind::InvalidInput.into()),
    }
}

/// Makes changes in the directory `to`, in their order, and stops at the
/// first that fails.
pub(super) fn apply(from: &Path, to: &Path, changes: &[Value]) -> io::Result<()> {
    let open = |path: &Path| Dir::open_ambient_dir(path, cap_std::ambient_authority());
    let (from, to) = (open(from)?, open(to)?);
    for asked in changes {
        change(&from, &to, asked).map_err(|error| Error::other(format!("{}: {error}", asked[1].as_str().unwrap_or_default())))?;
    }
    Ok(())
}

/// One of the above, asked for by src/engine.almd: `{"ok": …}`, or `{"error": …}`.
pub(super) fn answer(request: &Value) -> Value {
    let path = |name: &str| PathBuf::from(request[name].as_str().unwrap_or_default());
    let nothing = |()| Value::Null;
    let done = match request["do"].as_str() {
        Some("real") => fs::canonicalize(path("from")).and_then(|real| text(&real).map(Value::from)),
        Some("make") => fs::DirBuilder::new().recursive(true).mode(0o700).create(path("from")).map(nothing),
        Some("copy") => copy(&path("from"), &path("to")).map(nothing),
        Some("list") => list(&path("from")),
        Some("same") => same(&path("from"), &path("to")).map(Value::Bool),
        Some("apply") => {
            let changes = request["changes"].as_array().map_or(&[][..], Vec::as_slice);
            apply(&path("from"), &path("to"), changes).map(nothing)
        }
        _ => Err(ErrorKind::InvalidInput.into()),
    };
    match done {
        Ok(value) => json!({ "ok": value }),
        Err(error) => json!({ "error": error.to_string() }),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    fn place(name: &str) -> PathBuf {
        let place = std::env::temp_dir().join(format!("nautra-trees-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&place);
        fs::create_dir(&place).unwrap();
        place
    }

    #[test]
    fn a_copy_has_the_same_files_modes_times_and_links() {
        let place = place("copy");
        let from = place.join("from");
        fs::create_dir_all(from.join("d/e")).unwrap();
        fs::write(from.join("d/x"), "x").unwrap();
        fs::set_permissions(from.join("d/x"), fs::Permissions::from_mode(0o440)).unwrap();
        symlink("../d/x", from.join("d/link")).unwrap();
        symlink("/nowhere", from.join("broken")).unwrap();
        let old = std::time::UNIX_EPOCH + std::time::Duration::from_secs(1_000_000_000);
        fs::File::open(from.join("d/x")).unwrap().set_modified(old).unwrap();
        copy(&from, &place.join("to")).unwrap();
        let facts = fs::metadata(place.join("to/d/x")).unwrap();
        assert_eq!((facts.mode() & 0o777, facts.modified().unwrap()), (0o440, old));
        assert_eq!(fs::read_link(place.join("to/broken")).unwrap(), Path::new("/nowhere"));
        let shown = |root: &Path| -> Vec<Value> {
            let listed = list(root).unwrap();
            listed.as_array().unwrap().iter().map(|entry| json!([entry[0], entry[1], entry[2], entry[4]])).collect()
        };
        assert_eq!(shown(&from), shown(&place.join("to")));
        assert_eq!(shown(&from).len(), 5);
        assert!(copy(&from, &place.join("to")).is_err());
        fs::remove_dir_all(place).unwrap();
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn macos_copies_a_directory_at_once() {
        let place = place("clone");
        fs::create_dir_all(place.join("from/d")).unwrap();
        fs::write(place.join("from/d/x"), "x").unwrap();
        clone(&place.join("from"), &place.join("to")).unwrap();
        fs::write(place.join("to/d/x"), "written").unwrap();
        assert_eq!(fs::read_to_string(place.join("from/d/x")).unwrap(), "x");
        fs::remove_dir_all(place).unwrap();
    }

    #[test]
    fn a_written_file_has_another_mark_even_with_its_old_time() {
        let place = place("mark");
        fs::write(place.join("f"), "one").unwrap();
        let before = list(&place).unwrap();
        let time = fs::metadata(place.join("f")).unwrap().modified().unwrap();
        std::thread::sleep(std::time::Duration::from_millis(20));
        fs::write(place.join("f"), "two").unwrap();
        fs::File::options().append(true).open(place.join("f")).unwrap().set_modified(time).unwrap();
        assert_ne!(before, list(&place).unwrap());
        fs::remove_dir_all(place).unwrap();
    }

    #[test]
    fn changes_are_made_and_follow_no_link() {
        let place = place("apply");
        let (from, to, outside) = (place.join("from"), place.join("to"), place.join("outside"));
        for dir in [&from.join("new"), &to.join("old"), &outside] {
            fs::create_dir_all(dir).unwrap();
        }
        fs::write(from.join("new/run.sh"), "echo").unwrap();
        fs::write(from.join("f"), "after").unwrap();
        fs::write(to.join("f"), "before").unwrap();
        fs::write(to.join("old/x"), "x").unwrap();
        fs::write(outside.join("f"), "outside").unwrap();
        let steps = [
            json!(["remove", "old/x"]),
            json!(["remove-directory", "old"]),
            json!(["directory", "new", 0o755]),
            json!(["file", "new/run.sh", 0o4755]),
            json!(["file", "f", 0o600]),
            json!(["link", "l", "new/run.sh"]),
        ];
        apply(&from, &to, &steps).unwrap();
        assert_eq!(fs::read_to_string(to.join("f")).unwrap(), "after");
        assert_eq!(fs::metadata(to.join("new/run.sh")).unwrap().mode() & 0o7777, 0o755);
        assert_eq!(fs::read_link(to.join("l")).unwrap(), Path::new("new/run.sh"));
        assert_eq!(fs::read_dir(&to).unwrap().count(), 3);

        symlink(&outside, to.join("way")).unwrap();
        symlink(outside.join("f"), from.join("secret")).unwrap();
        fs::create_dir(from.join("way")).unwrap();
        fs::write(from.join("way/f"), "written").unwrap();
        for step in [json!(["file", "way/f", 0o600]), json!(["remove", "way/f"]), json!(["file", "secret", 0o600]), json!(["file", "../outside/f", 0o600]), json!(["directory", "way", 0o755])] {
            assert!(apply(&from, &to, &[step]).is_err());
        }
        assert_eq!(fs::read_to_string(outside.join("f")).unwrap(), "outside");
        assert!(!to.join("secret").exists());
        assert_eq!(fs::read_dir(&to).unwrap().count(), 4);
        fs::remove_dir_all(place).unwrap();
    }

    #[test]
    fn files_are_compared_by_what_they_hold() {
        let place = place("same");
        let file = |name: &str, data: &[u8]| {
            fs::write(place.join(name), data).unwrap();
            place.join(name)
        };
        let long = vec![7; 200_000];
        let mut other = long.clone();
        other[199_999] = 8;
        let (a, b, c) = (file("a", &long), file("b", &long), file("c", &other));
        assert!(same(&a, &b).unwrap());
        assert!(!same(&a, &c).unwrap());
        assert!(!same(&a, &file("d", b"")).unwrap());
        fs::remove_dir_all(place).unwrap();
    }
}
