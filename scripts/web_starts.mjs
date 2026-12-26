#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
// Starts a site that `nautra web` wrote, as its worker does in a browser, and asks it for a path:
//   node scripts/web_starts.mjs SITE [PATH] [TEXT the answer has to hold]
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const [site, path = '/', wanted = ''] = process.argv.slice(2);
const own = resolve(site, '__nautra');
const types = { json: 'application/json', wasm: 'application/wasm' };
const fetched = globalThis.fetch;
globalThis.fetch = async url => {
  if (String(url).startsWith('blob:')) return fetched(url);
  const name = new URL(url).pathname.split('/').at(-1);
  return new Response(await readFile(join(own, name)), { headers: { 'content-type': types[name.split('.').at(-1)] ?? 'application/octet-stream' } });
};

// The worker's own scope: messages out, and `onmessage` for the ones in.
let wrote = '';
const waiting = new Map();
globalThis.self = globalThis;
globalThis.postMessage = data => {
  if (data.type === 'wrote') wrote = (wrote + data.text).slice(-3000);
  else if (data.id) waiting.get(data.id)(data);
};
await import(pathToFileURL(join(own, 'worker.mjs')));
const call = (id, type, value) =>
  new Promise((done, fail) => {
    waiting.set(id, ({ result, error }) => (error ? fail(new Error(`${error}; it wrote: ${wrote}`)) : done(result)));
    globalThis.onmessage({ data: { id, type, value } });
  });

const limit = setTimeout(() => {
  console.log(`FAIL nothing after 170 s; it wrote: ${wrote}`);
  process.exit(1);
}, 170000);
const headers = { Host: 'localhost', Accept: 'text/html' };
const began = Date.now();
await call(1, 'boot', { first: path, headers });
console.log(`ok   it answers after ${((Date.now() - began) / 1000).toFixed(1)} s`);
const { status, body } = await call(2, 'http', { method: 'GET', path, headers });
const text = new TextDecoder().decode(body);
assert.ok(status < 400 && text.includes(wanted), `${status}: ${text.slice(0, 600)}`);
console.log(`ok   ${path} is ${status}, ${text.length} characters`);
clearTimeout(limit);
process.exit(0);
