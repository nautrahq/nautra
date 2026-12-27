#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
import { readFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { gunzipSync } from "node:zlib";

const site = resolve(process.argv[2] ?? "site/public/playground");
const asked_for = process.argv.slice(3);
// "unchained" runs it the way WebKit and Firefox do: no tail call from one translated region to the next.
const chain = !asked_for.includes("unchained");
// "ruby" starts the image the playground starts with ?image=ruby.
const ruby = asked_for.includes("ruby");
const under = ruby ? "ruby/" : "";
// "small" gives translated code so little room that what is not used for a while is given up.
const small = asked_for.includes("small");
let given_up = 0;
if (small) {
  const { set } = WebAssembly.Table.prototype;
  WebAssembly.Table.prototype.set = function (at, code) {
    if (code === null) given_up++;
    return set.call(this, at, code);
  };
}
const prompt = "~ # ";
const limit = 120000;

globalThis.fetch = async (name) => new Response(await readFile(join(site, name)), { headers: { "content-type": "application/wasm" } });
const { createLinux } = await import(pathToFileURL(join(site, "nautra.mjs")));
const layers = await Promise.all([0, 1, 2, 3].map(async (n) => ({ name: `layer${n}.tar`, data: new Uint8Array(gunzipSync(await readFile(join(site, `${under}layer${n}.tar.gz`)))) })));

let seen = "";
let asked = [];
const heard = () => {
  asked = asked.filter(({ ready, done }) => !ready() || done());
};
const until = (what, ready) =>
  new Promise((done, fail) => {
    const timer = setTimeout(() => fail(new Error(`${what}: nothing after ${limit / 1000} s; the terminal says: ${seen.slice(-600)}`)), limit);
    asked.push({ ready, done: () => (clearTimeout(timer), done(), false) });
    heard();
  });

async function answer({ name, port, read, write }) {
  let request = "";
  while (!request.includes("\r\n\r\n")) {
    const got = await read();
    if (!got) return;
    request += new TextDecoder().decode(got);
  }
  const body = `${request.split("\r\n")[0]} at ${name}:${port}\n`;
  await write(new TextEncoder().encode(`HTTP/1.1 200 OK\r\nContent-Length: ${body.length}\r\nConnection: close\r\n\r\n${body}`));
}

const vm = await createLinux({
  layers,
  memoryMiB: 256,
  chain,
  ...(small && { codeMiB: 1 }),
  args: ["/bin/sh", "-i"],
  names: ["api.test"],
  publish: [8000],
  env: ["PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME=/root", "TERM=dumb", "LANG=C.UTF-8", `PS1=${prompt}`],
  files: [],
  connect: answer,
  write: (text) => {
    seen += text;
    heard();
  },
});
const ended = vm.done.then((code) => {
  throw new Error(`the guest ended with ${code}; the terminal says: ${seen.slice(-600)}`);
});
ended.catch(() => {});

let failed = 0;
async function check(what, line, wanted) {
  const from = seen.length;
  try {
    if (line) vm.write(`${line}\r`);
    await Promise.race([ended, until(what, () => seen.slice(from).trimEnd().endsWith(prompt.trimEnd()) && (!line || seen.slice(from).includes("\n")))]);
    const said = seen.slice(from + line.length).replaceAll("\r", "");
    if (!said.includes(wanted)) throw new Error(`wanted ${JSON.stringify(wanted)}, and the terminal says ${JSON.stringify(said.slice(0, 600))}`);
    console.log(`ok   ${what}`);
  } catch (error) {
    console.log(`FAIL ${what}: ${error.message}`);
    failed++;
  }
}

await check("the shell starts", "", prompt);
if (!failed) {
  await check("a command runs", "echo $((6 * 7))", "\n42\n");
  await check("a file is written, moved and listed", "mkdir /tmp/d && echo kept > /tmp/d/a && mv /tmp/d/a /tmp/d/b && ls /tmp/d && cat /tmp/d/b", "\nb\nkept\n");
  if (ruby) {
    await check("ruby runs", `ruby -e 'puts (1..1000).sum'`, "\n500500\n");
    await check("ruby loads a library", `ruby -rjson -e 'puts JSON.generate({a: [1, 2]})'`, `\n{"a":[1,2]}\n`);
    await check("more memory than there is is refused, and said", `ruby -e 'begin; puts ("x" * 400_000_000).size; rescue NoMemoryError; puts "no memory"; end'`, "\nno memory\n");
    await check("the shell goes on after that", "echo still here", "\nstill here\n");
  } else {
    await check("python runs", `python3 -c "print(sum(range(1001)))"`, "\n500500\n");
  }
  await check("a granted name is reached", "wget -qO- http://api.test/hello", "\nGET /hello HTTP/1.1 at api.test:80\n");
  await check("another name is not found", "wget -qO- http://other.test/ || echo refused", "\nrefused\n");
}
if (!ruby && !failed) {
  // What a page asks of a port the guest listens on, and again once the guest has closed the port:
  // that connection waits until somebody listens there.
  const hear = async () => {
    const connection = vm.open(8000);
    let text = "";
    for (let got; (got = await connection.read()); ) text += new TextDecoder().decode(got);
    return text;
  };
  const heard = hear().then(async (first) => `${first} ${await hear()}`);
  const serve = ["import socket, time", 'for turn in b"first", b"second":', ' s = socket.create_server(("", 8000)); c, _ = s.accept(); s.close(); c.sendall(turn); c.close(); time.sleep(0.2)'];
  await check("the guest listens, closes the port and listens again", `printf '%s\\n' ${serve.map((line) => `'${line}'`).join(" ")} | python3 - ; echo done`, "\ndone\n");
  const said = await heard;
  console.log(said === "first second" ? "ok   and the page is answered both times" : `FAIL the page heard ${JSON.stringify(said)}`);
  if (said !== "first second") failed++;
}
if (small && !ruby && !failed) {
  // One process does some work, something else for longer than unused code is kept, and the first again.
  const work = [
    "import hashlib, json, re, time",
    "def first():",
    ' text = json.dumps([{"n": n, "s": str(n) * 3} for n in range(400)])',
    ' return hashlib.sha256((text + str(len(re.findall(r"[0-9]+", text)))).encode()).hexdigest()',
    "was = first(); end = time.time() + 9; n = 0",
    "while time.time() < end: n += sum(range(200))",
    'print("same" if [first() for _ in range(20)] == [was] * 20 else "different", was[:8])',
  ];
  const { createHash } = await import("node:crypto");
  const text = `[${Array.from({ length: 400 }, (_, n) => `{"n": ${n}, "s": "${String(n).repeat(3)}"}`).join(", ")}]`;
  const wanted = createHash("sha256").update(text + text.match(/[0-9]+/g).length).digest("hex").slice(0, 8);
  const before = given_up;
  await check("work done again after its code was given up comes out the same", `printf '%s\\n' ${work.map((line) => `'${line}'`).join(" ")} | python3 -`, `\nsame ${wanted}\n`);
  console.log(given_up > before + 100 ? "ok   and code was given up meanwhile" : `FAIL only ${given_up - before} pieces of code were given up`);
  if (given_up <= before + 100) failed++;
}
process.exit(failed ? 1 : 0);
