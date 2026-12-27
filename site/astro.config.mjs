// SPDX-License-Identifier: Apache-2.0
// @ts-check
// The documentation in docs/, as a site. The pages are not kept here: `npm run
// build` copies them from docs/ first (scripts/sync-docs.mjs), so this file
// says only how they are arranged and what the site looks like.
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';

// Where the site is served, at the root of its own address. GitHub Pages holds
// the address in the repository's settings, and sends the one before it,
// https://nautrahq.github.io/nautra/, here.
const site = 'https://nautra.dev';

// The commands in the order `nautra help` lists them, not the alphabet's.
const commands = ['run', 'replay', 'ps', 'port', 'rename', 'logs', 'stop', 'kill', 'start', 'restart', 'wait', 'rm', 'build', 'images', 'inspect', 'tag', 'rmi', 'system', 'info', 'pull', 'push', 'load', 'translate', 'web', 'login', 'logout', 'version', 'help'];

export default defineConfig({
	site,
	integrations: [
		starlight({
			title: 'Nautra',
			description: 'Build, ship and run WebAssembly workloads, with exactly what you grant them.',
			logo: {
				light: './src/assets/brand/nautra-logo-horizontal.png',
				dark: './src/assets/brand/nautra-logo-horizontal-dark.png',
				replacesTitle: true,
			},
			favicon: '/favicon.png',
			social: [{ icon: 'github', label: 'GitHub', href: 'https://github.com/nautrahq/nautra' }],
			customCss: ['./src/styles/nautra.css'],
			lastUpdated: false,
			head: [
				{ tag: 'meta', attrs: { property: 'og:image', content: `${site}/og.png` } },
				{ tag: 'meta', attrs: { property: 'og:image:width', content: '1200' } },
				{ tag: 'meta', attrs: { property: 'og:image:height', content: '630' } },
				{ tag: 'link', attrs: { rel: 'apple-touch-icon', href: '/apple-touch-icon.png' } },
			],
			sidebar: [
				{
					label: 'Get started',
					items: ['get-started/overview', 'get-started/install', 'get-started/quickstart'],
				},
				{
					label: 'Guides',
					items: ['guides/coming-from-docker', 'guides/in-the-browser', 'guides/workloads', 'guides/http-service', 'guides/examples'],
				},
				{
					label: 'Manuals',
					items: [
						{
							label: 'Running',
							items: ['manuals/grants', 'manuals/networking', 'manuals/storage', 'manuals/secrets', 'manuals/services', 'manuals/background-runs', 'manuals/linux-images'],
						},
						{ label: 'Images', items: ['manuals/images', 'manuals/registries'] },
						{ label: 'Agents', items: ['manuals/agents', 'manuals/record-replay'] },
						'manuals/security',
					],
				},
				{
					label: 'Reference',
					items: [
						{
							label: 'Command line',
							collapsed: true,
							items: [{ label: 'Overview', slug: 'reference/cli' }, ...commands.map((command) => `reference/cli/${command}`)],
						},
						'reference/docker-compatibility',
						'reference/what-is-tested',
						'reference/nautrafile',
						'reference/nautra-toml',
						'reference/audit-record',
						'reference/exit-codes',
						'reference/environment',
					],
				},
				{
					label: 'Design',
					collapsed: true,
					items: [{ autogenerate: { directory: 'adr' } }],
				},
			],
		}),
	],
});
