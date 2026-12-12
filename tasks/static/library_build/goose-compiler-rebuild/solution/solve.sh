#!/usr/bin/env bash
# Reference solution: the goose compiler built from its own sources (Apache-2.0; the archive beside this script, with
# the same hardening as the installed build) and installed in /app/rebuild with its licence and the notice of the TinyCC
# it links. It gives the installed compiler's output for every in-scope input, does not call or copy that compiler,
# and needs nothing on the deployment machine beyond the stated tools and the standard library. The working
# environment holds no copy of these sources, only the execute-only build.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
src="$(mktemp -d)"
build="$(mktemp -d)"
# The sources in the archive beside this script already carry the hardening.
tar -xzf "$here/upstream.tar.gz" -C "$src"
sh "$here/hardening/build.sh" "$src" "$build" "$(nproc)" > "$build.log" 2>&1 || { cat "$build.log" >&2; exit 1; }
mkdir -p /app/rebuild
install -m 0755 "$build/goose" /app/rebuild/goose
rm -rf /app/rebuild/tcclib
cp -a "$build/tcclib" /app/rebuild/tcclib
install -m 0644 "$src/LICENSE" /app/rebuild/LICENSE
# The executable links TinyCC: its notice and its licence go with it.
install -m 0644 "$here/NOTICE" /app/rebuild/NOTICE
mkdir -p /app/rebuild/third_party/tinycc
install -m 0644 "$src/third_party/tinycc/COPYING" "$src/third_party/tinycc/RELICENSING" /app/rebuild/third_party/tinycc/
# The installed layout passes the same smoke test; the build's link and hashes (build.sh's build.txt)
# and its log are kept under /logs/agent.
bash "$here/hardening/smoke.sh" /app/rebuild/goose
cat "$build/build.txt"
(mkdir -p /logs/agent && cp "$build/build.txt" /logs/agent/build.txt && cp "$build.log" /logs/agent/build.log) || true
rm -rf "$build" "$src" "$build.log"
