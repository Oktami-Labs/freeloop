#!/bin/sh
# Build exactly the package we ship, install into a fresh prefix, and exercise both runtimes offline of model APIs.
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
npm pack --silent --pack-destination "$tmp" >/dev/null
npm install --prefix "$tmp/prefix" --global --no-audit --no-fund "$tmp"/*.tgz >/dev/null
pkg="$tmp/prefix/lib/node_modules/@oktami-labs/freeloop"
mkdir -p "$tmp/home" "$tmp/work"; cd "$tmp/work"
unset PYTHONPATH FREELOOP_CORE FREELOOP_TUI FREELOOP_OFFICE_WORKER
export FREELOOP_HOME="$tmp/home"
"$tmp/prefix/bin/freeloop" --version
"$tmp/prefix/bin/freeloop" sessions
test -r "$pkg/src/freeloop/prompt.md"
node --input-type=module -e 'await import(process.argv[1])' "$pkg/tui/dist/components.js"
printf '{"type":"state","id":1}\n{"type":"quit","id":2}\n' | "$tmp/prefix/bin/freeloop" rpc > "$tmp/out"
grep -q '"event": "hello"' "$tmp/out" && grep -q '"command": "quit"' "$tmp/out"
