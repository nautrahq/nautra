#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
// What the browser's host does for a page that is no terminal: a directory
// that outlives the run, the guest's input and output as bytes, and layers
// read where they are.
import { readFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { gunzipSync } from "node:zlib";

const site = resolve(process.argv[2] ?? "site/public/playground");
const chain = !process.argv.includes("unchained");
globalThis.fetch = async (name) => new Response(await readFile(join(site, name)), { headers: { "content-type": "application/wasm" } });
// The worst time for an answer: the kernel has looked, and its wait has not begun. The wait
// (net_wait_us) is the one suspended call of a single 64-bit number.
let answer = null;
const { Suspending } = WebAssembly;
WebAssembly.Suspending = function (f) {
  return new Suspending(async (...given) => {
    if (answer && given.length === 1 && typeof given[0] === "bigint") {
      const go = answer;
      answer = null;
      go();
      await new Promise((r) => setTimeout(r));
    }
    return f(...given);
  });
};
const { createLinux } = await import(pathToFileURL(join(site, "nautra.mjs")));
const tars = await Promise.all([0, 1, 2, 3].map(async (n) => new Uint8Array(gunzipSync(await readFile(join(site, `layer${n}.tar.gz`))))));
const whole = tars.reduce((n, tar) => n + tar.length, 0);

const kept = new Map();
let told = [];
async function run(script, input = new Uint8Array(), connect = async () => {}) {
  let read = 0;
  const wrote = { 1: [], 2: [] };
  told = [];
  const vm = await createLinux({
    layers: tars.map((tar, n) => ({ name: `layer${n}.tar`, size: tar.length, read: async (from, count) => ((read += count), tar.subarray(from, from + count)) })),
    memoryMiB: 256,
    chain,
    args: ["/bin/sh", "-c", script],
    env: ["PATH=/usr/local/bin:/usr/bin:/bin"],
    shelf: { guest: "/kept", files: kept, saved: (path, data) => { told.push(path); data === undefined ? kept.delete(path) : kept.set(path, data); } },
    output: (fd, bytes) => wrote[fd].push(bytes),
    names: ["api.test"],
    connect,
  });
  for (let at = 0; at < input.length; at += 65536) vm.input(input.subarray(at, at + 65536));
  vm.end();
  const code = await vm.done;
  return { code, out: Buffer.concat(wrote[1]), err: Buffer.concat(wrote[2]).toString(), read };
}

let failed = 0;
function check(what, ok, seen) {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}`);
  if (!ok) {
    console.log(`     ${JSON.stringify(seen)}`.slice(0, 600));
    failed++;
  }
}
const names = () => [...kept.keys()].sort().join(" ");

let got = await run("mkdir -p /kept/a/b && echo one > /kept/a/f.new && mv /kept/a/f.new /kept/a/f && echo x > /kept/gone && rm /kept/gone && mkdir /kept/empty && rmdir /kept/empty && echo two >> /kept/a/f; echo out; echo err >&2; exit 3");
check("the exit code, the output and the errors come apart", got.code === 3 && got.out.toString() === "out\n" && got.err === "err\n", { ...got, out: got.out.toString() });
check("what is written, moved and removed in the kept directory is told", names() === "a a/b a/f" && Buffer.from(kept.get("a/f")).toString() === "one\ntwo\n" && kept.get("a/b") === null, names());
check(`a layer is read where it is, in part (${(got.read / 1048576).toFixed(1)} of ${(whole / 1048576).toFixed(1)} MiB)`, got.read > 0 && got.read < whole / 2, got.read);

got = await run("cat /kept/a/f; ls /kept/a; mv /kept/a /kept/c; ls /kept");
check("the next run finds it", got.code === 0 && got.out.toString() === "one\ntwo\nb\nf\nc\n" && names() === "c c/b c/f", got.out.toString());

got = await run("ls /kept/../kept/c > /dev/null; echo no > /kept/../outside; cat /outside; ls /kept");
check("nothing of the guest's outside the directory is told", got.out.toString() === "no\nc\n" && names() === "c c/b c/f" && told.length === 0, [names(), told]);

const every = Uint8Array.from({ length: 3_000_000 }, (_, k) => (k * 7 + (k >> 8)) & 255);
let from = performance.now();
got = await run("cat > /kept/big; cat /kept/big", every);
const took = (performance.now() - from) / 1000;
check(`bytes go in, are kept and come out as they are (3 MB in ${took.toFixed(1)} s, told ${told.length} times)`, got.code === 0 && got.out.equals(Buffer.from(every)) && Buffer.from(kept.get("big")).equals(Buffer.from(every)), { code: got.code, out: got.out.length, kept: kept.get("big")?.length });

got = await Promise.race([
  run("wget -qO- http://api.test/", undefined, async ({ read, write }) => {
    await read();
    await new Promise((go) => (answer = go));
    await write(new TextEncoder().encode("HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\npong\n"));
  }),
  new Promise((r) => setTimeout(() => r({ code: "still waiting", out: "" }), 30000)),
]);
check("an answer that comes just before the kernel waits is heard", got.code === 0 && got.out.toString() === "pong\n", { ...got, out: got.out.toString() });

process.exit(failed ? 1 : 0);
