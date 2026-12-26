#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Which sources each of gVisor's test programs is made of, as its BUILD file says:
a line for each, with the program's name and then the files. Used by build-gvisor.sh.

    python3 scripts/gvisor_plan.py test/syscalls/linux"""
import pathlib, sys

where = pathlib.Path(sys.argv[1])
rules = {}


def rule(kind):
    def noted(**given):
        rules[given["name"]] = (kind, given)
    return noted


class Names(dict):
    """What BUILD files call and this has no use for gives nothing."""
    def __missing__(self, name):
        return lambda *_, **__: []


names = Names(cc_library=rule("library"), cc_binary=rule("program"), select=lambda ways, **_: ways.get("//conditions:default", []),
              gtest="", gbenchmark="", gbenchmark_internal="", __builtins__={"None": None, "True": True, "False": False})
exec(compile((where / "BUILD").read_text(), "BUILD", "exec"), names)


def texts(value):
    return [x for x in value if isinstance(x, str)] if isinstance(value, (list, tuple)) else []


def sources(name, seen):
    if name in seen or name not in rules:
        return []
    seen.add(name)
    given = rules[name][1]
    own = [x for x in texts(given.get("srcs")) if x.endswith(".cc")]
    return own + [x for dep in texts(given.get("deps")) if dep.startswith(":") for x in sources(dep[1:], seen)]


for name, (kind, _) in rules.items():
    files = [x for x in dict.fromkeys(sources(name, set())) if (where / x).exists()]
    if kind == "program" and files:
        print(name, *files)
