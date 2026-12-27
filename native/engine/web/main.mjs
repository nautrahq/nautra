// SPDX-License-Identifier: Apache-2.0
// The page around the application: it starts the image in a worker, shows how far that has come,
// and then shows the application, whose requests come back here through the service worker.
import { asked, choose, current, LANGUAGES, Said, say } from './words.mjs';

const $ = id => document.getElementById(id);
const opens = location.pathname + location.search;
const pending = new Map();
let name = '';
let worker;
let sequence = 0;
let running = false;
let frame = 0;
let began = 0;
let clock = 0;
let wrote = '';
// What the title, the line under it and the error say, kept to be said again in another language.
let title = ['starting'];
let status = ['preparing'];
let error = null;

// Read by tests.
window.nautra = { ready: false, error: null };

// The picture: the screen, the image and nautra, as slabs one over another.
const SIDE = 14;
const cells = Array.from({ length: SIDE * SIDE }, (_, n) => ({ x: n % SIDE, y: Math.floor(n / SIDE) }))
  .filter(({ x, y }) => Math.min(x, y, SIDE - 1 - x, SIDE - 1 - y) < 2)
  .sort((a, b) => Math.atan2(a.y - 6.5, a.x - 6.5) - Math.atan2(b.y - 6.5, b.x - 6.5));
const PARTS = [
  { id: 'screen', about: 'screenIs', art: '<path class="line" d="M4 14H96"/><circle class="mark" cx="9" cy="8" r="1.8"/><circle class="mark" cx="15" cy="8" r="1.8"/><circle class="mark" cx="21" cy="8" r="1.8"/><rect class="mark" x="10" y="24" width="46" height="9"/><path class="text" d="M10 44H88M10 56H80M10 68H86M10 80H60"/>' },
  { id: 'image', about: 'image', art: [20, 42, 64].map(y => `<path class="crate" d="M16 ${y}H84V${y + 15}H16ZM33 ${y}V${y + 15}M50 ${y}V${y + 15}M67 ${y}V${y + 15}"/>`).join('') },
  { id: 'nautra', about: 'engine', art: cells.map(({ x, y }) => `<rect class="cell" x="${3 + x * 6.75}" y="${3 + y * 6.75}" width="5" height="5" rx="1"/>`).join('') + '<image href="/__nautra/nautra.svg" x="21" y="21" width="58" height="58"/>' }
];
const parts = new Map(PARTS.map(({ id }) => [id, { part: id, state: 'waiting' }]));

$('stack').innerHTML = PARTS.map(({ id, art }, n) => {
  const body = '<path class="left" d="M0 65 150 130V150L0 85Z"/><path class="right" d="M300 65 150 130V150L300 85Z"/><path class="top" d="M150 0 300 65 150 130 0 65Z"/>';
  return `<li data-part="${id}" style="z-index:${PARTS.length - n}"><svg viewBox="-2 -2 304 154" aria-hidden="true"><clipPath id="fill-${id}"><rect x="-2" y="-2" width="0" height="154"/></clipPath><path class="shade" d="M150 0 300 65 150 130 0 65Z" transform="translate(0 32)"/><g class="ghost">${body}</g><g class="solid" clip-path="url(#fill-${id})">${body}<path class="edge" d="M0 65 150 130 300 65"/><g transform="matrix(1.5 .65 -1.5 .65 150 0)">${art}</g></g></svg><div class="words"><strong></strong><span class="about"></span><span class="figure"></span></div></li>`;
}).join('');

const megabytes = bytes => (bytes / 1e6).toFixed(1);

function draw() {
  frame = 0;
  for (const { id, about } of PARTS) {
    const row = $('stack').querySelector(`[data-part="${id}"]`);
    const { state, loaded, total, count } = parts.get(id);
    row.dataset.state = state;
    row.querySelector('strong').textContent = { screen: say('screen'), image: name, nautra: 'Nautra' }[id];
    row.querySelector('.about').textContent = say(about);
    row.querySelector('.words').dataset.inside = say('inside');
    row.querySelector('clipPath rect').setAttribute('width', String(state === 'waiting' ? 0 : state === 'loading' ? (loaded / total) * 304 : 304));
    row.querySelector('.figure').textContent =
      count !== undefined
        ? say('translated', { count: count.toLocaleString(current()) })
        : state === 'loading'
          ? `${megabytes(loaded)} / ${megabytes(total)} MB`
          : say({ waiting: 'waiting', running: 'coming', failed: 'stopped', done: id === 'screen' ? 'shown' : 'up' }[state]);
    // How much there will be to translate is not known: one square for every hundred pieces.
    if (count !== undefined) row.querySelectorAll('.cell').forEach((cell, n) => cell.classList.toggle('on', n < count / 100));
  }
  const { state, loaded, total } = parts.get('image');
  const share = state === 'loading' ? loaded / total : state === 'waiting' ? 0 : 1;
  $('bar').firstElementChild.style.transform = `scaleX(${share})`;
  $('bar').setAttribute('aria-valuenow', String(Math.floor(share * 100)));
  if (share < 1) $('figure').textContent = Math.floor(share * 100);
  // The program's own words: how long it takes to come up is up to it.
  $('wrote').textContent = wrote;
}
// Ten times a second is enough to follow: every drawing leaves tens of kilobytes of layout behind.
const redraw = () => (frame ||= setTimeout(draw, 100));

function speak() {
  document.documentElement.lang = { zh: 'zh-Hans' }[current()] ?? current();
  document.title = `${name} on Nautra`;
  for (const element of document.querySelectorAll('[data-t]')) element.textContent = say(element.dataset.t);
  for (const element of document.querySelectorAll('[data-label]')) element.setAttribute('aria-label', say(element.dataset.label));
  $('name').textContent = name;
  $('app').title = name;
  $('title').textContent = say(title[0], { name });
  $('status').textContent = status ? say(...status) : '';
  $('error').textContent = error ? (error.said ? say(error.said.what, error.said.values) : error.message) : '';
  $('works').textContent = say(document.body.dataset.state === 'explaining' ? 'close' : 'works');
  $('unit').textContent = clock ? say('elapsed') : '%';
  redraw();
}
const tell = (...what) => ((status = what), speak());

function call(type, value, transfer = []) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    pending.set(id, { resolve, reject });
    worker.postMessage({ id, type, value }, transfer);
  });
}

function receive({ data }) {
  if (data.type === 'part') {
    if (data.part === 'image' && data.state === 'running') count();
    parts.set(data.part, data);
    redraw();
  } else if (data.type === 'wrote') {
    wrote = (wrote + data.text).split('\n').filter(line => line.trim()).slice(-4).join('\n').slice(-600);
    if (!running) redraw();
  } else if (data.type === 'ended') fail(fromWorker(data));
  else {
    const { resolve, reject } = pending.get(data.id);
    pending.delete(data.id);
    if (data.error) reject(fromWorker(data));
    else resolve(data.result);
  }
}
const fromWorker = data => Object.assign(new Error(data.error), { said: data.said, log: data.log });

// From the end of the download on, the seconds the image has been coming up.
function count() {
  const from = performance.now();
  $('figure').textContent = 0;
  clock = setInterval(() => ($('figure').textContent = Math.floor((performance.now() - from) / 1000)), 250);
  tell('booting', { name });
}

function fail(cause) {
  running = false;
  clearInterval(clock);
  error = cause;
  if (cause.log) wrote = cause.log.trimEnd().split('\n').slice(-12).join('\n');
  title = ['failed'];
  status = null;
  for (const news of parts.values()) if (news.state === 'loading' || news.state === 'running') Object.assign(news, { state: 'failed', count: undefined });
  document.body.dataset.state = 'failed';
  speak();
  window.nautra.error = [$('error').textContent, cause.log].filter(Boolean).join('\n');
}

async function answer({ data, ports: [port] }) {
  if (!port) return;
  if (data.type === 'running?') {
    if (running) port.postMessage({ result: true });
    return;
  }
  try {
    const { body, headers } = data.value;
    if (/text\/html/.test(headers.accept)) told = current();
    const result = await call('http', { ...data.value, headers: { ...headers, 'accept-language': asked() } }, body ? [body] : []);
    port.postMessage({ result }, [result.body]);
  } catch (cause) {
    port.postMessage({ error: cause.message });
  }
}

// The path asked for and not yet shown: a reload in between would drop it.
let wanted = null;
// The language the application was last asked for a page in. A page on its way when another is chosen
// comes in the one before, and takes the place of the reload: it is loaded again, once for each choice.
let told = null;
let chosen = false;
function visit(path) {
  wanted = path;
  $('app').src = path;
}
function follow() {
  wanted = null;
  const late = chosen && told !== current();
  chosen = false;
  if (late) return $('app').contentWindow.location.reload();
  let at;
  try {
    at = $('app').contentWindow.location;
    if (at.href !== 'about:blank') $('path').value = at.pathname + at.search;
  } catch {
    /* it went to another site */
  }
}

// One server for all tabs: each takes hundreds of megabytes.
function alone() {
  return new Promise(resolve => {
    navigator.locks.request('nautra-server', { ifAvailable: true }, lock => {
      resolve(lock !== null);
      return lock && new Promise(() => {});
    });
  });
}

async function start() {
  name = (await (await fetch('/__nautra/site.json')).json()).name;
  speak();
  if (!navigator.serviceWorker) throw new Said('noWorker');
  if (!(await alone())) throw new Said('otherTab');
  navigator.serviceWorker.addEventListener('message', answer);
  navigator.serviceWorker.startMessages();
  await navigator.serviceWorker.register('/nautra-sw.js');
  await navigator.serviceWorker.ready;
  history.replaceState(null, '', '/');
  worker = new Worker(new URL('./worker.mjs', import.meta.url), { type: 'module' });
  worker.onmessage = receive;
  worker.onerror = event => fail(new Error(event.message || 'Web Worker'));
  tell('loading');
  began = performance.now();
  await call('boot', { first: opens, headers: { Host: location.host, Accept: 'text/html', 'accept-language': asked() } });
  running = true;
  clearInterval(clock);
  parts.set('screen', { part: 'screen', state: 'running' });
  tell('opening');
  await new Promise(resolve => {
    $('app').addEventListener('load', resolve, { once: true });
    visit(opens);
  });
  parts.set('screen', { part: 'screen', state: 'done' });
  $('app').addEventListener('load', follow);
  follow();
  title = ['running'];
  tell('took', { seconds: ((performance.now() - began) / 1000).toFixed(0) });
  await new Promise(resolve => setTimeout(resolve, matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 900));
  document.body.dataset.state = 'running';
  window.nautra.ready = true;
}

const show = () => $('language').style.setProperty('--chosen', Object.keys(LANGUAGES).indexOf(current()));
$('language').innerHTML = Object.entries(LANGUAGES).map(([tag, text]) => `<label lang="${tag}"><input type="radio" name="language" value="${tag}"${tag === current() ? ' checked' : ''}>${text}</label>`).join('');
$('language').addEventListener('change', event => {
  choose(event.target.value);
  chosen = true;
  show();
  speak();
  // The application is told by the request.
  if (running && wanted) $('app').contentWindow.location.replace(wanted);
  else if (running) $('app').contentWindow.location.reload();
});
$('go').addEventListener('submit', event => {
  event.preventDefault();
  visit(($('path').value.startsWith('/') ? '' : '/') + $('path').value);
});
$('back').addEventListener('click', () => $('app').contentWindow.history.back());
$('reload').addEventListener('click', () => $('app').contentWindow.location.reload());
$('works').addEventListener('click', () => {
  const open = document.body.dataset.state === 'running';
  document.body.dataset.state = open ? 'explaining' : 'running';
  $('works').setAttribute('aria-expanded', String(open));
  speak();
});
$('retry').addEventListener('click', () => location.reload());
show();
start().catch(fail);
