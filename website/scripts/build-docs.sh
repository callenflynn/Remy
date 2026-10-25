#!/bin/sh
# Build Remy docs HTML with pinned nsDocs, then stage into public/docs/.
# Run from website/. Fails closed: any step failing aborts the site build.
set -eu

cd "$(dirname "$0")/.."

command -v nsdocs >/dev/null 2>&1 || {
  echo "build-docs.sh: error: 'nsdocs' not on PATH." >&2
  echo "  pip install -r requirements-docs.txt   (use a venv; see README.md)" >&2
  exit 1
}

rm -rf docs/wiki
nsdocs --config nsdocs.yml
test -f docs/wiki/index.html || { echo "build-docs.sh: error: index.html missing after nsdocs run" >&2; exit 1; }

# Deterministic post-processing (site links, edit-link paths, dark-only
# theme, CSS scoping hook). Fails the build if the generator output
# changes shape.
python3 scripts/postprocess-docs.py

rm -rf public/docs
mkdir -p public/docs
cp docs/wiki/*.html public/docs/

count=$(ls public/docs/*.html | wc -l)
echo "build-docs.sh: staged $count docs pages into public/docs/"
