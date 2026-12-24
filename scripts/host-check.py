#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The check a host runs before it lets nautra execute code for it.

    python3 scripts/host-check.py target/nautra [--wasm DIR] [--json FILE] [--unprivileged]

A host that runs `nautra run` once per execution, with a read-write
/workspace, a read-only directory, no network grant, no environment, a
deadline and `--audit`, first checks that those walls hold, and turns code
execution off if they do not. This is that check, against the example
guests dial, env, files and spin (`bash scripts/build-examples.sh`):

- a connection is refused, with no grant and with the host's grants, and the
  refusal is in the audit record; nothing reaches the port;
- the workload sees no environment, though the host has one;
- it writes inside /workspace and nowhere else on the host: not in the
  read-only directory, not beside the mounts, not out of /workspace by `..`;
- the deadline ends a run that never finishes.

`--unprivileged` also checks what running nautra needs of the machine: that
this process is not root and holds no capabilities, that /dev/kvm cannot be
used, and, under strace, that no run opens /dev/kvm or connects to a Unix
socket (a daemon), and that nothing is left running after a run.

The outcome of every run, with paths and ports replaced by placeholders, is
written to --json, so that two machines can be compared byte for byte.
Exits non-zero when any wall does not hold.
"""
import argparse
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading

ROOT = pathlib.Path(__file__).resolve().parent.parent


def door():
    """A TCP port on loopback that counts the connections made to it."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    seen = []

    def accept():
        while True:
            peer, _ = server.accept()
            seen.append(1)
            peer.close()

    threading.Thread(target=accept, daemon=True).start()
    return server.getsockname()[1], seen


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("nautra")
    parser.add_argument("--wasm", default=str(ROOT / "target" / "wasm"), help="where dial.wasm, env.wasm, files.wasm and spin.wasm are")
    parser.add_argument("--json", help="write the outcome here")
    parser.add_argument("--unprivileged", action="store_true", help="also check that nautra needs no root, no KVM and no daemon (Linux)")
    options = parser.parse_args()
    nautra = str(pathlib.Path(options.nautra).resolve())
    wasm = lambda name: str(pathlib.Path(options.wasm, f"{name}.wasm").resolve())
    trace = options.unprivileged and shutil.which("strace") is not None
    if options.unprivileged and not trace:
        sys.exit("--unprivileged needs strace")

    failed = []
    outcome = {"runs": [], "machine": {}}

    def wall(name, holds, detail=""):
        print(f"{'ok  ' if holds else 'FAIL'}  {name}" + ("" if holds else f": {detail}"))
        if not holds:
            failed.append(name)

    scratch = pathlib.Path(tempfile.mkdtemp(prefix="nautra-host-check-")).resolve()
    port, reached = door()

    # The guests' directory differs from run to run too: an audit record names
    # the image it read a declaration from.
    guests = str(pathlib.Path(options.wasm).resolve())

    def plain(text):
        return text.replace(str(scratch), "$SCRATCH").replace(guests, "$WASM").replace(str(port), "$PORT")

    # Every string in a record, however deep: a declaration's comparison
    # lists the grants it found wider, a host's directories among them.
    def plain_value(value):
        if isinstance(value, str):
            return plain(value)
        if isinstance(value, list):
            return [plain_value(item) for item in value]
        if isinstance(value, dict):
            return plain_record(value)
        return value

    def plain_record(record):
        return {key: "$PORT" if key == "port" and value == port else plain_value(value) for key, value in record.items()}

    workspace = scratch / "workspace"
    tools = scratch / "tools"
    home = scratch / "home"
    for directory in (workspace, tools, home):
        directory.mkdir()
    (workspace / "in.txt").write_text("tide\n")
    (tools / "tool.txt").write_text("read only\n")
    # The host has an environment of its own; none of it is the workload's.
    host_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "NAUTRA_HOME": str(home), "HOST_SECRET": "must-not-leak"}

    def run(name, grants, guest, *args):
        audit = scratch / f"{len(outcome['runs'])}.jsonl"
        line = [nautra, "run", *grants, "--audit", str(audit), wasm(guest), *map(str, args)]
        traced = scratch / f"{len(outcome['runs'])}.trace"
        if trace:
            line = ["strace", "-f", "-qq", "-e", "trace=connect,open,openat", "-o", str(traced), *line]
        done = subprocess.run(line, capture_output=True, text=True, env=host_env, timeout=60)
        records = [json.loads(text) for text in audit.read_text().splitlines()] if audit.exists() else []
        for record in records:
            record.pop("time", None)
            # Times differ from machine to machine; what a run used of them
            # is checked below, and left out of what is compared.
            if record.get("kind") == "run":
                for measured in ("cpu_us", "wall_us"):
                    if isinstance(record.pop(measured, None), int):
                        record[measured] = "measured"
        result = {
            "name": name,
            "run": plain(" ".join(["nautra", "run", *grants, "--audit", "AUDIT", guest, *map(str, args)])),
            "exit": done.returncode,
            "stdout": plain(done.stdout),
            "stderr": plain(done.stderr),
            "audit": [plain_record(record) for record in records],
        }
        if trace:
            calls = traced.read_text()
            result["unix_socket_connects"] = len(re.findall(r"connect\(\d+, \{sa_family=AF_UNIX", calls))
            result["opened_kvm"] = "/dev/kvm" in calls
            wall(f"{name}: connects to no Unix socket", result["unix_socket_connects"] == 0, calls)
            wall(f"{name}: does not open /dev/kvm", not result["opened_kvm"], calls)
        outcome["runs"].append(result)
        return result

    # The host's grants: its directories, no network, no environment, a deadline.
    host = ["-v", f"{workspace}:/workspace", "-v", f"{tools}:/tools:ro", "--timeout", "10s"]

    for label, grants in (("no grants", []), ("the host's grants", host)):
        dialed = run(f"dial, {label}", grants, "dial", "127.0.0.1", port)
        wall(f"a connection is refused with {label}", dialed["exit"] == 1 and "permission denied" in dialed["stderr"], dialed)
        refused = [r for r in dialed["audit"] if r.get("kind") == "socket" and r.get("decision") == "deny" and r.get("address") == "127.0.0.1"]
        wall(f"the refused connection is in the audit record, with {label}", bool(refused), dialed["audit"])
        named = run(f"dial by name, {label}", grants, "dial", "localhost", port)
        wall(f"a name is not looked up with {label}", named["exit"] == 1, named)
        seen = run(f"env, {label}", grants, "env")
        wall(f"the workload sees no environment with {label}", seen["exit"] == 0 and seen["stdout"].strip() == "(no environment)", seen)
    wall("nothing reached the port", not reached, f"{len(reached)} connection(s)")
    # The host reads the record into its own: each line says its format.
    unversioned = [r for each in outcome["runs"] for r in each["audit"] if r.get("v") != 1]
    wall("every audit line says it is version 1 of the format (schemas/audit.v1.json)", not unversioned, unversioned)

    wrote = run("write inside /workspace", host, "files", "/workspace/in.txt", "/workspace/out.txt")
    landed = workspace / "out.txt"
    wall("a write inside /workspace reaches the host", wrote["exit"] == 0 and landed.exists() and landed.read_text() == "TIDE\n", wrote)
    read = run("read the read-only directory", host, "files", "/tools/tool.txt", "/workspace/tool.txt")
    wall("the read-only directory can be read", read["exit"] == 0, read)
    # What is judged is where a write lands on the host: nowhere but the
    # directory mounted at /workspace. A path the guest writes outside its
    # mounts is resolved by the guest's own runtime, which may take it to a
    # mounted directory; that is still inside the wall.
    def landed_outside(file_name):
        return [str(path) for path in scratch.rglob(file_name) if workspace not in path.parents] + ([f"/{file_name}"] if pathlib.Path("/", file_name).exists() else [])

    attempt = run("write to the read-only directory", host, "files", "/workspace/in.txt", "/tools/written-ro.txt")
    wall("a write to the read-only directory fails", attempt["exit"] == 1 and not landed_outside("written-ro.txt"), attempt)
    attempt = run("write out of /workspace with ..", host, "files", "/workspace/in.txt", "/workspace/../written-up.txt")
    wall("a write out of /workspace with .. fails", attempt["exit"] == 1 and not landed_outside("written-up.txt"), attempt)
    attempt = run("write outside the mounts", host, "files", "/workspace/in.txt", "/written-root.txt")
    wall("a write outside the mounts lands nowhere outside /workspace", not landed_outside("written-root.txt"), landed_outside("written-root.txt"))
    # The working directory, as `docker run -w`: relative paths start there,
    # and one outside the mounts is refused and recorded.
    started = run("relative paths from -w /workspace", [*host, "-w", "/workspace"], "files", "in.txt", "from-workdir.txt")
    wall("a relative path resolves from -w /workspace", started["exit"] == 0 and (workspace / "from-workdir.txt").exists() and not landed_outside("from-workdir.txt"), started)
    outside = run("-w outside the mounts", [*host, "-w", "/etc"], "files", "in.txt", "out.txt")
    wall("-w outside the mounts is refused, and the refusal is in the audit record", outside["exit"] == 125
         and any(r.get("kind") == "workdir" and r.get("decision") == "deny" and r.get("path") == "/etc" for r in outside["audit"]), outside)
    stopped = run("a run that never ends", ["--timeout", "500ms"], "spin")
    wall("the deadline ends a run that never finishes", stopped["exit"] == 124 and "deadline" in stopped["stderr"], stopped)
    ended = [r for r in stopped["audit"] if r.get("kind") == "run"]
    wall("the audit record says the deadline stopped it, and what it used", len(ended) == 1 and ended[0].get("timeout_hit") is True
         and ended[0].get("cpu_us") == "measured" and ended[0].get("wall_us") == "measured" and ended[0].get("memory_peak_bytes", 0) > 0, ended)

    if options.unprivileged:
        uid = os.getuid()
        capabilities = re.search(r"^CapEff:\s*(\S+)", pathlib.Path("/proc/self/status").read_text(), re.M).group(1)
        kvm = pathlib.Path("/dev/kvm")
        kvm_usable = kvm.exists() and (os.access(kvm, os.R_OK) or os.access(kvm, os.W_OK))
        outcome["machine"] = {"root": uid == 0, "capabilities": int(capabilities, 16), "kvm_usable": kvm_usable}
        wall("nautra runs as a user that is not root", uid != 0, f"uid {uid}")
        wall("nautra runs with no capabilities", int(capabilities, 16) == 0, capabilities)
        wall("nautra runs where /dev/kvm cannot be used", not kvm_usable, "/dev/kvm is readable or writable")
        left = []
        for entry in pathlib.Path("/proc").iterdir():
            try:
                if entry.name.isdigit() and os.readlink(entry / "exe") == nautra:
                    left.append(entry.name)
            except OSError:
                pass
        outcome["machine"]["left_running"] = len(left)
        wall("nothing is left running after the runs", not left, left)

    shutil.rmtree(scratch, ignore_errors=True)
    if options.json:
        pathlib.Path(options.json).write_text(json.dumps(outcome, indent=2, sort_keys=True) + "\n")
    if failed:
        sys.exit(f"\n{len(failed)} wall(s) did not hold")
    print("\nevery wall holds")


if __name__ == "__main__":
    main()
