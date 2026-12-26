#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Builds the playground (playground/) into the site, at /playground/: nautra's
# own reading of a line and its exit (src/playground.almd), and the workload,
# each as Wasm with the JavaScript that loads it.
#
#   bash scripts/build-playground.sh [OUT]      OUT defaults to site/public/playground
set -euo pipefail
cd "$(dirname "$0")/.."
almide="$PWD/${ALMIDE:-.tools/almide/almide}"
out="${1:-site/public/playground}"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
"$almide" build src/playground.almd --target wasm --host js -o "$out/policy.wasm"
cp playground/index.html native/engine/web/nautra.mjs playground/proxy.mjs native/engine/web/sealed.mjs native/engine/web/shelf.mjs playground/og.png playground/nautra-jp.woff2 playground/nautra-font-OFL.txt "$out/"
(cd kernel && "$almide" build src/main.almd --target wasm --allow-incomplete-verification -o "$out/kernel.wasm")
# The layers of an image of Docker Hub's library, named by their digests in a
# file, into a directory as layer0.tar.gz and on.
layers() {
  local token n=0
  token=$(curl -fsSL "https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/$1:pull" | python3 -c 'import json, sys; print(json.load(sys.stdin)["token"])')
  mkdir -p "$3"
  while read -r digest; do
    curl -fsSL -H "Authorization: Bearer $token" "https://registry-1.docker.io/v2/library/$1/blobs/$digest" -o "$3/layer$n.tar.gz"
    echo "${digest#sha256:}  $3/layer$n.tar.gz" | sha256sum -c -
    n=$((n + 1))
  done < "$2"
}
layers python playground/layers.txt "$out"
# ruby:3.4-alpine, which the playground starts when asked with ?image=ruby.
layers ruby playground/ruby-layers.txt "$out/ruby"
rm -f "$out"/*.d.ts
