// SPDX-License-Identifier: Apache-2.0
// A directory that outlives the run, for the kernel's --mount: WASI's file calls
// over a map of paths. files: Map of path to Uint8Array, or null for a directory;
// saved(path, bytes | null | undefined) is told each change: undefined is "gone".
// The kernel writes a changed file out whole, so bytes are always all of it. A
// symbolic link is not told, as in every mount of the kernel.
const SUCCESS = 0, BADF = 8, EXIST = 20, INVAL = 28, ISDIR = 31, NOENT = 44, NOTDIR = 54, NOTEMPTY = 55;
const DIRECTORY = 3, REGULAR = 4, PREOPEN = 4, FIRST = 5;
// The descriptors from here on are not the shelf's.
export const PAST = 1000;
const O_CREAT = 1, O_DIRECTORY = 2, O_EXCL = 4, O_TRUNC = 8;
const FDFLAG_APPEND = 1;
const DIRENT = 24;
const enc = new TextEncoder(), dec = new TextDecoder();

export function createShelf({ files, saved, memory }) {
  // Where the kernel's own permissions let it write (kernel/almide.toml).
  const root = "/nautra-mounts/0";
  const all = new Map(files);
  const open = new Map();
  const u8 = () => new Uint8Array(memory().buffer);
  const dv = () => new DataView(memory().buffer);
  // "a/./b/" is "a/b"; "" is the shelf itself. A path that leaves it is refused.
  const clean = (path) => {
    const parts = [];
    for (const part of path.split("/")) {
      if (part === "" || part === ".") continue;
      if (part === "..") { if (!parts.length) return null; parts.pop(); } else parts.push(part);
    }
    return parts.join("/");
  };
  const at = (fd, ptr, len) => {
    const dir = fd === PREOPEN ? "" : open.get(fd)?.path;
    return dir === undefined ? null : clean(`${dir}/${dec.decode(u8().slice(ptr, ptr + len))}`);
  };
  const kind = (path) => (path === "" ? DIRECTORY : !all.has(path) ? 0 : all.get(path) === null ? DIRECTORY : REGULAR);
  const parent = (path) => (path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "");
  const under = (path) => [...all.keys()].filter((k) => path === "" || k.startsWith(`${path}/`));
  const names = (path) => under(path).map((k) => (path === "" ? k : k.slice(path.length + 1))).filter((k) => !k.includes("/"));
  const put = (path, data) => { all.set(path, data); saved(path, data); };
  const gone = (path) => { all.delete(path); saved(path, undefined); };
  const stat = (buf, path) => {
    u8().fill(0, buf, buf + 64);
    dv().setUint8(buf + 16, kind(path));
    dv().setBigUint64(buf + 24, 1n, true);
    dv().setBigUint64(buf + 32, BigInt(all.get(path)?.length ?? 0), true);
    return SUCCESS;
  };
  const pieces = (ptr, n) => Array.from({ length: n }, (_, k) => [dv().getUint32(ptr + k * 8, true), dv().getUint32(ptr + k * 8 + 4, true)]);
  const total = (out, n) => { dv().setUint32(out, n, true); return SUCCESS; };
  const free = () => { for (let fd = FIRST; fd < PAST; fd++) if (!open.has(fd)) return fd; return -1; };

  const calls = {
    fd_prestat_get: (fd, buf) => { dv().setUint8(buf, 0); dv().setUint32(buf + 4, enc.encode(root).length, true); return SUCCESS; },
    fd_prestat_dir_name: (fd, buf, len) => { u8().set(enc.encode(root).subarray(0, len), buf); return SUCCESS; },
    path_open: (dir, _look, ptr, len, how, _rights, _inherit, flags, out) => {
      const path = at(dir, ptr, len);
      if (path === null) return NOENT;
      let is = kind(path);
      if (how & O_DIRECTORY && is === REGULAR) return NOTDIR;
      if (how & O_CREAT && how & O_EXCL && is) return EXIST;
      if (!is) {
        if (!(how & O_CREAT)) return NOENT;
        if (kind(parent(path)) !== DIRECTORY) return NOENT;
        put(path, new Uint8Array());
        is = REGULAR;
      }
      if (how & O_TRUNC) { if (is === DIRECTORY) return ISDIR; if (all.get(path).length) put(path, new Uint8Array()); }
      const fd = free();
      if (fd < 0) return INVAL;
      open.set(fd, { path, at: flags & FDFLAG_APPEND ? all.get(path).length : 0 });
      return total(out, fd);
    },
    path_filestat_get: (dir, _flags, ptr, len, buf) => { const path = at(dir, ptr, len); return path === null || !kind(path) ? NOENT : stat(buf, path); },
    fd_filestat_get: (fd, buf) => stat(buf, fd === PREOPEN ? "" : open.get(fd).path),
    fd_readdir: (fd, buf, room, cookie, out) => {
      const path = fd === PREOPEN ? "" : open.get(fd).path;
      if (kind(path) !== DIRECTORY) return NOTDIR;
      const list = [".", "..", ...names(path)];
      let used = 0;
      for (let k = Number(cookie); k < list.length && used < room; k++) {
        const name = enc.encode(list[k]), one = new Uint8Array(DIRENT + name.length), view = new DataView(one.buffer);
        view.setBigUint64(0, BigInt(k + 1), true);
        view.setBigUint64(8, BigInt(k + 1), true);
        view.setUint32(16, name.length, true);
        view.setUint8(20, k < 2 ? DIRECTORY : kind(path === "" ? list[k] : `${path}/${list[k]}`));
        one.set(name, DIRENT);
        const n = Math.min(one.length, room - used);
        u8().set(one.subarray(0, n), buf + used);
        used += n;
      }
      return total(out, used);
    },
    path_create_directory: (dir, ptr, len) => {
      const path = at(dir, ptr, len);
      if (path === null) return NOENT;
      if (kind(path)) return EXIST;
      if (kind(parent(path)) !== DIRECTORY) return NOENT;
      put(path, null);
      return SUCCESS;
    },
    path_remove_directory: (dir, ptr, len) => {
      const path = at(dir, ptr, len);
      if (!path || !kind(path)) return NOENT;
      if (kind(path) !== DIRECTORY) return NOTDIR;
      if (under(path).length) return NOTEMPTY;
      gone(path);
      return SUCCESS;
    },
    path_unlink_file: (dir, ptr, len) => {
      const path = at(dir, ptr, len);
      if (!path || !kind(path)) return NOENT;
      if (kind(path) === DIRECTORY) return ISDIR;
      gone(path);
      return SUCCESS;
    },
    path_rename: (dir, ptr, len, toDir, toPtr, toLen) => {
      const from = at(dir, ptr, len), to = at(toDir, toPtr, toLen);
      if (!from || !to || !kind(from) || kind(parent(to)) !== DIRECTORY) return NOENT;
      if (from === to) return SUCCESS;
      if (to.startsWith(`${from}/`)) return INVAL;
      if (kind(to) === DIRECTORY && under(to).length) return NOTEMPTY;
      const moved = [from, ...under(from)].map((k) => [k, all.get(k)]);
      for (const [k, data] of moved) put(to + k.slice(from.length), data);
      for (const [k] of moved.reverse()) gone(k);
      return SUCCESS;
    },
    fd_close: (fd) => { open.delete(fd); return SUCCESS; },
    fd_write: (fd, ptr, n, out) => {
      const f = open.get(fd), had = f && all.get(f.path);
      if (!had) return BADF;
      const parts = pieces(ptr, n), size = parts.reduce((k, [, len]) => k + len, 0);
      const next = new Uint8Array(Math.max(had.length, f.at + size));
      next.set(had);
      for (const [base, len] of parts) { next.set(u8().subarray(base, base + len), f.at); f.at += len; }
      put(f.path, next);
      return total(out, size);
    },
    fd_read: (fd, ptr, n, out) => {
      const f = open.get(fd), data = f && all.get(f.path);
      if (!data) return BADF;
      let done = 0;
      for (const [base, len] of pieces(ptr, n)) { const got = data.subarray(f.at, f.at + len); u8().set(got, base); f.at += got.length; done += got.length; if (got.length < len) break; }
      return total(out, done);
    },
  };
  return {
    root,
    // fd_read is one the kernel may wait in, so it is wrapped where it is made and asks here.
    mine: (fd) => open.has(fd),
    read: calls.fd_read,
    // Puts the shelf's calls before the others': its own descriptors are answered here.
    over(wasi) {
      for (const [name, own] of Object.entries(calls)) {
        if (name === "fd_read") continue;
        const other = wasi[name];
        wasi[name] = (fd, ...rest) => (fd < PREOPEN || fd >= PAST ? other(fd, ...rest) : fd === PREOPEN || open.has(fd) ? own(fd, ...rest) : BADF);
      }
    },
  };
}
