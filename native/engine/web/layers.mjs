// SPDX-License-Identifier: Apache-2.0
// The image's layers, unpacked into the browser's own storage as they arrive and read from there in
// the parts the kernel comes to. Nothing holds a whole layer in memory, and one that is kept is not
// fetched again. A browser that keeps nothing (a private window, a full disk) gets them in memory.
const PLACE = 'nautra-layers';
const LIST = 'kept.json';

// A layer is in pieces, so that none is larger than hosts of static files take: one stream of all.
async function* pieces(files, fetchOk, onBytes) {
  for (const name of files)
    for await (const chunk of (await fetchOk(name)).body) {
      onBytes(chunk.byteLength);
      yield chunk;
    }
}
function unpacked({ files, gzip }, fetchOk, onBytes) {
  const all = pieces(files, fetchOk, onBytes);
  const stream = new ReadableStream({
    async pull(controller) {
      const { value, done } = await all.next();
      if (done) controller.close();
      else controller.enqueue(value);
    }
  });
  return gzip ? stream.pipeThrough(new DecompressionStream('gzip')) : stream;
}

async function text(handle) {
  return (await handle.getFile()).text();
}

async function open() {
  const root = await navigator.storage.getDirectory();
  const place = await root.getDirectoryHandle(PLACE, { create: true });
  let kept = {};
  try {
    kept = JSON.parse(await text(await place.getFileHandle(LIST)));
  } catch {
    /* nothing kept, or a list that was not finished */
  }
  return { place, kept };
}

async function list({ place, kept }) {
  const file = await (await place.getFileHandle(LIST, { create: true })).createSyncAccessHandle();
  try {
    file.truncate(0);
    file.write(new TextEncoder().encode(JSON.stringify(kept)), { at: 0 });
    file.flush();
  } finally {
    file.close();
  }
}

const reader = (name, file, size) => ({
  name,
  size,
  read(from, count) {
    const part = new Uint8Array(Math.max(0, Math.min(count, size - from)));
    return part.subarray(0, file.read(part, { at: from }));
  }
});

async function stored(shelf, layer, name, fetchOk, onBytes) {
  const { digest } = layer;
  const file = await (await shelf.place.getFileHandle(digest, { create: true })).createSyncAccessHandle();
  try {
    if (digest in shelf.kept && file.getSize() === shelf.kept[digest]) {
      onBytes(layer.size);
      return reader(name, file, shelf.kept[digest]);
    }
    file.truncate(0);
    let at = 0;
    for await (const chunk of unpacked(layer, fetchOk, onBytes)) {
      for (let done = 0; done < chunk.byteLength; ) {
        const wrote = file.write(chunk.subarray(done), { at });
        if (!wrote) throw new DOMException('the storage took no more', 'QuotaExceededError');
        done += wrote;
        at += wrote;
      }
    }
    file.flush();
    // Only a layer that is whole is in the list.
    shelf.kept[digest] = at;
    return reader(name, file, at);
  } catch (error) {
    file.close();
    throw error;
  }
}

async function held(layer, name, fetchOk, onBytes) {
  return { name, data: new Uint8Array(await new Response(unpacked(layer, fetchOk, onBytes)).arrayBuffer()) };
}

export async function layersOf(site, fetchOk, onBytes) {
  const names = site.layers.map((_, n) => `layer${n}.tar`);
  let shelf = null;
  try {
    shelf = await open();
    const wanted = new Set(site.layers.map(({ digest }) => digest));
    for (const digest of Object.keys(shelf.kept)) if (!wanted.has(digest)) delete shelf.kept[digest];
    // What an image that was here before left.
    for await (const name of shelf.place.keys()) if (name !== LIST && !(name in shelf.kept)) await shelf.place.removeEntry(name);
  } catch {
    shelf = null;
  }
  // An image may have the same layer twice, and a file is opened once.
  const opened = new Map();
  const layers = await Promise.all(
    site.layers.map((layer, n) => {
      const before = opened.get(layer.digest);
      if (before) {
        onBytes(layer.size);
        return before.then(same => ({ ...same, name: names[n] }));
      }
      let seen = 0;
      const count = bytes => {
        seen += bytes;
        onBytes(bytes);
      };
      const got = !shelf
        ? held(layer, names[n], fetchOk, count)
        : stored(shelf, layer, names[n], fetchOk, count).catch(error => {
            // The network's failure is the page's to tell; the storage's is not.
            if (error.said) throw error;
            onBytes(-seen);
            return held(layer, names[n], fetchOk, onBytes);
          });
      opened.set(layer.digest, got);
      return got;
    })
  );
  if (shelf) await list(shelf).catch(() => {});
  return layers;
}
