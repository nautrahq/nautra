// SPDX-License-Identifier: Apache-2.0
// HTTP/1.1 over a connection to a port inside the guest, and the cookies the server sets: a
// browser takes none from a response that a service worker makes.
const enc = new TextEncoder();
const dec = new TextDecoder();

export async function exchange(connection, { method, path, headers, body }) {
  const size = body?.byteLength ? { 'Content-Length': body.byteLength } : method === 'GET' ? {} : { 'Content-Length': 0 };
  const lines = Object.entries({ ...headers, ...size, Connection: 'close' }).map(([name, value]) => `${name}: ${value}\r\n`);
  connection.write(enc.encode(`${method} ${path} HTTP/1.1\r\n${lines.join('')}\r\n`));
  if (body?.byteLength) connection.write(new Uint8Array(body));
  const chunks = [];
  for (let chunk; (chunk = await connection.read()); ) chunks.push(chunk);
  connection.end();
  return parse(new Uint8Array(await new Blob(chunks).arrayBuffer()), method);
}

async function parse(bytes, method) {
  const cut = Object.assign(new Error('cut'), { said: { what: 'cut' } });
  const end = indexOf(bytes, '\r\n\r\n');
  if (end < 0) throw cut;
  const [first, ...lines] = dec.decode(bytes.subarray(0, end)).split('\r\n');
  const headers = lines.map(line => [line.slice(0, line.indexOf(':')).toLowerCase(), line.slice(line.indexOf(':') + 1).trim()]);
  const value = name => headers.find(([key]) => key === name)?.[1];
  let body = bytes.slice(end + 4);
  if (value('transfer-encoding') === 'chunked') body = await unchunk(body, cut);
  else if (method !== 'HEAD' && value('content-length') && body.length < Number(value('content-length'))) throw cut;
  return { status: Number(first.split(' ')[1]), headers, body: body.buffer };
}

async function unchunk(bytes, cut) {
  const parts = [];
  for (let at = 0; ; ) {
    const line = indexOf(bytes, '\r\n', at);
    if (line < 0) throw cut;
    const size = parseInt(dec.decode(bytes.subarray(at, line)), 16);
    if (size === 0) break;
    parts.push(bytes.subarray(line + 2, line + 2 + size));
    at = line + 2 + size + 2;
  }
  return new Uint8Array(await new Blob(parts).arrayBuffer());
}

function indexOf(bytes, text, from = 0) {
  const wanted = enc.encode(text);
  for (let at = from; at <= bytes.length - wanted.length; at++) if (wanted.every((byte, k) => bytes[at + k] === byte)) return at;
  return -1;
}

export class Cookies {
  #kept = new Map();

  take(headers) {
    for (const [name, line] of headers) {
      if (name !== 'set-cookie') continue;
      const [pair, ...rest] = line.split(';').map(part => part.trim());
      const key = pair.slice(0, pair.indexOf('='));
      const about = Object.fromEntries(rest.map(part => [part.split('=')[0].toLowerCase(), part.slice(part.indexOf('=') + 1)]));
      const gone = 'max-age' in about ? Number(about['max-age']) <= 0 : 'expires' in about && Date.parse(about.expires) <= Date.now();
      if (gone) this.#kept.delete(key);
      else this.#kept.set(key, pair.slice(pair.indexOf('=') + 1));
    }
  }

  get header() {
    return this.#kept.size ? { Cookie: [...this.#kept].map(pair => pair.join('=')).join('; ') } : {};
  }
}
