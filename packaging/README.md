# Packaging Remy

## Native install (Linux/macOS)
```sh
cargo build --release
install -m755 target/release/remy ~/.local/bin/remy
remy setup
```

## Debian-style layout
- binary: `/usr/local/bin/remy`
- config: `~/.config/remy/config.toml`
- data: `~/.local/share/remy/remy.sqlite3`
- vault: `~/Documents/Remy Vault/`

## GUI display build
`remy-gui` ships the full state machine headless-tested. To enable the Iced
renderer, add `iced = "0.13"` to `crates/remy-gui/Cargo.toml` and implement
`run_display(GuiState)` on top of `update()` (message flow already models
every widget action). See `docs/architecture.md`.
