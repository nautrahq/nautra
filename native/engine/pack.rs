// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest. Judgment still here: one error's wording (step 7).
//! What a kernel translated of an image's code, as one file that goes with the
//! image (ADR-0016).
//!
//! It holds the translated Wasm and the index that says which of the guest's
//! code each unit is for. It never holds native code: that is compiled by the
//! nautra that reads the pack, on its own machine. A pack is text and bytes from
//! elsewhere, so each name in it is checked before it is used as a file's, each
//! module against the digest it is named by, and each line of the index is one
//! this nautra would have written.

use std::collections::HashSet;
use std::io::Write;
use std::path::Path;

use sha2::{Digest, Sha256};

/// Says which module a line of an index names, and nothing for what is no such line.
pub(super) type UnitOf = fn(&str) -> Option<String>;

const MAGIC: &str = "nautra translated 1";
const MOST_UNITS: usize = 1 << 17;

fn files(dir: &Path) -> std::io::Result<Vec<String>> {
    let mut names: Vec<String> = std::fs::read_dir(dir)?.filter_map(|entry| entry.ok()?.file_name().into_string().ok()).collect();
    names.sort();
    Ok(names)
}

fn is_hex(name: &str, most: usize) -> bool {
    !name.is_empty() && name.len() <= most && name.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn digest(data: &[u8]) -> String {
    Sha256::digest(data).iter().map(|b| format!("{b:02x}")).collect()
}

/// A directory, or a new file, of the user's alone.
fn private_dir(dir: &Path) -> std::io::Result<()> {
    let mut making = std::fs::DirBuilder::new();
    making.recursive(true);
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(&mut making, 0o700);
    making.create(dir)
}

fn put(file: &Path, data: &[u8]) -> std::io::Result<()> {
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    options.open(file)?.write_all(data)
}

/// Writes what this program's kernels translated under `from` to the file `to`.
pub(super) fn write(from: &Path, to: &Path, kernels: &[String], unit_of: UnitOf) -> std::io::Result<()> {
    let mut out = std::io::BufWriter::new(std::fs::File::create(to)?);
    writeln!(out, "{MAGIC}")?;
    for name in kernels {
        let dir = from.join(name);
        if !dir.join("index").is_dir() {
            continue;
        }
        writeln!(out, "kernel {name} 0")?;
        let mut used = std::collections::BTreeSet::new();
        for shard in files(&dir.join("index"))?.into_iter().filter(|name| is_hex(name, 16)) {
            let text = std::fs::read_to_string(dir.join("index").join(&shard))?;
            let mut lines: Vec<&str> = text.lines().filter(|line| unit_of(line).is_some()).collect();
            lines.sort_unstable();
            lines.dedup();
            used.extend(lines.iter().filter_map(|line| unit_of(line)));
            let text: String = lines.iter().flat_map(|line| [line, "\n"]).collect();
            writeln!(out, "index {shard} {}", text.len())?;
            out.write_all(text.as_bytes())?;
        }
        for unit in used {
            let Ok(wasm) = std::fs::read(dir.join("wasm").join(&unit)) else { continue };
            writeln!(out, "wasm {unit} {}", wasm.len())?;
            out.write_all(&wasm)?;
        }
    }
    out.flush()
}

/// Puts what the pack `from` has for this program's kernels under `to`, and says
/// whether there was any: a pack another version of nautra made has none.
pub(super) fn read(from: &Path, to: &Path, kernels: &[String], unit_of: UnitOf) -> Result<bool, String> {
    let data = std::fs::read(from).map_err(|error| error.to_string())?;
    let broken = || "it is not a pack of translated code".to_string();
    if !data.starts_with(format!("{MAGIC}\n").as_bytes()) {
        return Err(broken());
    }
    let mut at = MAGIC.len() + 1;
    let mut dir = None;
    let mut found = false;
    let mut seen = HashSet::new();
    while at < data.len() {
        let end = at + data[at..].iter().take(256).position(|&b| b == b'\n').ok_or_else(broken)?;
        let words: Vec<&str> = std::str::from_utf8(&data[at..end]).map_err(|_| broken())?.split(' ').collect();
        let [kind, name, len] = words[..] else { return Err(broken()) };
        let len: usize = len.parse().map_err(|_| broken())?;
        let from = end + 1;
        let body = from.checked_add(len).and_then(|to| data.get(from..to)).ok_or_else(broken)?;
        at = from + len;
        if kind == "kernel" {
            dir = kernels.iter().find(|own| *own == name).map(|own| to.join(own));
            if let Some(dir) = &dir {
                found = true;
                for sub in ["index", "wasm"] {
                    private_dir(&dir.join(sub)).map_err(|error| error.to_string())?;
                }
            }
            continue;
        }
        let whole = match kind {
            "index" => is_hex(name, 16) && std::str::from_utf8(body).is_ok_and(|text| text.lines().all(|line| unit_of(line).is_some())),
            "wasm" => is_hex(name, 64) && digest(body) == name,
            _ => false,
        };
        if !whole || !seen.insert((dir.clone(), kind.to_owned(), name.to_owned())) || seen.len() > MOST_UNITS {
            return Err(broken());
        }
        if let Some(dir) = &dir {
            put(&dir.join(kind).join(name), body).map_err(|error| error.to_string())?;
        }
    }
    Ok(found)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn unit(line: &str) -> Option<String> {
        line.strip_suffix(" 0").filter(|unit| is_hex(unit, 64) && unit.len() == 64).map(str::to_owned)
    }

    fn place(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("nautra-pack-{}-{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn a_pack_gives_back_what_was_put_in_and_refuses_what_was_changed() {
        let (dir, own) = (place("back"), vec!["translated-0123456789abcdef".to_string()]);
        let kept = dir.join("from").join(&own[0]);
        for sub in ["index", "wasm"] {
            std::fs::create_dir_all(kept.join(sub)).unwrap();
        }
        let wasm = b"\0asm\x01\0\0\0".to_vec();
        let name = digest(&wasm);
        let line = format!("{name} 0");
        std::fs::write(kept.join("wasm").join(&name), &wasm).unwrap();
        std::fs::write(kept.join("wasm").join("0".repeat(64)), b"no line names it").unwrap();
        std::fs::write(kept.join("index").join("40"), format!("{line}\nnot a line\n")).unwrap();
        std::fs::write(kept.join("index").join("40.bundle"), "made here").unwrap();
        let file = dir.join("pack");
        write(&dir.join("from"), &file, &own, unit).unwrap();
        let to = dir.join("to");
        assert_eq!(read(&file, &to, &own, unit), Ok(true));
        assert_eq!(std::fs::read(to.join(&own[0]).join("wasm").join(&name)).unwrap(), wasm);
        assert_eq!(std::fs::read_to_string(to.join(&own[0]).join("index/40")).unwrap(), format!("{line}\n"));
        assert_eq!(files(&to.join(&own[0]).join("wasm")).unwrap().len(), 1);
        assert_eq!(read(&file, &dir.join("other"), &["translated-ffffffffffffffff".into()], unit), Ok(false));
        assert!(!dir.join("other").exists());

        let whole = std::fs::read(&file).unwrap();
        let module = whole.windows(5).position(|at| at == b"wasm ").unwrap();
        for k in 0..whole.len() {
            let mut changed = whole.clone();
            changed[k] ^= 1;
            std::fs::write(&file, &changed).unwrap();
            let said = read(&file, &dir.join("changed"), &own, unit);
            // Before the module are the names and the index, which the image's digest covers.
            assert!(said != Ok(true) || k < module, "a change at {k} was not seen");
            let _ = std::fs::remove_dir_all(dir.join("changed"));
        }
        let mut last = whole.clone();
        *last.last_mut().unwrap() ^= 1;
        std::fs::write(&file, &last).unwrap();
        assert!(read(&file, &dir.join("changed"), &own, unit).is_err());
        std::fs::write(&file, &whole[..whole.len() - 1]).unwrap();
        assert!(read(&file, &dir.join("cut"), &own, unit).is_err());
        for name in ["../../x", "..", "/etc/x", "40/../x", ""] {
            std::fs::write(&file, format!("{MAGIC}\nkernel {} 0\nindex {name} 0\n", own[0])).unwrap();
            assert!(read(&file, &dir.join("named"), &own, unit).is_err(), "{name}");
        }
        let _ = std::fs::remove_dir_all(&dir);
    }
}
