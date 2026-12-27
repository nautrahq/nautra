# Contributing

Nautra is a pre-release. Open an issue before sending anything larger than a
small fix, and read [docs/adr/0001-foundations.md](docs/adr/0001-foundations.md)
first: it records the decisions a change has to fit.

## Build and test

You need Rust 1.97 or newer.

```bash
bash scripts/install-almide.sh
.tools/almide/almide test
.tools/almide/almide build src/main.almd -o target/nautra
bash scripts/build-examples.sh
python3 scripts/integration.py target/nautra
```

A change in behaviour comes with a check in `scripts/integration.py` or a
`test` block beside the code, a line in [CHANGELOG.md](CHANGELOG.md) when a
person using nautra would notice it, and the page of [docs/](docs/README.md)
that describes it. The integration suite holds each command's page in
`docs/reference/cli/` to the usage `nautra help COMMAND` prints, and every
link between the pages to a page that is there.

CI runs only the jobs a change can affect: for a pull request the files it
changes, and on `main` everything changed since the last commit that passed.
The rules are in `scripts/ci_scope.py`: a file no rule names runs everything.

The pages are published at <https://nautra.dev/> from `docs/`.
To read them as the site shows them, with Node 22.23.4 or newer:

```bash
cd site && npm ci && npm run dev
```

## Licence of contributions

- Nautra is [Apache-2.0](LICENSE), and a contribution is accepted under the
  same licence (section 5 of it). There is nothing to sign.
- Start every new source file with `SPDX-License-Identifier: Apache-2.0`.

## Security

Do not report vulnerabilities in public issues — see [SECURITY.md](SECURITY.md).
