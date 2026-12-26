// SPDX-License-Identifier: Apache-2.0
// Runs the image off the main thread: nautra boots it, and `http` messages are answered by the
// server that listens inside.
import { Cookies, exchange } from './http.mjs';
import { createLinux } from './nautra.mjs';

const part = (name, state, detail = {}) => postMessage({ type: 'part', part: name, state, ...detail });
const failure = (what, values) => Object.assign(new Error(what), { said: { what, values } });
const cookies = new Cookies();
let vm;
let ended;
let port;
let log = '';

async function fetchOk(name) {
  const response = await fetch(new URL(name, import.meta.url));
  if (!response.ok) throw failure('notFetched', { url: name, status: response.status });
  return response;
}

// A layer is in pieces, so that none is larger than hosts of static files take. They are fetched
// together and read in their order.
function joined(files, onBytes) {
  const pieces = files.map(async name => {
    const chunks = [];
    for await (const chunk of (await fetchOk(name)).body) {
      onBytes(chunk.byteLength);
      chunks.push(chunk);
    }
    return new Blob(chunks);
  });
  return Promise.all(pieces).then(blobs => new Blob(blobs).stream());
}

async function boot({ headers, first }) {
  if (typeof WebAssembly.Suspending !== 'function' || typeof WebAssembly.promising !== 'function') throw failure('noJspi');
  const site = await (await fetchOk('site.json')).json();
  port = site.port;
  const total = site.layers.reduce((sum, { size }) => sum + size, 0);
  let loaded = 0;
  part('image', 'loading', { loaded, total });
  const layers = await Promise.all(
    site.layers.map(async ({ files, gzip }, n) => {
      const stream = await joined(files, bytes => part('image', 'loading', { loaded: (loaded += bytes), total }));
      const tar = gzip ? stream.pipeThrough(new DecompressionStream('gzip')) : stream;
      return { name: `layer${n}.tar`, data: new Uint8Array(await new Response(tar).arrayBuffer()) };
    })
  );
  part('image', 'running');
  let count = 0;
  part('nautra', 'running', { count });
  // With its type, which not every host of static files says.
  const kernel = URL.createObjectURL(new Blob([await (await fetchOk('kernel.wasm')).arrayBuffer()], { type: 'application/wasm' }));
  vm = await createLinux({
    kernel,
    layers,
    memoryMiB: site.memoryMiB,
    publish: [port],
    workdir: site.workdir,
    user: site.user,
    args: site.args,
    env: site.env,
    translated: more => part('nautra', 'running', { count: (count += more) }),
    write(text) {
      log = (log + text).slice(-4000);
      postMessage({ type: 'wrote', text });
    }
  });
  URL.revokeObjectURL(kernel);
  ended = vm.done.then(code => {
    throw Object.assign(failure('linuxEnded', { code }), { log });
  });
  ended.catch(error => postMessage({ type: 'ended', error: error.message, said: error.said, log }));
  // Waits for the server to listen, and for the application to answer.
  const answer = await http({ method: 'GET', path: first, headers });
  if (answer.status >= 500) throw failure('badFirst', { status: answer.status });
  part('image', 'done');
}

async function http({ headers, ...request }) {
  const answer = await Promise.race([ended, exchange(vm.open(port), { ...request, headers: { ...headers, ...cookies.header } })]);
  cookies.take(answer.headers);
  return { ...answer, headers: answer.headers.filter(([name]) => name !== 'set-cookie') };
}

self.onmessage = async ({ data: { id, type, value } }) => {
  try {
    const result = await (type === 'boot' ? boot(value) : http(value));
    postMessage({ id, result }, result?.body ? [result.body] : []);
  } catch (error) {
    postMessage({ id, error: error.message || String(error), said: error.said, log });
  }
};
