#!/bin/sh
# Remy self-contained installer: Linux + macOS (POSIX sh).
#
#   stable:  curl -fsSL https://raw.githubusercontent.com/callenflynn/Remy/main/install.sh | sh
#   nightly: curl -fsSL https://raw.githubusercontent.com/callenflynn/Remy/main/install.sh | sh -s -- --channel nightly
#
# Trust note: piping a downloaded script into a shell executes it with YOUR
# user privileges. This script only reads/writes inside your home directory,
# never asks for root, only downloads from github.com over HTTPS, verifies
# SHA-256 checksums before installing anything, and aborts (leaving the
# previous install untouched) on any download/verification failure. Read it
# first if you like: less <(curl -fsSL <url>).
#
# Env overrides (testing/troubleshooting only):
#   REMY_REPO      owner/repo            (default callenflynn/Remy)
#   REMY_API_BASE  GitHub API base       (default https://api.github.com)
#   REMY_HOME      install root override (default <home>/remy)
set -eu

REPO="${REMY_REPO:-callenflynn/Remy}"
API_BASE="${REMY_API_BASE:-https://api.github.com}"
CHANNEL="stable"
VERSION=""
DIR=""
NO_PATH=0
YES=0
ALLOW_STALE=0
UNINSTALL=0
REMOVE_DATA=0
CHECK_ONLY=0
INSTALLER_ID="install.sh 1.0"

usage() {
  cat <<EOF
usage: install.sh [options]
  --channel stable|nightly   release channel (default stable)
  --version TAG              stable: pin release tag (default: latest)
  --dir DIR                  install root (default <home>/remy)
  --no-path                  skip PATH integration
  --yes                      non-interactive (assume yes)
  --allow-stale              nightly: accept newest built artifact when HEAD
                             has no successful build yet (default: fail)
  --uninstall [--remove-data] remove the installation (data kept by default)
  --check                    detect platform and print what would install
  -h, --help
EOF
}

fail() { echo "install.sh: error: $*" >&2; exit 1; }
info() { echo "install.sh: $*"; }
need_cmd() { command -v "$1" >/dev/null 2>&1 || fail "missing required command: $1"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --channel) CHANNEL="${2:-}"; shift 2;;
    --channel=*) CHANNEL="${1#--channel=}"; shift;;
    --version) VERSION="${2:-}"; shift 2;;
    --version=*) VERSION="${1#--version=}"; shift;;
    --dir) DIR="${2:-}"; shift 2;;
    --dir=*) DIR="${1#--dir=}"; shift;;
    --no-path) NO_PATH=1; shift;;
    --yes) YES=1; shift;;
    --allow-stale) ALLOW_STALE=1; shift;;
    --uninstall) UNINSTALL=1; shift;;
    --remove-data) REMOVE_DATA=1; shift;;
    --check) CHECK_ONLY=1; shift;;
    -h|--help) usage; exit 0;;
    *) fail "unknown argument: $1 (see --help)";;
  esac
done

case "$CHANNEL" in stable|nightly) ;; *) fail "channel must be stable|nightly";; esac

# --- home + platform -------------------------------------------------------
if [ -n "$DIR" ]; then ROOT="$DIR"; elif [ -n "${REMY_HOME:-}" ]; then ROOT="$REMY_HOME"; else
  HOME_DIR="${HOME:-}"
  [ -n "$HOME_DIR" ] || fail "HOME is not set; pass --dir DIR"
  ROOT="$HOME_DIR/remy"
fi

OS="$(uname -s)"; MACH="$(uname -m)"
case "$OS" in
  Linux) OS_ID="linux";;
  Darwin) OS_ID="macos";;
  *) fail "unsupported OS: $OS (see docs/install.md)";;
esac
case "$MACH" in
  x86_64|amd64) ARCH_ID="x86_64";;
  arm64|aarch64) ARCH_ID="aarch64";;
  *) fail "unsupported CPU: $MACH (supported: x86_64, aarch64)";;
esac
TARGET="${ARCH_ID}-${OS_ID}"
ASSET="remy-${TARGET}"

if [ "$CHECK_ONLY" = 1 ]; then
  echo "os=$OS_ID arch=$ARCH_ID target=$TARGET asset=$ASSET channel=$CHANNEL root=$ROOT"
  exit 0
fi

if [ "$UNINSTALL" = 1 ]; then
  [ -d "$ROOT" ] || { info "nothing to remove ($ROOT does not exist)"; exit 0; }
  if [ "$REMOVE_DATA" = 1 ]; then
    rm -rf "$ROOT" || fail "could not remove $ROOT"
    info "removed $ROOT entirely (including user data)"
  else
    for d in bin cache logs updates manifest.json; do rm -rf "$ROOT/$d"; done
    info "removed binaries, cache, logs, staging, manifest; kept config data memory plugins backups under $ROOT"
    info "to remove everything: install.sh --uninstall --remove-data"
  fi
  # Remove PATH lines this installer added (other lines untouched).
  for rc in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.zshrc" "$HOME/.zprofile"; do
    [ -f "$rc" ] || continue
    if grep -q "$ROOT/bin" "$rc" 2>/dev/null; then
      grep -v "$ROOT/bin" "$rc" > "$rc.remy-tmp" && mv "$rc.remy-tmp" "$rc"
      info "removed PATH entry from $rc"
    fi
  done
  exit 0
fi

need_cmd curl
if command -v sha256sum >/dev/null 2>&1; then SHA_CMD="sha256sum"; elif command -v shasum >/dev/null 2>&1; then SHA_CMD="shasum -a 256"; else fail "need sha256sum or shasum"; fi

# --- resolve what to download ----------------------------------------------
TAG=""; COMMIT=""; LABEL=""
if [ "$CHANNEL" = stable ]; then
  if [ -n "$VERSION" ]; then
    TAG="$VERSION"
    case "$TAG" in v[0-9]*.[0-9]*.[0-9]*) ;; *) fail "--version must look like v1.2.3 (got $TAG)";;
    esac
    case "$TAG" in *-*|*beta*|*rc*|*nightly*|*alpha*|*preview*|*dev*) fail "$TAG is not a stable release tag; refusing on the stable channel";; esac
  else
    # GitHub's /releases/latest resolves to the newest published,
    # non-prerelease, non-draft release -- exactly the stable definition.
    LATEST_URL="$(curl -fsSIL -o /dev/null -w '%{url_effective}' "https://github.com/${REPO}/releases/latest" 2>/dev/null)" \
      || fail "could not resolve the latest stable release (network or no stable release yet)"
    case "$LATEST_URL" in
      */tag/*) TAG="${LATEST_URL##*/tag/}";;
      *) fail "no published stable release found for ${REPO} yet (see docs/install.md)";;
    esac
    TAG="$(printf '%s' "$TAG" | tr -d '\n' | sed 's/[^A-Za-z0-9._+-]//g')"
    case "$TAG" in v[0-9]*.[0-9]*.[0-9]*) ;; *) fail "latest release tag '$TAG' is not a stable version; refusing (see docs/install.md)";; esac
  fi
  LABEL="$TAG"
  BASE_URL="https://github.com/${REPO}/releases/download/${TAG}"
else
  # Nightly: HEAD commit of the default branch (never assume main/master).
  REPO_JSON="$(curl -fsSL -H 'Accept: application/vnd.github+json' "${API_BASE}/repos/${REPO}" 2>/dev/null)" \
    || fail "could not reach the repo API (network?)"
  BRANCH="$(printf '%s' "$REPO_JSON" | sed -n 's/.*"default_branch"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n1)"
  [ -n "$BRANCH" ] || fail "could not determine the default branch"
  COMMITS_JSON="$(curl -fsSL -H 'Accept: application/vnd.github+json' "${API_BASE}/repos/${REPO}/commits?sha=${BRANCH}&per_page=1" 2>/dev/null)" \
    || fail "could not reach the commits API (network?)"
  HEAD_SHA="$(printf '%s' "$COMMITS_JSON" | sed -n 's/.*"sha"[[:space:]]*:[[:space:]]*"\([0-9a-f]\{40\}\)".*/\1/p' | head -n1)"
  [ -n "$HEAD_SHA" ] || fail "could not determine HEAD commit of $BRANCH"
  # Newest built nightly artifact + the commit it was built from.
  NIGHTLY_META="$(curl -fsSL "https://github.com/${REPO}/releases/download/nightly/nightly.json" 2>/dev/null)" \
    || fail "no nightly build published yet (see docs/install.md)"
  BUILT_SHA="$(printf '%s' "$NIGHTLY_META" | sed -n 's/.*"sha"[[:space:]]*:[[:space:]]*"\([0-9a-f]\{40\}\)".*/\1/p' | head -n1)"
  [ -n "$BUILT_SHA" ] || fail "nightly metadata is malformed; refusing"
  if [ "$BUILT_SHA" != "$HEAD_SHA" ]; then
    MSG="newest nightly artifact is $BUILT_SHA but HEAD is $HEAD_SHA (latest commit has no successful build yet)"
    if [ "$ALLOW_STALE" = 1 ]; then
      info "warning: $MSG; installing newest available"
    else
      fail "$MSG; re-run later or pass --allow-stale"
    fi
  fi
  COMMIT="$BUILT_SHA"
  BASE_URL="https://github.com/${REPO}/releases/download/nightly"
  LABEL="nightly+$(printf '%s' "$COMMIT" | cut -c1-7)"
fi

info "channel=$CHANNEL target=$TARGET label=$LABEL root=$ROOT"

# --- download + verify (before touching any installed file) -----------------
TMP="$(mktemp -d)" || fail "could not create temp dir"
trap 'rm -rf "$TMP"' EXIT INT TERM
curl -fsSL --proto '=https' -o "$TMP/$ASSET" "$BASE_URL/$ASSET" \
  || fail "download failed: $BASE_URL/$ASSET (no compatible asset? see docs/install.md)"
curl -fsSL --proto '=https' -o "$TMP/$ASSET.sha256" "$BASE_URL/$ASSET.sha256" \
  || fail "checksum file missing for $ASSET; refusing to install without integrity proof"
EXPECTED="$(sed -n 's/^\([0-9a-fA-F]\{64\}\)[[:space:]].*/\1/p; s/^\([0-9a-fA-F]\{64\}\)$/\1/p' "$TMP/$ASSET.sha256" | head -n1 | tr 'A-F' 'a-f')"
[ -n "$EXPECTED" ] || fail "checksum file has no valid sha256 for $ASSET"
ACTUAL="$($SHA_CMD "$TMP/$ASSET" | awk '{print $1}' | tr 'A-F' 'a-f')"
[ "$ACTUAL" = "$EXPECTED" ] || fail "checksum mismatch for $ASSET (corrupt or tampered); refusing install"
chmod +x "$TMP/$ASSET" || fail "chmod failed"
# Health check the DOWNLOADED binary before it replaces anything.
VER_OUT="$("$TMP/$ASSET" --version 2>/dev/null)" || fail "downloaded binary failed to run (--version)"
info "verified: $VER_OUT"

# --- install (idempotent; user data never deleted) --------------------------
for d in bin config data memory plugins cache logs updates backups; do
  mkdir -p "$ROOT/$d" || fail "cannot create $ROOT/$d"
done
DEST="$ROOT/bin/remy"
if [ -f "$DEST" ]; then
  STAMP="$(date +%s)"
  cp "$DEST" "$ROOT/backups/remy-$STAMP" || fail "cannot back up current binary"
  info "backed up previous binary to backups/remy-$STAMP"
fi
cp "$TMP/$ASSET" "$DEST" || fail "cannot install to $DEST"
chmod +x "$DEST" || fail "chmod failed"
trap - EXIT INT TERM
rm -rf "$TMP"
# Post-install health check; restore backup on failure.
if ! "$DEST" --version >/dev/null 2>&1; then
  if ls "$ROOT/backups"/remy-* >/dev/null 2>&1; then
    NEWEST="$(ls -t "$ROOT/backups"/remy-* | head -n1)"
    cp "$NEWEST" "$DEST"
    fail "installed binary failed its health check; restored $NEWEST"
  fi
  fail "installed binary failed its health check"
fi

# --- manifest ----------------------------------------------------------------
SHORT_SHA="$(printf '%s' "$COMMIT" | cut -c1-40)"
MANIFEST_TMP="$ROOT/.manifest-tmp"
cat > "$MANIFEST_TMP" <<EOF
{
  "layout_version": 1,
  "version": "$LABEL",
  "channel": "$CHANNEL",
  "tag": "$TAG",
  "commit": "$SHORT_SHA",
  "os": "$OS_ID",
  "arch": "$ARCH_ID",
  "target": "$TARGET",
  "installed_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "installer": "$INSTALLER_ID"
}
EOF
mv "$MANIFEST_TMP" "$ROOT/manifest.json"

# --- PATH --------------------------------------------------------------------
if [ "$NO_PATH" = 0 ]; then
  LINE="export PATH=\"$ROOT/bin:\$PATH\""
  for rc in "$HOME/.profile" "$HOME/.bashrc"; do
    [ -f "$rc" ] || [ "$rc" = "$HOME/.profile" ] || continue
    if ! grep -qF "$ROOT/bin" "$rc" 2>/dev/null; then
      printf '\n# remy installer: keep remy on PATH (safe to remove)\n%s\n' "$LINE" >> "$rc" \
        && info "added PATH entry to $rc"
    fi
  done
  case "${SHELL:-}" in
    *zsh*) for rc in "$HOME/.zshrc" "$HOME/.zprofile"; do
      if ! grep -qF "$ROOT/bin" "$rc" 2>/dev/null; then
        printf '\n# remy installer: keep remy on PATH (safe to remove)\n%s\n' "$LINE" >> "$rc" \
          && info "added PATH entry to $rc"
      fi
    done;;
  esac
else
  info "skipped PATH integration (--no-path); run with an absolute path: $DEST"
fi

info "installed $($DEST --version) to $DEST"
info "next: restart your terminal (for PATH), then run: remy setup"
