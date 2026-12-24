#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Every link between the documentation's pages leads somewhere.

    python3 scripts/doc_links.py

It needs nothing built, so CI runs it on every change, also on one that is
only pages; scripts/integration.py runs it too."""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def anchors(page):
    """The anchors a page's headings get, as GitHub makes them."""
    titles = re.findall(r"^#+ (.*)$", re.sub(r"```.*?```", "", page.read_text(), flags=re.S), re.M)
    return {re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-") for title in titles}


def broken_links():
    broken = []
    pages = [*(ROOT / "docs").rglob("*.md"), ROOT / "README.md", *(ROOT / "examples").rglob("README.md")]
    for page in pages:
        text = re.sub(r"```.*?```", "", page.read_text(), flags=re.S)
        for target, _, anchor in (link.partition("#") for link in re.findall(r"\]\(([^)\s]+)\)", text)):
            if re.match(r"[a-z]+:", target):
                continue
            there = (page.parent / target).resolve() if target else page
            if not there.exists() or (anchor and there.suffix == ".md" and anchor not in anchors(there)):
                broken.append(f"{page.relative_to(ROOT)} -> {target}#{anchor}")
    return broken


if __name__ == "__main__":
    found = broken_links()
    print("\n".join(found) or "every link leads somewhere")
    sys.exit(1 if found else 0)
