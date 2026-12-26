// SPDX-License-Identifier: Apache-2.0
const SBOX = [
  99, 124, 119, 123, 242, 107, 111, 197, 48, 1, 103, 43, 254, 215, 171, 118,
  202, 130, 201, 125, 250, 89, 71, 240, 173, 212, 162, 175, 156, 164, 114, 192,
  183, 253, 147, 38, 54, 63, 247, 204, 52, 165, 229, 241, 113, 216, 49, 21,
  4, 199, 35, 195, 24, 150, 5, 154, 7, 18, 128, 226, 235, 39, 178, 117,
  9, 131, 44, 26, 27, 110, 90, 160, 82, 59, 214, 179, 41, 227, 47, 132,
  83, 209, 0, 237, 32, 252, 177, 91, 106, 203, 190, 57, 74, 76, 88, 207,
  208, 239, 170, 251, 67, 77, 51, 133, 69, 249, 2, 127, 80, 60, 159, 168,
  81, 163, 64, 143, 146, 157, 56, 245, 188, 182, 218, 33, 16, 255, 243, 210,
  205, 12, 19, 236, 95, 151, 68, 23, 196, 167, 126, 61, 100, 93, 25, 115,
  96, 129, 79, 220, 34, 42, 144, 136, 70, 238, 184, 20, 222, 94, 11, 219,
  224, 50, 58, 10, 73, 6, 36, 92, 194, 211, 172, 98, 145, 149, 228, 121,
  231, 200, 55, 109, 141, 213, 78, 169, 108, 86, 244, 234, 101, 122, 174, 8,
  186, 120, 37, 46, 28, 166, 180, 198, 232, 221, 116, 31, 75, 189, 139, 138,
  112, 62, 181, 102, 72, 3, 246, 14, 97, 53, 87, 185, 134, 193, 29, 158,
  225, 248, 152, 17, 105, 217, 142, 148, 155, 30, 135, 233, 206, 85, 40, 223,
  140, 161, 137, 13, 191, 230, 66, 104, 65, 153, 45, 15, 176, 84, 187, 22,
];

const INVERSE = [
  82, 9, 106, 213, 48, 54, 165, 56, 191, 64, 163, 158, 129, 243, 215, 251,
  124, 227, 57, 130, 155, 47, 255, 135, 52, 142, 67, 68, 196, 222, 233, 203,
  84, 123, 148, 50, 166, 194, 35, 61, 238, 76, 149, 11, 66, 250, 195, 78,
  8, 46, 161, 102, 40, 217, 36, 178, 118, 91, 162, 73, 109, 139, 209, 37,
  114, 248, 246, 100, 134, 104, 152, 22, 212, 164, 92, 204, 93, 101, 182, 146,
  108, 112, 72, 80, 253, 237, 185, 218, 94, 21, 70, 87, 167, 141, 157, 132,
  144, 216, 171, 0, 140, 188, 211, 10, 247, 228, 88, 5, 184, 179, 69, 6,
  208, 44, 30, 143, 202, 63, 15, 2, 193, 175, 189, 3, 1, 19, 138, 107,
  58, 145, 17, 65, 79, 103, 220, 234, 151, 242, 207, 206, 240, 180, 230, 115,
  150, 172, 116, 34, 231, 173, 53, 133, 226, 249, 55, 232, 28, 117, 223, 110,
  71, 241, 26, 113, 29, 41, 197, 137, 111, 183, 98, 14, 170, 24, 190, 27,
  252, 86, 62, 75, 198, 210, 121, 32, 154, 219, 192, 254, 120, 205, 90, 244,
  31, 221, 168, 51, 136, 7, 199, 49, 177, 18, 16, 89, 39, 128, 236, 95,
  96, 81, 127, 169, 25, 181, 74, 13, 45, 229, 122, 159, 147, 201, 156, 239,
  160, 224, 59, 77, 174, 42, 245, 176, 200, 235, 187, 60, 131, 83, 153, 97,
  23, 43, 4, 126, 186, 119, 214, 38, 225, 105, 20, 99, 85, 33, 12, 125,
];

const xtime = (b) => ((b << 1) ^ (b & 0x80 ? 0x1b : 0)) & 0xff;

const times = (b, k) => {
  const b2 = xtime(b), b4 = xtime(b2), b8 = xtime(b4);
  if (k === 9) return b8 ^ b;
  if (k === 11) return b8 ^ b2 ^ b;
  if (k === 13) return b8 ^ b4 ^ b;
  return b8 ^ b4 ^ b2;
};

const rounded = (d, n, decrypt) => {
  const out = new Uint8Array(16);
  for (let k = 0; k < 16; k++) {
    const r = k % 4, c = (k - r) / 4;
    const from = decrypt ? r + 4 * ((c + 4 - r) % 4) : r + 4 * ((c + r) % 4);
    const x = d[from] ^ n[from];
    out[k] = decrypt ? INVERSE[x] : SBOX[x];
  }
  return out;
};

const mixed = (n, inverse) => {
  const out = new Uint8Array(16);
  for (let c = 0; c < 4; c++) {
    const [a0, a1, a2, a3] = [n[4 * c], n[4 * c + 1], n[4 * c + 2], n[4 * c + 3]];
    const column = inverse
      ? [
          times(a0, 14) ^ times(a1, 11) ^ times(a2, 13) ^ times(a3, 9),
          times(a0, 9) ^ times(a1, 14) ^ times(a2, 11) ^ times(a3, 13),
          times(a0, 13) ^ times(a1, 9) ^ times(a2, 14) ^ times(a3, 11),
          times(a0, 11) ^ times(a1, 13) ^ times(a2, 9) ^ times(a3, 14),
        ]
      : [
          xtime(a0) ^ xtime(a1) ^ a1 ^ a2 ^ a3,
          a0 ^ xtime(a1) ^ xtime(a2) ^ a2 ^ a3,
          a0 ^ a1 ^ xtime(a2) ^ xtime(a3) ^ a3,
          xtime(a0) ^ a0 ^ a1 ^ a2 ^ xtime(a3),
        ];
    out.set(column, 4 * c);
  }
  return out;
};

const carryless = (a, b) => {
  let product = 0n;
  for (let k = 0n; k < 64n; k++) if ((a >> k) & 1n) product ^= b << k;
  const out = new Uint8Array(16);
  const view = new DataView(out.buffer);
  view.setBigUint64(0, BigInt.asUintN(64, product), true);
  view.setBigUint64(8, BigInt.asUintN(64, product >> 64n), true);
  return out;
};

const words = (v) => {
  const view = new DataView(v.buffer, v.byteOffset, 16);
  return [0, 1, 2, 3].map((k) => view.getUint32(4 * k, true));
};

const bytesOf = (w) => {
  const out = new Uint8Array(16);
  const view = new DataView(out.buffer);
  w.forEach((x, k) => view.setUint32(4 * k, x >>> 0, true));
  return out;
};

const ror = (x, r) => ((x >>> r) | (x << (32 - r))) >>> 0;
const small0 = (x) => (ror(x, 7) ^ ror(x, 18) ^ (x >>> 3)) >>> 0;
const small1 = (x) => (ror(x, 17) ^ ror(x, 19) ^ (x >>> 10)) >>> 0;
const add = (...xs) => xs.reduce((a, b) => (a + b) >>> 0, 0);

const hashed = (x, y, w, first) => {
  for (const word of w) {
    const ch = (((y[1] ^ y[2]) & y[0]) ^ y[2]) >>> 0;
    const maj = ((x[0] & x[1]) | ((x[0] | x[1]) & x[2])) >>> 0;
    const sigma1 = (ror(y[0], 6) ^ ror(y[0], 11) ^ ror(y[0], 25)) >>> 0;
    const sigma0 = (ror(x[0], 2) ^ ror(x[0], 13) ^ ror(x[0], 22)) >>> 0;
    const t = add(y[3], sigma1, ch, word);
    const x3 = add(t, x[3]);
    const y3 = add(t, sigma0, maj);
    x = [y3, x[0], x[1], x[2]];
    y = [x3, y[0], y[1], y[2]];
  }
  return first ? x : y;
};

const lookedUp = (op, v, d, n, m) => {
  const wide = (op & 1) === 1, extend = ((op >> 1) & 1) === 1, len = ((op >> 2) & 3) + 1;
  const out = new Uint8Array(16);
  for (let k = 0; k < (wide ? 16 : 8); k++) {
    const index = v[m * 16 + k];
    out[k] = index < len * 16 ? v[((n + (index >> 4)) & 31) * 16 + (index & 15)] : extend ? v[d * 16 + k] : 0;
  }
  v.set(out, d * 16);
};

export function run(op, v, d, n, m) {
  if (d < 0 || d > 31 || n < 0 || n > 31 || m < 0 || m > 31) return;
  if (op >= 16 && op < 32) return lookedUp(op, v, d, n, m);
  const reg = (r) => v.slice(16 * r, 16 * r + 16);
  const long = (r, k) => new DataView(r.buffer).getBigUint64(8 * k, true);
  const vd = reg(d), vn = reg(n), vm = reg(m);
  let out;
  if (op === 0) out = rounded(vd, vn, false);
  else if (op === 1) out = rounded(vd, vn, true);
  else if (op === 2) out = mixed(vn, false);
  else if (op === 3) out = mixed(vn, true);
  else if (op === 4) out = carryless(long(vn, 0), long(vm, 0));
  else if (op === 5) out = carryless(long(vn, 1), long(vm, 1));
  else if (op === 6) out = bytesOf(hashed(words(vd), words(vn), words(vm), true));
  else if (op === 7) out = bytesOf(hashed(words(vn), words(vd), words(vm), false));
  else if (op === 8) {
    const wd = words(vd), wn = words(vn);
    const t = [wd[1], wd[2], wd[3], wn[0]];
    out = bytesOf([0, 1, 2, 3].map((e) => add(small0(t[e]), wd[e])));
  } else if (op === 9) {
    const wd = words(vd), wn = words(vn), wm = words(vm);
    const t0 = [wn[1], wn[2], wn[3], wm[0]];
    const r0 = add(small1(wm[2]), wd[0], t0[0]);
    const r1 = add(small1(wm[3]), wd[1], t0[1]);
    const r2 = add(small1(r0), wd[2], t0[2]);
    const r3 = add(small1(r1), wd[3], t0[3]);
    out = bytesOf([r0, r1, r2, r3]);
  } else return;
  v.set(out, 16 * d);
}
