#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Builds gVisor's system call tests for arm64 Linux, in a container on arm64
# Linux or a Mac, into a directory scripts/gvisor.py runs them from. They are
# fetched and run beside nautra; nothing of them is kept here.
#
#   bash scripts/build-gvisor.sh OUT
#
# gVisor builds them with Bazel. Here scripts/gvisor_plan.py reads from its BUILD
# file which sources each program is made of, and a compiler does the rest. A
# program that does not build is one scripts/gvisor.py says did not run.
set -euo pipefail
commit=88a10c9
here="$(cd "$(dirname "$0")" && pwd)"
out="$(mkdir -p "$1" && cd "$1" && pwd)"
docker build -q --platform linux/arm64 -t nautra-gvisor-tests - <<'IMAGE' >/dev/null
FROM mirror.gcr.io/library/debian:trixie-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends g++ cmake ninja-build git ca-certificates python3 libcap-dev linux-libc-dev >/dev/null
RUN git clone -q --depth 1 -b 20260107.1 https://github.com/abseil/abseil-cpp /src/absl
RUN git clone -q --depth 1 -b v1.17.0 https://github.com/google/googletest /src/gtest
RUN git clone -q --depth 1 -b v1.9.4 https://github.com/google/benchmark /src/bench
RUN set -e; for p in bench absl gtest; do cmake -G Ninja -S /src/$p -B /b/$p -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_STANDARD=20 -DABSL_PROPAGATE_CXX_STD=ON -DABSL_BUILD_TESTING=OFF -DBENCHMARK_ENABLE_TESTING=OFF -DCMAKE_INSTALL_PREFIX=/usr/local >/dev/null; ninja -C /b/$p install >/dev/null; done; rm -rf /b /src
# The one thing the tests take from Bazel: where its files are.
RUN mkdir -p /x/tools/cpp/runfiles && printf '#pragma once\n#include <memory>\n#include <string>\nnamespace bazel::tools::cpp::runfiles { struct Runfiles { static Runfiles* CreateForTest(std::string*) { return new Runfiles; } static Runfiles* Create(const std::string&, std::string*) { return new Runfiles; } std::string Rlocation(const std::string& p) const { return "/" + p; } }; }\n' > /x/tools/cpp/runfiles/runfiles.h
IMAGE
docker run --rm -i --platform linux/arm64 -e commit="$commit" -v "$out:/o" -v "$here/gvisor_plan.py:/plan.py:ro" nautra-gvisor-tests bash -s <<'BUILD'
set -euo pipefail
git clone -q --filter=blob:none --no-checkout https://github.com/google/gvisor.git /s
cd /s
git sparse-checkout set test/util test/syscalls pkg
git checkout -q "$commit"
python3 /plan.py test/syscalls/linux > /o/plan.txt
export flags="-std=c++20 -O1 -I/s -I/x -w -fpermissive"
export libs="$(echo /usr/local/lib/libabsl_*.a) -lgmock -lgtest -lbenchmark -l:libcap.a -lpthread -lutil -lrt"
mkdir -p /w/util /w/test /o/bin
ls test/util/*.cc | grep -vE '_test\.cc|benchmark_main|fuse' | xargs -P "$(nproc)" -I{} sh -c 'g++ $flags -c {} -o /w/util/$(basename {} .cc).o 2>/dev/null || true'
mv /w/util/test_main.o /w/test_main.o
ar rcs /w/util.a /w/util/*.o
cut -d' ' -f2- /o/plan.txt | tr ' ' '\n' | sort -u | xargs -P "$(nproc)" -I{} sh -c 'g++ $flags -c test/syscalls/linux/{} -o /w/test/{}.o 2>/dev/null || true'
link() {
  name="$1"; shift
  objects=("${@/#//w/test/}"); objects=("${objects[@]/%/.o}")
  main=/w/test_main.o
  if nm "${objects[@]}" 2>/dev/null | grep -q ' T main$'; then main=; fi
  g++ -s -static-libstdc++ -static-libgcc "${objects[@]}" $main -Wl,--start-group /w/util.a $libs -Wl,--end-group -o "/o/bin/$name" 2>/dev/null || true
}
export -f link
xargs -P "$(nproc)" -L 1 bash -c 'link "$@"' _ < /o/plan.txt
BUILD
echo "$(ls "$out/bin" | wc -l) programs in $out"
