import { run as sealed } from "./sealed.mjs";
import { createShelf, PAST } from "./shelf.mjs";

const SUCCESS = 0, BADF = 8, NOENT = 44, INVAL = 28, NOTDIR = 54, ROFS = 69;
const PAYLOAD = 12;
const AT_PC = 256, AT_STOP = 280, AT_CACHE = 400, CACHE_SLOTS = 65536;
// The guest registers a translated region takes and passes on as arguments (kernel/src/translate.almd).
const CARRIED = [0, 1, 2, 3, 19, 20, 21, 31];
const enc = new TextEncoder();

class Exit extends Error {
  constructor(code) {
    super(`exit ${code}`);
    this.code = code;
  }
}

function pipe() {
  const chunks = [];
  let ended = false;
  let wake = null;
  let changed = false; // since net_wait_us last told the kernel
  const poke = () => {
    changed = true;
    const w = wake;
    wake = null;
    if (w) w();
  };
  return {
    push(bytes) {
      if (!ended && bytes.length) chunks.push(bytes);
      poke();
    },
    end() {
      ended = true;
      poke();
    },
    get waiting() {
      return chunks.reduce((n, c) => n + c.length, 0);
    },
    get ended() {
      return ended && chunks.length === 0;
    },
    get done() {
      return ended;
    },
    news() {
      const had = changed;
      changed = false;
      return had;
    },
    take(most) {
      const out = [];
      let n = 0;
      while (chunks.length && n < most) {
        const c = chunks[0];
        const k = Math.min(c.length, most - n);
        out.push(c.subarray(0, k));
        n += k;
        if (k === c.length) chunks.shift();
        else chunks[0] = c.subarray(k);
      }
      const all = new Uint8Array(n);
      let at = 0;
      for (const c of out) {
        all.set(c, at);
        at += c.length;
      }
      return all;
    },
    async read() {
      while (!chunks.length && !ended) await new Promise((r) => (wake = r));
      return chunks.length ? this.take(Infinity) : null;
    },
    until() {
      return chunks.length || ended ? Promise.resolve() : new Promise((r) => (wake = r));
    },
  };
}

// WebKit up to iOS 27.2 kills the page on a tail call from one Wasm instance to another
// (bugs.webkit.org/show_bug.cgi?id=325447), which is how one translated region goes on to the
// next. There, a region is told that there is no next one, and returns to the loop below, which
// calls it: a plain call between instances is safe.
// Firefox 162 is told the same: where one region goes on to the next by itself, the guest now and
// then computes something wrong. Three at a time, about four starts of Rails in ten failed, and
// none of 12 without.
// Every browser on iOS is WebKit; only Chromium's also say Chrome.
const agent = globalThis.navigator?.userAgent ?? "";
const tailCalls = !/Firefox\//.test(agent) && !(/AppleWebKit\//.test(agent) && !/Chrom(e|ium)\//.test(agent));

// The loop, in Wasm: going back to JavaScript after every region is several times slower, and a
// carried register is an f64 that a JavaScript engine may change when its bits are a NaN's.
//   none(pc) = -1                    what a region is given for find where it may not go on
//   go(mem, size, regs, budget, done, cache, slot):
//     loop
//       twice what was left, one more when the kernel goes on, and the carried registers =
//         code[slot](mem, size, budget - done, regs.pc, 0, the carried registers)
//       total = budget - what was left
//       if total <= done, return done;  done = total
//       if done >= budget or regs.stop, return done
//       slot = the cache's answer for regs.pc, or find(regs.pc);  if slot < 0, return done
const uleb = (n) => (n < 128 ? [n] : [(n & 127) | 128, ...uleb(n >> 7)]);
const section = (id, body) => [id, ...uleb(body.length), ...body];
const named = (s) => [s.length, ...enc.encode(s)];
const func = (locals, body) => [...uleb(locals.length + body.length + 1), ...locals, ...body, 0x0b];
const I32 = 0x7f, I64 = 0x7e, F64 = 0x7c;
const EIGHT = CARRIED.map(() => F64);
const get = (n) => [0x20, n], set = (n) => [0x21, n], tee = (n) => [0x22, n];
const load = (offset) => [0x29, 3, ...uleb(offset)];
const leave = [0x04, 0x40, ...get(4), 0x0f, 0x0b]; // if: return done
const LOOP = new Uint8Array([
  0, 0x61, 0x73, 0x6d, 1, 0, 0, 0,
  ...section(1, [3, 0x60, 13, I32, I64, I64, I64, I64, ...EIGHT, 9, I64, ...EIGHT, 0x60, 1, I64, 1, I32, 0x60, 7, I32, I64, I32, I64, I64, I32, I32, 1, I64]),
  ...section(2, [3, ...named("env"), ...named("memory"), 2, 0, 0, ...named("env"), ...named("code"), 1, 0x70, 0, 0, ...named("env"), ...named("find"), 0, 1]),
  ...section(3, [2, 1, 2]),
  ...section(7, [2, ...named("none"), 0, 1, ...named("go"), 0, 2]),
  ...section(10, [2,
    ...func([0], [0x41, 0x7f]),
    ...func([3, 1, I64, 1, I64, 1, I32], [
      0x03, 0x40,
      ...get(2), ...load(AT_PC), ...set(8),
      ...get(3),
      ...get(0), ...get(1), ...get(3), ...get(4), 0x7d, ...get(8), 0x42, 0, ...CARRIED.flatMap((n) => [...get(2), 0x2b, 3, ...uleb(n * 8)]), ...get(6), 0x11, 0, 0,
      ...CARRIED.map(() => 0x1a), 0x42, 1, 0x87, 0x7d, ...set(7),
      ...get(7), ...get(4), 0x57, ...leave,
      ...get(7), ...set(4),
      ...get(4), ...get(3), 0x59, ...leave,
      ...get(2), ...load(AT_STOP), 0x50, 0x45, ...leave,
      ...get(2), ...load(AT_PC), ...set(8),
      ...get(5), 0x04, 0x40,
      ...get(5), ...get(8), 0x42, 2, 0x88, 0xa7, 0x41, ...[0xff, 0xff, 3], 0x71, 0x41, 4, 0x74, 0x6a, ...tee(9),
      ...load(0), ...get(8), 0x51, 0x04, 0x40,
      ...get(9), ...load(8), 0xa7, ...set(6), 0x0c, 2,
      0x0b, 0x0b,
      ...get(8), 0x10, 0, ...tee(6), 0x41, 0, 0x48, ...leave,
      0x0c, 0, 0x0b, 0x00,
    ])]),
]);

// shelf: a directory of the guest's that outlives the run (see shelf.mjs). output: what the
// guest writes, as it is, with the number it was written to; without it, write gets a terminal's text.
export async function createLinux({ write = () => {}, output, shelf, layers, args, names = [], env: given = [], files: placed = [], connect, refused = () => {}, kernel = "kernel.wasm", memoryMiB = 64, translate = true, chain = tailCalls, publish = [], workdir, user, translated = () => {}, codeMiB = 32 }) {
  const codeMost = codeMiB * 1048576;
  const module = await WebAssembly.compileStreaming(fetch(kernel));
  const files = new Map([...layers, ...placed].map((l) => [l.name, l.data]));
  const kept = shelf ? createShelf({ ...shelf, memory: () => memory }) : null;
  const argv = ["nautra_kernel", ...(kept ? ["--mount", `${kept.root}:${shelf.guest}`] : []), ...layers.flatMap((l) => ["--layer", `/layers/${l.name}`]), "--memory", String(memoryMiB), ...(user ? ["--user", user] : []), ...(workdir ? ["--workdir", workdir] : []), ...names.flatMap((n) => ["--name", n]), ...placed.flatMap((f) => ["--file", `${f.path}=/layers/${f.name}`]), ...given.flatMap((e) => ["--env", e]), "--", ...args];
  const open = new Map();
  let nextFd = PAST; // below it are the preopened directories and the shelf's
  const stdin = pipe();
  const conns = new Map();
  let nextConn = 1;
  // The guest's ports that open() reaches: a door opens when the guest listens there.
  const doors = publish.map((port) => ({ port, id: 0, queue: [], bell: pipe() }));
  let memory = null;
  let framesAt = 0;
  // One view of each kind, made again when the memory has grown: they are asked for at every call.
  let bytesOf = null;
  let numbersOf = null;
  const u8 = () => (bytesOf?.buffer === memory.buffer ? bytesOf : (bytesOf = new Uint8Array(memory.buffer)));
  const dv = () => (numbersOf?.buffer === memory.buffer ? numbersOf : (numbersOf = new DataView(memory.buffer)));
  const monotonic = () => BigInt(Math.round(performance.now() * 1e6));
  const unsigned = (f) => (...given) => {
    for (let k = 0; k < given.length; k++) if (typeof given[k] === "number") given[k] >>>= 0;
    return f(...given);
  };
  // An address of the guest's, which has 48 bits at most, as a number: a BigInt is made anew each time.
  const address = (at) => dv().getUint32(at, true) + dv().getUint32(at + 4, true) * 4294967296;
  const suspending = (f) => new WebAssembly.Suspending(unsigned(f));
  const all = (group) => Object.fromEntries(Object.entries(group).map(([name, f]) => [name, typeof f === "function" ? unsigned(f) : f]));
  const block = (handle) => ({ base: handle + PAYLOAD, len: dv().getUint32(handle + 4, true) });
  const text = (ptr, len) => new TextDecoder().decode(u8().subarray(ptr, ptr + len));
  const iovs = (ptr, n) => Array.from({ length: n }, (_, k) => [dv().getUint32(ptr + k * 8, true), dv().getUint32(ptr + k * 8 + 4, true)]);
  const putStrings = (list, ptrs, buf) => {
    let at = buf;
    list.forEach((s, k) => {
      const b = enc.encode(s + "\0");
      dv().setUint32(ptrs + k * 4, at, true);
      u8().set(b, at);
      at += b.length;
    });
    return SUCCESS;
  };
  const sizes = (list, count, size) => {
    dv().setUint32(count, list.length, true);
    dv().setUint32(size, list.reduce((n, s) => n + enc.encode(s).length + 1, 0), true);
    return SUCCESS;
  };
  const filestat = (buf, size) => {
    u8().fill(0, buf, buf + 64);
    dv().setUint8(buf + 16, 4);
    dv().setBigUint64(buf + 24, 1n, true);
    dv().setBigUint64(buf + 32, BigInt(size), true);
    return SUCCESS;
  };
  const lookup = (path) => files.get(path.replace(/^\/?layers\/?/, "").replace(/^\//, ""));
  const toTerminal = (bytes) => write(new TextDecoder().decode(bytes).replace(/\r?\n/g, "\r\n"));
  // How often code runs before it is translated. A browser keeps several times a translation's size in
  // memory; at 200 rather than 50, web applications start about as fast and take 11 to 18% less.
  const env = ["NAUTRA_KERNEL_HOT=200"];

  const wasi = {
    args_sizes_get: (c, s) => sizes(argv, c, s),
    args_get: (p, b) => putStrings(argv, p, b),
    environ_sizes_get: (c, s) => sizes(env, c, s),
    environ_get: (p, b) => putStrings(env, p, b),
    clock_time_get: (id, _precision, out) => {
      const ns = id === 0 ? BigInt(Date.now()) * 1000000n : monotonic();
      dv().setBigUint64(out, ns, true);
      return SUCCESS;
    },
    random_get: (buf, len) => {
      crypto.getRandomValues(u8().subarray(buf, buf + len));
      return SUCCESS;
    },
    proc_exit: (code) => {
      throw new Exit(code);
    },
    fd_prestat_get: (fd, buf) => {
      if (fd !== 3) return BADF;
      dv().setUint8(buf, 0);
      dv().setUint32(buf + 4, enc.encode("/layers").length, true);
      return SUCCESS;
    },
    fd_prestat_dir_name: (fd, buf, len) => {
      if (fd !== 3) return BADF;
      u8().set(enc.encode("/layers").subarray(0, len), buf);
      return SUCCESS;
    },
    path_open: (_dirfd, _dirflags, path, len, _oflags, _rights, _inherit, _fdflags, out) => {
      const data = lookup(text(path, len));
      if (!data) return NOENT;
      const fd = nextFd++;
      open.set(fd, { data, at: 0 });
      dv().setUint32(out, fd, true);
      return SUCCESS;
    },
    path_filestat_get: (_fd, _flags, path, len, buf) => {
      const data = lookup(text(path, len));
      return data ? filestat(buf, data.length) : NOENT;
    },
    fd_filestat_get: (fd, buf) => {
      const f = open.get(fd);
      return f ? filestat(buf, f.data.length) : BADF;
    },
    fd_readdir: () => NOTDIR,
    path_create_directory: () => ROFS,
    path_remove_directory: () => ROFS,
    path_unlink_file: () => ROFS,
    path_rename: () => ROFS,
    fd_close: (fd) => (open.delete(fd) ? SUCCESS : SUCCESS),
    fd_write: (fd, ptr, n, out) => {
      let total = 0;
      for (const [base, len] of iovs(ptr, n)) {
        if (fd === 1 || fd === 2) output ? output(fd, u8().slice(base, base + len)) : toTerminal(u8().slice(base, base + len));
        total += len;
      }
      dv().setUint32(out, total, true);
      return SUCCESS;
    },
    fd_read: suspending(async (fd, ptr, n, out) => {
      let total = 0;
      if (fd === 0) {
        await stdin.until();
        for (const [base, len] of iovs(ptr, n)) {
          const got = stdin.take(len);
          u8().set(got, base);
          total += got.length;
          if (got.length < len) break;
        }
      } else if (kept?.mine(fd)) return kept.read(fd, ptr, n, out);
      else {
        const f = open.get(fd);
        if (!f) return BADF;
        for (const [base, len] of iovs(ptr, n)) {
          const got = f.data.subarray(f.at, f.at + len);
          u8().set(got, base);
          f.at += got.length;
          total += got.length;
          if (got.length < len) break;
        }
      }
      dv().setUint32(out, total, true);
      return SUCCESS;
    }),
  };

  if (kept) kept.over(wasi);
  let translating = translate;
  let between = null; // the loop's none and go
  const jit = {
    pages: new Set(),
    table: new WebAssembly.Table({ element: "anyfunc", initial: 0 }),
    runs: [],
    entries: new Map(),
    heads: new Map(),
    spans: new Map(),
    cache: 0,
    space: 0n,
    // The modules the regions came in, and the turn each was last used in. While there is more than the
    // most, a turn is a second: then the cache is emptied, so that what still runs is asked for again.
    modules: new Map(),
    of: new Map(),
    turn: 0,
    since: 0,
    held: 0,
    make(first, count, size) {
      let live = 0;
      for (let k = first; k < first + count; k++) if (jit.runs[k]) {
        jit.of.set(k, first);
        live++;
      }
      jit.modules.set(first, { count, size, turn: jit.turn, live });
      jit.held += size;
    },
    // Gives up what was used longest ago, and nothing that was used in the last five turns.
    next() {
      const now = performance.now();
      if (jit.held <= codeMost || now - jit.since < 1000) return;
      const old = [...jit.modules].filter(([, m]) => m.turn < jit.turn - 5).sort(([, a], [, b]) => a.turn - b.turn);
      for (const [first, { count }] of old) {
        if (jit.held * 4 <= codeMost * 3) break;
        for (let k = first; k < first + count; k++) jit.lose(k);
      }
      jit.since = now;
      jit.turn++;
      jit.wipe();
    },
    lose(slot) {
      if (!jit.runs[slot]) return;
      jit.table.set(slot, null);
      jit.runs[slot] = null;
      const { space, starts } = jit.heads.get(slot);
      const own = jit.entries.get(space);
      for (const pc of starts) if (own?.get(pc) === slot) own.delete(pc);
      jit.heads.delete(slot);
      jit.spans.delete(slot);
      const first = jit.of.get(slot);
      jit.of.delete(slot);
      const module = jit.modules.get(first);
      if (--module.live > 0) return;
      jit.held -= module.size;
      jit.modules.delete(first);
    },
    wipe() {
      if (jit.cache) u8().fill(0, jit.cache, jit.cache + CACHE_SLOTS * 16);
    },
    // The slot of what starts at pc in a space.
    at: (space, pc) => jit.entries.get(space)?.get(pc),
    find: (pc) => {
      const slot = jit.at(jit.space, Number(pc));
      if (slot === undefined) return -1;
      const module = jit.modules.get(jit.of.get(slot));
      if (module) module.turn = jit.turn;
      if (jit.cache) {
        const at = jit.cache + (Number((BigInt.asUintN(64, pc) >> 2n) & BigInt(CACHE_SLOTS - 1))) * 16;
        dv().setBigInt64(at, pc, true);
        dv().setBigInt64(at + 8, BigInt(slot), true);
      }
      return slot;
    },
  };
  const nautra_kernel = {
    exit: (code) => {
      throw new Exit(Number(code));
    },
    load: suspending(async (space, m, code, heads, spans) => {
      if (!translating) return -1n;
      const longs = (h) => {
        const { base, len } = block(h);
        return Array.from({ length: len >> 3 }, (_, k) => dv().getBigInt64(base + k * 8, true));
      };
      const { base, len } = block(code);
      const wasm = u8().slice(base, base + len);
      const pairs = longs(heads);
      const triples = longs(spans);
      let count = 0;
      for (let k = 1; k < pairs.length; k += 2) count = Math.max(count, Number(pairs[k]) + 1);
      try {
        const { instance } = await WebAssembly.instantiate(wasm, { env: { memory, code: jit.table, find: chain ? jit.find : between.none, crypto: unsigned((op, rb, d, n, m) => (op === 32 ? dv().setBigInt64(rb + d, monotonic(), true) : sealed(op, u8().subarray(rb + 512, rb + 1024), d, n, m))) } });
        const first = jit.table.grow(count);
        for (let k = 0; k < count; k++) {
          const run = instance.exports[String(k)];
          if (!run) continue;
          jit.table.set(first + k, run);
          jit.runs[first + k] = run;
          const own = [];
          for (let t = 0; t + 2 < triples.length; t += 3) if (Number(triples[t]) === k) own.push([triples[t + 1], triples[t + 2]]);
          jit.spans.set(first + k, own);
          for (const [lo, hi] of own) for (let page = lo >> 12n; page <= (hi - 1n) >> 12n; page++) jit.pages.add(page);
          jit.heads.set(first + k, { space, starts: [] });
        }
        for (let p = 0; p + 1 < pairs.length; p += 2) {
          const slot = first + Number(pairs[p + 1]);
          if (!jit.runs[slot]) continue;
          const pc = Number(pairs[p]);
          if (!jit.entries.has(space)) jit.entries.set(space, new Map());
          jit.entries.get(space).set(pc, slot);
          jit.heads.get(slot).starts.push(pc);
        }
        jit.make(first, count, wasm.length);
        translated(count, wasm.length);
        return BigInt(first);
      } catch (e) {
        translating = false;
        return -1n;
      }
    }),
    enter: (space, mem, regs, cache, budget) => {
      if (!translating) return -1n;
      jit.next();
      const area = block(cache);
      if (area.len >= CACHE_SLOTS * 16) {
        if (jit.cache !== area.base || jit.space !== space) {
          jit.cache = area.base;
          jit.space = space;
          jit.wipe();
        }
      } else jit.cache = 0;
      jit.space = space;
      const g = block(mem);
      const r = block(regs);
      if (r.len < 1024) return 0n;
      // Where the frames start: what a region adds to a place among them.
      const frames = BigInt(framesAt ? block(framesAt).base : 0);
      dv().setUint32(r.base + AT_CACHE, chain ? jit.cache : 0, true);
      let done = 0n;
      while (done < budget) {
        if (dv().getBigInt64(r.base + AT_STOP, true) !== 0n) break;
        const slot = jit.at(space, address(r.base + AT_PC));
        const run = slot === undefined ? null : jit.runs[slot];
        if (!run) break;
        jit.modules.get(jit.of.get(slot)).turn = jit.turn;
        const total = between.go(g.base, frames, r.base, budget, done, jit.cache, slot);
        if (total <= done) break;
        done = total;
      }
      return done;
    },
    // Whether a region is still there: 1, or -1 once it is given up.
    ready: (id) => (jit.runs[Number(id)] ? 1n : -1n),
    clear: (space, lo, hi) => {
      if (hi <= lo) return 0n;
      const first = lo >> 12n;
      const last = (hi - 1n) >> 12n;
      let found = last - first > 65536n;
      for (let page = first; !found && page <= last; page++) found = jit.pages.has(page);
      if (!found) return 0n;
      let gone = 0;
      for (const [slot, spans] of jit.spans) {
        if (!spans.some(([a, b]) => a < hi && lo < b)) continue;
        const heads = jit.heads.get(slot);
        if (heads.space !== space || !heads.starts.length) continue;
        const own = jit.entries.get(space);
        for (const pc of heads.starts) if (own?.get(pc) === slot) own.delete(pc);
        heads.starts = [];
        gone++;
      }
      if (!jit.entries.get(space)?.size) jit.entries.delete(space);
      if (gone) jit.wipe();
      return BigInt(gone);
    },
    drop: (id) => {
      const slot = Number(id);
      if (!(slot < jit.runs.length)) return -1n;
      jit.lose(slot);
      jit.wipe();
      return 0n;
    },
    // The kernel says where its block of frames is, each time it is made or grows.
    placed: (frames) => {
      framesAt = frames;
      return 1n;
    },
    vacate_frames: (m, from, to) => nautra_kernel.vacate(m, from, to),
    vacate: (m, from, to) => {
      const { base, len } = block(m);
      if (from < 0n || to > BigInt(len) || from > to) return 0n;
      u8().fill(0, base + Number(from), base + Number(to));
      return 1n;
    },
    net_trust: () => 0n,
    // What the kernel refused without asking: 1 a name no grant answers, 2 a
    // connection and 3 a datagram to an address no granted name stands for.
    net_refused: (what, textPtr, port) => {
      const { base, len } = block(textPtr);
      refused({ kind: ["", "name", "connection", "datagram"][Number(what)] ?? "", text: text(base, len), port: Number(port) });
      return 0n;
    },
    net_listen: (port) => {
      const door = doors.find((d) => d.port === Number(port) && !d.id);
      if (!door) return 0n;
      door.id = nextConn++;
      return BigInt(door.id);
    },
    net_accept: (id) => {
      const door = doors.find((d) => d.id && d.id === Number(id));
      const conn = door?.queue.shift();
      if (!conn) return -11n;
      door.bell.take(1);
      const at = nextConn++;
      conns.set(at, conn);
      return BigInt(at);
    },
    net_peer: (id) => (0x0a000001n << 16n) | (32768n + (BigInt(id) % 28000n)),
    net_shut: (id) => {
      const c = conns.get(Number(id));
      if (!c) return -9n;
      c.fromGuest.end();
      return 0n;
    },
    net_open: (namePtr, port) => {
      const { base, len } = block(namePtr);
      const name = text(base, len);
      const fromGuest = pipe();
      const toGuest = pipe();
      const id = nextConn++;
      conns.set(id, { fromGuest, toGuest });
      connect({ name, port: Number(port), read: () => fromGuest.read(), write: async (b) => toGuest.push(b) }).finally(() => toGuest.end());
      return BigInt(id);
    },
    net_send: (id, m, at, count) => {
      const c = conns.get(Number(id));
      if (!c) return -9n;
      const { base } = block(m);
      c.fromGuest.push(u8().slice(base + Number(at), base + Number(at) + Number(count)));
      return count;
    },
    net_recv: suspending(async (id, m, at, count, wait) => {
      const c = conns.get(Number(id));
      if (!c) return -9n;
      if (!c.toGuest.waiting && !c.toGuest.ended) {
        if (wait === 0n) return -11n;
        await c.toGuest.until();
      }
      const got = c.toGuest.take(Number(count));
      const { base } = block(m);
      u8().set(got, base + Number(at));
      return BigInt(got.length);
    }),
    net_ready: (id) => {
      const c = conns.get(Number(id));
      if (!c) return 8n;
      return BigInt((c.toGuest.waiting || c.toGuest.ended ? 1 : 0) | 4 | (c.toGuest.ended ? 16 : 0));
    },
    net_wait_us: suspending(async (us) => {
      const pipes = [stdin, ...doors.map((d) => d.bell), ...[...conns.values()].map((c) => c.toGuest)];
      const news = () => pipes.map((p) => p.news()).includes(true);
      // What came after the kernel last looked, while it was suspended in another call, would wake nobody.
      if (news()) return 1n;
      const quiet = pipes.filter((p) => !p.waiting && !p.done);
      let timer;
      const limit = us < 0n ? [] : [new Promise((r) => (timer = setTimeout(r, Math.ceil(Number(us) / 1000))))];
      await Promise.race([...quiet.map((p) => p.until()), ...limit]);
      clearTimeout(timer);
      return news() ? 1n : 0n;
    }),
    input: (m, at, count) => {
      if (!stdin.waiting) return stdin.done ? 0n : -11n;
      const got = stdin.take(Number(count));
      u8().set(got, block(m).base + Number(at));
      return BigInt(got.length);
    },
    signalled: () => 0n,
    input_ready: () => (stdin.waiting || stdin.done ? 1n : 0n),
    // A layer given as { size, read(from, count) } is a plain tar that stays
    // where it is: the kernel asks for the parts it comes to.
    layer_open: (pathPtr) => {
      const { base, len } = block(pathPtr);
      const name = text(base, len).replace(/^\/?layers\/?/, "");
      const k = layers.findIndex((l) => l.name === name && l.read);
      return BigInt(k);
    },
    layer_size: (id) => BigInt(layers[Number(id)]?.size ?? -1),
    layer_read: suspending(async (id, out, to, from, count) => {
      const layer = layers[Number(id)];
      if (!layer) return -1n;
      const got = await layer.read(Number(from), Number(count));
      const { base, len } = block(out);
      const n = Math.min(got.length, len - Number(to));
      u8().set(got.subarray(0, n), base + Number(to));
      return BigInt(n);
    }),
    net_close: (id) => {
      // A program may listen there again (one that restarts itself does): what waits is kept for it.
      const door = doors.find((d) => d.id && d.id === Number(id));
      if (door) {
        door.id = 0;
        return 1n;
      }
      const c = conns.get(Number(id));
      if (c) c.fromGuest.end();
      conns.delete(Number(id));
      return 0n;
    },
  };

  const instance = await WebAssembly.instantiate(module, { wasi_snapshot_preview1: all(wasi), nautra_kernel: all(nautra_kernel) });
  memory = instance.exports.memory;
  between = (await WebAssembly.instantiate(LOOP, { env: { memory, code: jit.table, find: jit.find } })).instance.exports;
  let line = "";
  let ended = false;
  const done = WebAssembly.promising(instance.exports._start)()
    .then(() => 0, (e) => (e instanceof Exit ? e.code : (write(`\r\nnautra: ${e?.message ?? e}\r\n`), 125)))
    .then((code) => {
      ended = true;
      return code;
    });
  return {
    done,
    // One connection to a published port: what is written before the guest listens waits for it.
    open(port) {
      const door = doors.find((d) => d.port === port);
      if (!door) throw new Error(`port ${port} is not published`);
      const conn = { fromGuest: pipe(), toGuest: pipe() };
      door.queue.push(conn);
      door.bell.push(new Uint8Array(1));
      return { read: () => conn.fromGuest.read(), write: (bytes) => conn.toGuest.push(bytes), end: () => conn.toGuest.end() };
    },
    write(data) {
      if (ended) return;
      for (const ch of data) {
        if (ch === "\r" || ch === "\n") {
          write("\r\n");
          stdin.push(enc.encode(line + "\n"));
          line = "";
        } else if (ch === "\x7f" || ch === "\b") {
          if (line) {
            line = line.slice(0, -1);
            write("\b \b");
          }
        } else if (ch === "\x04") {
          stdin.end();
        } else if (ch >= " ") {
          line += ch;
          write(ch);
        }
      }
    },
    // Bytes for the guest's input as they are, and its end.
    input: (bytes) => ended || stdin.push(bytes),
    end: () => stdin.end(),
    resize() {},
    stop() {
      ended = true;
      stdin.end();
    },
  };
}
