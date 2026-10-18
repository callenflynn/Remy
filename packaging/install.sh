#!/bin/sh
# Remy installer: builds release and installs to ~/.local/bin.
set -eu
cd "$(dirname "$0")/.."
cargo build --release
mkdir -p "$HOME/.local/bin"
install -m755 target/release/remy "$HOME/.local/bin/remy"
echo "installed to $HOME/.local/bin/remy -- run: remy setup"
