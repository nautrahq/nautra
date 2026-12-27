#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Which of CI's jobs a change can affect, from the files it touches.

    git diff --name-only --no-renames BASE HEAD | python3 scripts/ci_scope.py
    python3 scripts/ci_scope.py --test

Prints two lines for $GITHUB_OUTPUT:
    suite=true|false    the `unit` and `linux` jobs: unit tests, examples, integration
    engine=true|false   the jobs that run the engine and nautra's kernel

A file is left out only when a rule below names it. One that no rule names,
a new directory or a script nobody listed, runs everything."""
import re
import sys

# Pages, and what they are published with. No job of ci.yml reads them, but
# for the links between them, which scripts/doc_links.py checks on every
# change. docs.yml builds the site and starts the playground.
PAGES = re.compile(r"[^/]+\.md|docs/.+|site/.+|playground/.+")

# Read by the integration suite and by nothing that runs the engine's jobs.
# The first two are under docs/ too, so these are looked at first: a
# command's page is held to what the binary prints, and the thumbnail example
# converts two of the brand's images.
SUITE = re.compile(
    r"docs/reference/cli/.+"
    r"|docs/assets/brand/nautra-(symbol|ogp)\.png"
    r"|examples/.+"
    r"|scripts/(integration|doc_links|host-check)\.py"
    r"|scripts/(build-examples|check-example-images|host-check-unprivileged|install-wasi-sdk)\.sh"
)


def scope(files):
    suite = engine = not files  # nothing listed: something went wrong, so run it all
    for name in files:
        if SUITE.fullmatch(name):
            suite = True
        elif not PAGES.fullmatch(name):
            suite = engine = True
    return suite, engine


def test():
    nothing, only_suite, everything = (False, False), (True, False), (True, True)
    for files, want in (
        (["README.md", "docs/manuals/storage.md", "docs/adr/0001-foundations.md"], nothing),
        (["docs/assets/brand/nautra-cover.png", "site/astro.config.mjs", "playground/og.png"], nothing),
        (["docs/reference/cli/run.md"], only_suite),
        (["docs/assets/brand/nautra-symbol.png"], only_suite),
        (["README.md", "examples/go/thumbnail/main.go"], only_suite),
        (["scripts/integration.py"], only_suite),
        (["README.md", "src/main.almd"], everything),
        (["kernel/src/whole.almd"], everything),
        (["native/engine.rs"], everything),
        (["almide.toml"], everything),
        (["schemas/audit.v1.json"], everything),
        ([".github/workflows/ci.yml"], everything),
        (["scripts/ci_scope.py"], everything),
        (["scripts/a_new_one.py"], everything),
        (["src/notes.md"], everything),
        (["a-new-directory/file"], everything),
        ([], everything),
    ):
        assert scope(files) == want, (files, scope(files), want)
    print("ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--test"]:
        test()
    else:
        suite, engine = scope([line for line in sys.stdin.read().splitlines() if line])
        print(f"suite={str(suite).lower()}\nengine={str(engine).lower()}")
