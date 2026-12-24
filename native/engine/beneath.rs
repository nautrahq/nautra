// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.

use std::fs::File;
use std::path::{Component, Path};

use cap_std::fs::Dir;

pub(crate) fn open_beneath(root: &Path, rest: &str) -> Option<File> {
    let rest = Path::new(rest);
    if rest.as_os_str().is_empty() || !rest.components().all(|part| matches!(part, Component::Normal(_))) {
        return None;
    }
    let dir = Dir::open_ambient_dir(root, cap_std::ambient_authority()).ok()?;
    let file = dir.open(rest).ok()?.into_std();
    file.metadata().ok().filter(|meta| meta.is_file())?;
    Some(file)
}

#[cfg(test)]
mod tests {
    use super::open_beneath;
    use std::io::Read;

    fn place(name: &str) -> std::path::PathBuf {
        let place = std::env::temp_dir().join(format!("nautra-beneath-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&place);
        std::fs::create_dir_all(place.join("root/sub")).unwrap();
        std::fs::create_dir_all(place.join("outside")).unwrap();
        std::fs::write(place.join("root/sub/kept.tar"), b"inside").unwrap();
        std::fs::write(place.join("outside/secret"), b"outside").unwrap();
        place
    }

    fn read(mut file: std::fs::File) -> String {
        let mut text = String::new();
        file.read_to_string(&mut text).unwrap();
        text
    }

    #[test]
    fn a_file_under_the_root_opens() {
        let place = place("plain");
        assert_eq!(read(open_beneath(&place.join("root"), "sub/kept.tar").unwrap()), "inside");
        let _ = std::fs::remove_dir_all(&place);
    }

    #[test]
    fn a_way_out_by_dots_or_by_an_absolute_path_is_refused() {
        let place = place("dots");
        let root = place.join("root");
        assert!(open_beneath(&root, "../outside/secret").is_none());
        assert!(open_beneath(&root, "sub/../../outside/secret").is_none());
        assert!(open_beneath(&root, place.join("outside/secret").to_str().unwrap()).is_none());
        assert!(open_beneath(&root, "").is_none());
        assert!(open_beneath(&root, "sub").is_none());
        let _ = std::fs::remove_dir_all(&place);
    }

    #[cfg(unix)]
    #[test]
    fn a_link_put_in_the_way_to_the_outside_is_refused() {
        let place = place("link");
        let root = place.join("root");
        std::os::unix::fs::symlink(place.join("outside/secret"), root.join("sub/to-file")).unwrap();
        std::os::unix::fs::symlink(place.join("outside"), root.join("to-dir")).unwrap();
        assert!(open_beneath(&root, "sub/to-file").is_none());
        assert!(open_beneath(&root, "to-dir/secret").is_none());
        std::fs::remove_dir_all(root.join("sub")).unwrap();
        std::os::unix::fs::symlink(place.join("outside"), root.join("sub")).unwrap();
        assert!(open_beneath(&root, "sub/secret").is_none());
        let _ = std::fs::remove_dir_all(&place);
    }
}
