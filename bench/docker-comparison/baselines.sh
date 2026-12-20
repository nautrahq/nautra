#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Nautra against the strongest baselines found, every point repeated. Runs on
# the VM itself as root (not in a container), so that crun and runc can be
# called directly. Needs: nautra and wasmtime on PATH, crun, runc, docker,
# hyperfine, wrk, curl, python3; the built programs in /w (out/ of build.sh)
# and the nb-*:native images loaded into Docker.
#
#   baselines.sh RESULTS_DIR
#   REPS (default 5) repetitions of every point; SECS (default 5) per wrk run.
#   SECTIONS (default "1 2 3 4") which of the four parts below to run.
#   CONTAINERS=0 leaves crun, runc and Docker out of part 3, which then needs
#   none of them. RUNNERS (default all) names the wasm runners part 3 measures.
set -euo pipefail
R="$(realpath -m "${1:-results}")"
REPS="${REPS:-5}"
SECS="${SECS:-5}"
CS="${CS:-1 2 4 8 16 32}"
SECTIONS="${SECTIONS:-1 2 3 4}"
CONTAINERS="${CONTAINERS:-1}"
W=/w
on() { [[ " $SECTIONS " == *" $1 "* ]]; }
mkdir -p "$R" /b
cd "$W"

{
  echo "$(lscpu | sed -n 's/^Model name: *//p' | head -1), $(nproc) CPUs, $(free -g | awk '/Mem:/{print $2}') GiB"
  echo "$(. /etc/os-release; echo "$PRETTY_NAME"), kernel $(uname -r), $(uname -m)"
  nautra --version; wasmtime --version
  if [ "$CONTAINERS" = 1 ]; then crun --version | head -1; runc --version | head -1; docker --version; fi
  hyperfine --version 2>/dev/null || true; { wrk -v 2>&1 || true; } | head -1
} > "$R/machine.txt"
cat "$R/machine.txt"

# The bodies: 3 bytes for echo, 64 KiB for hash, and the answer each must give.
printf abc > /tmp/body-echo
python3 -c 'import base64, random; random.seed(1); print(base64.b64encode(random.randbytes(49152)).decode(), end="")' > /tmp/body-hash
EXPECT_echo="got 3 chars"
EXPECT_hash="sha256 $(sha256sum /tmp/body-hash | cut -d' ' -f1) of 65536 chars"

if [ "$CONTAINERS" = 1 ]; then
# One OCI bundle per program, unpacked from the same FROM scratch image that
# docker runs: the rootfs read-only, the default namespaces of `crun spec`
# (its own network namespace with no network, as `--network none`).
for p in hello echo hash; do
  rm -rf "/b/$p"; mkdir -p "/b/$p/rootfs"
  id=$(docker create "nb-$p:native"); docker export "$id" | tar -x -C "/b/$p/rootfs"; docker rm "$id" >/dev/null
  (cd "/b/$p" && crun spec)
  python3 - "/b/$p/config.json" <<'PY'
import json, sys
p = sys.argv[1]; c = json.load(open(p))
c["process"]["args"] = ["/app"]; c["process"]["terminal"] = False; c["root"]["readonly"] = True
json.dump(c, open(p, "w"), indent=1)
PY
done
echo hi | crun run --bundle /b/hello nb-check; echo abc | runc run --bundle /b/echo nb-check
fi

if on 1; then
echo "== 1. start, print one line, exit ($REPS x)"
wasmtime compile "$W/hello.wasm" -o /tmp/hello.cwasm
for r in $(seq "$REPS"); do
  hyperfine -N --style basic --warmup 5 --runs 100 --export-json "$R/start-wasm-$r.json" \
    -n native "$W/hello.linux" \
    -n nautra "nautra run $W/hello.wasm" \
    -n wasmtime "wasmtime run $W/hello.wasm" \
    -n wasmtime-precompiled "wasmtime run --allow-precompiled /tmp/hello.cwasm"
  # $$ is the pid of the shell hyperfine starts, a fresh container name each run.
  hyperfine --style basic --warmup 3 --runs 60 --export-json "$R/start-oci-$r.json" \
    -n crun 'crun run --bundle /b/hello nb-$$' \
    -n runc 'runc run --bundle /b/hello nb-$$'
  hyperfine --style basic --warmup 3 --runs 30 --export-json "$R/start-docker-$r.json" \
    -n docker-run 'docker run --rm --network none nb-hello:native'
done
fi

if on 2; then
echo "== 2. CPU: 300 million rounds of xorshift64 ($REPS x)"
for r in $(seq "$REPS"); do
  hyperfine -N --style basic --warmup 1 --runs 3 --export-json "$R/cpu-$r.json" \
    -n native "$W/mix.linux 300000000" \
    -n nautra "nautra run $W/mix.wasm 300000000" \
    -n wasmtime "wasmtime run $W/mix.wasm 300000000"
done
fi

if on 3; then
echo "== 3. throughput: c = $CS, $REPS x"
rss() { awk -v k="$2" '$1 == k":" {print int($2 / 1024)}' "/proc/$1/status"; }
wait_up() { for _ in $(seq 100); do curl -s -o /dev/null --data-binary x "$1" && return 0; sleep 0.1; done; echo "not up: $1"; exit 1; }
: > "$R/sweep.jsonl"; : > "$R/servers.jsonl"; : > "$R/cpu-use.jsonl"
for wl in echo hash; do
  body=/tmp/body-$wl; expect_var=EXPECT_$wl; expect="${!expect_var}"
  sed "s|/w/echo.wasm|$W/$wl.wasm|" "$W/invoke.toml" > "/tmp/invoke-$wl.toml"
  # The same with no deadline, as wasmtime serve runs: no epoch checks are
  # compiled into the guest.
  sed '/^timeout/d; s|8080|8082|' "/tmp/invoke-$wl.toml" > "/tmp/invoke-nt-$wl.toml"
  nautra run -f "/tmp/invoke-$wl.toml" > "$R/nautra-invoke-$wl.log" 2>&1 & P_INVOKE=$!
  nautra run -f "/tmp/invoke-nt-$wl.toml" > "$R/nautra-invoke-notimeout-$wl.log" 2>&1 & P_INT=$!
  # The same program built as a command component, WASI 0.3 and 0.2
  # (build.sh): the body on stdin, the answer on stdout, as the module.
  for v in p3 p2; do
    sed "s|$W/$wl.wasm|$W/${wl}_$v.wasm|; s|8080|$([ $v = p3 ] && echo 8095 || echo 8097)|" "/tmp/invoke-$wl.toml" > "/tmp/invoke-$v-$wl.toml"
    sed "s|$W/$wl.wasm|$W/${wl}_$v.wasm|; s|8082|$([ $v = p3 ] && echo 8096 || echo 8098)|" "/tmp/invoke-nt-$wl.toml" > "/tmp/invoke-nt-$v-$wl.toml"
  done
  nautra run -f "/tmp/invoke-p3-$wl.toml" > "$R/nautra-invoke-p3-$wl.log" 2>&1 & P_IP3=$!
  nautra run -f "/tmp/invoke-nt-p3-$wl.toml" > "$R/nautra-invoke-p3-notimeout-$wl.log" 2>&1 & P_IP3N=$!
  nautra run -f "/tmp/invoke-p2-$wl.toml" > "$R/nautra-invoke-p2-$wl.log" 2>&1 & P_IP2=$!
  nautra run -f "/tmp/invoke-nt-p2-$wl.toml" > "$R/nautra-invoke-p2-notimeout-$wl.log" 2>&1 & P_IP2N=$!
  nautra run -p 8081:80 "$W/web_$wl.wasm" > "$R/nautra-p-$wl.log" 2>&1 & P_NP=$!
  # A fresh instance for every request, as [invoke] does.
  wasmtime serve -Scli --addr 127.0.0.1:8090 --max-instance-reuse-count 1 "$W/web_$wl.wasm" > "$R/wasmtime-fresh-$wl.log" 2>&1 & P_WF=$!
  # The same with the deadline invoke.toml gives Nautra: -W timeout compiles
  # epoch checks into the guest and arms the deadline for each request.
  wasmtime serve -Scli -W timeout=25s --addr 127.0.0.1:8092 --max-instance-reuse-count 1 "$W/web_$wl.wasm" > "$R/wasmtime-fresh-timeout-$wl.log" 2>&1 & P_WFT=$!
  # Both again with the pool settings Nautra's [invoke] uses (see
  # native/engine/invoke.rs): up to 1 MiB of each linear memory kept resident
  # between instances and reset with PAGEMAP_SCAN, rather than handed back to
  # the kernel and faulted in again.
  KEEP=(-O pooling-memory-keep-resident=1048576 -O pooling-table-keep-resident=65536 -O pooling-pagemap-scan=auto)
  wasmtime serve -Scli "${KEEP[@]}" --addr 127.0.0.1:8093 --max-instance-reuse-count 1 "$W/web_$wl.wasm" > "$R/wasmtime-fresh-keep-$wl.log" 2>&1 & P_WFK=$!
  wasmtime serve -Scli -W timeout=25s "${KEEP[@]}" --addr 127.0.0.1:8094 --max-instance-reuse-count 1 "$W/web_$wl.wasm" > "$R/wasmtime-fresh-keep-timeout-$wl.log" 2>&1 & P_WFKT=$!
  # wasmtime's default for a WASI 0.3 component: an instance takes up to 128
  # requests, 16 at once.
  wasmtime serve -Scli --addr 127.0.0.1:8091 "$W/web_$wl.wasm" > "$R/wasmtime-reuse-$wl.log" 2>&1 & P_WR=$!
  if [ "$CONTAINERS" = 1 ]; then docker run -d -i --network none --name "nb-warm-$wl" "nb-$wl:native" > /dev/null; fi
  ALL=("nautra-invoke $P_INVOKE 8080" "nautra-invoke-notimeout $P_INT 8082"
       "nautra-invoke-p3 $P_IP3 8095" "nautra-invoke-p3-notimeout $P_IP3N 8096"
       "nautra-invoke-p2 $P_IP2 8097" "nautra-invoke-p2-notimeout $P_IP2N 8098" "nautra-p $P_NP 8081"
           "wasmtime-serve-fresh $P_WF 8090" "wasmtime-serve-fresh-timeout $P_WFT 8092"
           "wasmtime-serve-fresh-keep $P_WFK 8093" "wasmtime-serve-fresh-keep-timeout $P_WFKT 8094"
           "wasmtime-serve-reuse $P_WR 8091")
  SERVERS=()
  for s in "${ALL[@]}"; do set -- $s; if [ -z "${RUNNERS:-}" ] || [[ " $RUNNERS " == *" $1 "* ]]; then SERVERS+=("$s"); fi; done
  for s in "${SERVERS[@]}"; do set -- $s; wait_up "http://127.0.0.1:$3/"; done
  for s in "${SERVERS[@]}"; do
    set -- $s; echo "{\"runner\": \"$1\", \"wl\": \"$wl\", \"idle_rss_mib\": $(rss $2 VmRSS)}" >> "$R/servers.jsonl"
  done
  for r in $(seq "$REPS"); do
    for c in $CS; do
      point() { printf '%s %s c=%s rep %s: ' "$1" "$wl" "$c" "$r"; shift; python3 "$W/sweep.py" "$@" | tee /tmp/point; \
                sed "s/^{/{\"runner\": \"$RUNNER\", \"wl\": \"$wl\", \"rep\": $r, /" /tmp/point >> "$R/sweep.jsonl"; }
      for s in "${SERVERS[@]}"; do set -- $s
        RUNNER=$1; point $RUNNER http "http://127.0.0.1:$3/" "$body" "$c" "$SECS" "$expect"
      done
      [ "$CONTAINERS" = 1 ] || continue
      RUNNER=crun;        point $RUNNER proc crun "$wl" "$body" "$c" $((c * 8 > 60 ? c * 8 : 60)) "$expect"
      RUNNER=runc;        point $RUNNER proc runc "$wl" "$body" "$c" $((c * 8 > 60 ? c * 8 : 60)) "$expect"
      RUNNER=docker-exec; point $RUNNER proc docker-exec "$wl" "$body" "$c" $((c * 4 > 60 ? c * 4 : 60)) "$expect"
      RUNNER=docker-run;  point $RUNNER proc docker-run "$wl" "$body" "$c" $((c * 2 > 30 ? c * 2 : 30)) "$expect"
    done
  done
  # CPU the server process used at 32 requests at a time (100 = one core),
  # sampled for 4 s in the middle of an 8 s wrk run, 3 rounds.
  for k in 1 2 3; do
    for s in "${SERVERS[@]}"; do set -- $s
      BODY=$body wrk -t4 -c32 -d8s -s "$W/post.lua" "http://127.0.0.1:$3/" > /tmp/w.txt & WP=$!
      sleep 2; a=$(awk '{print $14+$15}' "/proc/$2/stat"); sleep 4; b=$(awk '{print $14+$15}' "/proc/$2/stat")
      wait $WP
      echo "{\"runner\": \"$1\", \"wl\": \"$wl\", \"round\": $k, \"cpu_pct\": $(( (b - a) * 100 / $(getconf CLK_TCK) / 4 )), \"rps\": $(awk '/Requests\/sec/{print $2}' /tmp/w.txt)}" | tee -a "$R/cpu-use.jsonl"
    done
  done
  for s in "${SERVERS[@]}"; do
    set -- $s; echo "{\"runner\": \"$1\", \"wl\": \"$wl\", \"peak_rss_mib\": $(rss $2 VmHWM)}" >> "$R/servers.jsonl"
  done
  for s in "${SERVERS[@]}"; do
    set -- $s; echo "{\"runner\": \"$1\", \"wl\": \"$wl\", \"rss_after_mib\": $(rss $2 VmRSS)}" >> "$R/servers.jsonl"
  done
  PIDS=(); for s in "${ALL[@]}"; do set -- $s; PIDS+=("$2"); done
  kill "${PIDS[@]}"; wait "${PIDS[@]}" 2>/dev/null || true
  if [ "$CONTAINERS" = 1 ]; then docker rm -f "nb-warm-$wl" > /dev/null; fi
done
fi

if on 4; then
echo "== 4. 50 idle instances held open at once ($REPS x)"
: > "$R/density.jsonl"
for r in $(seq "$REPS"); do
  for k in nautra wasmtime crun runc docker; do
    python3 "$W/density.py" $k 50 | tee /tmp/d | head -1
    tail -1 /tmp/d | sed "s/^{/{\"rep\": $r, /" >> "$R/density.jsonl"
  done
done
fi

python3 "$W/summarize.py" "$R" | tee "$R/summary.md"
