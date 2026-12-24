// SPDX-License-Identifier: Apache-2.0
// Makes the site's pages out of docs/.
//
// The pages in docs/ are written to be read on GitHub as they are: a first
// line that is the title, and links from one .md file to another. The site
// wants a title in front matter and links that are routes. This copies each
// page across in that shape and changes nothing else, so there is one text,
// kept in docs/, and nothing here to edit by hand.
//
//   docs/get-started/install.md    ->  src/content/docs/get-started/install.md
//   docs/reference/cli/README.md   ->  src/content/docs/reference/cli/index.md
//
// A link to another page becomes that page's route. A link to anything else
// in the repository (an example, SECURITY.md) becomes a link to it on GitHub.
// A link to nothing stops the build.

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import sharp from 'sharp';

const site = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repo = path.resolve(site, '..');
const docs = path.join(repo, 'docs');
const out = path.join(site, 'src', 'content', 'docs');

// Where the site is served from and where its source is. The first is the
// `base` of astro.config.mjs, and is written here once more because a page's
// links are made before Astro runs.
const BASE = '/nautra';
const GITHUB = 'https://github.com/nautrahq/nautra';

// docs/README.md is the index for a reader on GitHub; the site's front page
// is src/content/docs/index.mdx. The brand's notes are not a page.
const skipped = (rel) => rel === 'README.md' || rel.startsWith('assets/');

function pages(dir, found = []) {
	for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
		const full = path.join(dir, entry.name);
		if (entry.isDirectory()) pages(full, found);
		else if (entry.name.endsWith('.md')) found.push(path.relative(docs, full).split(path.sep).join('/'));
	}
	return found.filter((rel) => !skipped(rel)).sort();
}

// The route of a page: its path without `.md`, a README being its directory.
function route(rel) {
	const slug = rel.replace(/\.md$/, '').replace(/(^|\/)README$/, '');
	return slug === '' ? `${BASE}/` : `${BASE}/${slug}/`;
}

// What a link in the page `from` leads to on the site.
function target(from, link) {
	if (/^[a-z][a-z0-9+.-]*:/i.test(link) || link.startsWith('#')) return link;
	const [file, anchor] = link.split('#');
	const abs = path.posix.normalize(path.posix.join('docs', path.posix.dirname(from), file));
	if (abs.startsWith('..')) throw new Error(`docs/${from} links outside the repository: ${link}`);
	const onDisk = path.join(repo, abs);
	if (!fs.existsSync(onDisk)) throw new Error(`docs/${from} links to ${link}, which is not there`);
	const hash = anchor ? `#${anchor}` : '';
	const rel = abs.replace(/^docs\//, '');
	if (abs.startsWith('docs/') && abs.endsWith('.md') && !skipped(rel)) return route(rel) + hash;
	if (abs === 'docs/README.md') return `${BASE}/${hash}`;
	const kind = fs.statSync(onDisk).isDirectory() ? 'tree' : 'blob';
	return `${GITHUB}/${kind}/main/${abs}${hash}`;
}

// Rewrites the links of a page, leaving what is code alone: a link written
// inside a code block or between backticks is text, not a link.
function relink(from, text) {
	return text
		.split(/(^```[\s\S]*?^```[^\n]*$)/m)
		.map((block, i) =>
			i % 2 === 1
				? block
				: block
						.split(/(`[^`\n]*`)/)
						.map((span, j) => (j % 2 === 1 ? span : span.replace(/\]\(([^)\s]+)\)/g, (_, link) => `](${target(from, link)})`)))
						.join(''),
		)
		.join('');
}

// The first paragraph as plain words, when it is short enough to describe
// the page to a search engine.
function describe(body) {
	const first = body.trim().split(/\n\s*\n/)[0] ?? '';
	if (/^(#|```|\||[-*] |\d+\. |<)/.test(first)) return '';
	const plain = first
		.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
		.replace(/[`*]/g, '')
		.replace(/\s+/g, ' ')
		.trim();
	return plain.length <= 200 ? plain : '';
}

function convert(rel) {
	const text = fs.readFileSync(path.join(docs, rel), 'utf8');
	const heading = text.match(/^# (.+)\n/);
	if (!heading) throw new Error(`docs/${rel} does not start with a "# Title" line`);
	const body = relink(rel, text.slice(heading[0].length));
	const front = [
		'---',
		`title: ${JSON.stringify(heading[1].replace(/`/g, ''))}`,
		...(describe(body) ? [`description: ${JSON.stringify(describe(body))}`] : []),
		`editUrl: ${GITHUB}/edit/main/docs/${rel}`,
		'---',
		'',
	].join('\n');
	return front + body.replace(/^\n+/, '');
}

// Everything in the content directory but the front page is made here.
for (const entry of fs.readdirSync(out)) {
	if (entry !== 'index.mdx' && entry !== '.gitignore') fs.rmSync(path.join(out, entry), { recursive: true });
}
const all = pages(docs);
for (const rel of all) {
	const to = path.join(out, rel.replace(/(^|\/)README\.md$/, '$1index.md'));
	fs.mkdirSync(path.dirname(to), { recursive: true });
	fs.writeFileSync(to, convert(rel));
}

// The brand's images, from the one place they are kept.
const brand = path.join(docs, 'assets', 'brand');
const assets = path.join(site, 'src', 'assets', 'brand');
const pub = path.join(site, 'public');
fs.mkdirSync(assets, { recursive: true });
fs.mkdirSync(pub, { recursive: true });
for (const tone of ['', '-dark']) {
	// The top page shows the symbol some 400 px wide, twice or three times that
	// in a phone's or a laptop's own pixels: as vectors it is sharp on each.
	fs.copyFileSync(path.join(brand, `nautra-symbol${tone}.svg`), path.join(assets, `nautra-symbol${tone}.svg`));
	// The header shows the logo 32 px high.
	await sharp(path.join(brand, `nautra-logo-horizontal${tone}.png`)).resize({ height: 340 }).toFile(path.join(assets, `nautra-logo-horizontal${tone}.png`));
}
// Shown under 40 px, where the brand asks for the simplified form.
await sharp(path.join(brand, 'nautra-symbol-small.png')).resize(64, 64).toFile(path.join(pub, 'favicon.png'));
await sharp(path.join(brand, 'nautra-symbol.png')).resize(180, 180).flatten({ background: '#ffffff' }).toFile(path.join(pub, 'apple-touch-icon.png'));
fs.copyFileSync(path.join(brand, 'nautra-ogp.png'), path.join(pub, 'og.png'));
// The playground is dark: its logo is the symbol's dark variant, at twice the 96 px it is shown at.
fs.mkdirSync(path.join(pub, 'playground'), { recursive: true });
await sharp(path.join(brand, 'nautra-symbol-dark.png')).resize(192, 192).toFile(path.join(pub, 'playground', 'nautra.png'));

console.log(`sync-docs: ${all.length} pages from docs/`);
