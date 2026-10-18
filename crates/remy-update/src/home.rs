//! Self-contained installation home (`~/remy`) for Remy.
//!
//! Layout (created idempotently; user data is never deleted by install,
//! update, repair, or rollback):
//!
//! ```text
//! remy/
//! ├── bin/             # remy executable (the only thing updates replace)
//! ├── config/          # config.toml (persistent user data)
//! ├── data/            # remy.sqlite3, update-status.json (persistent)
//! ├── memory/          # reserved for separately-stored memory (persistent)
//! ├── plugins/         # installed plugins (persistent)
//! ├── cache/           # rebuildable cache (safe to delete)
//! ├── logs/            # application and update logs
//! ├── updates/         # temporary update staging (safe to delete)
//! ├── backups/         # prior binaries for `remy update rollback`
//! └── manifest.json    # version, channel, platform, install metadata
//! ```
//!
//! Detection (no behavior change for existing users): a running binary is
//! in "home mode" only when `REMY_HOME` is set to a directory containing
//! `manifest.json`, or when the binary itself lives in `<root>/bin` with
//! `<root>/manifest.json` present. Otherwise the legacy paths
//! (`~/.config/remy`, `~/.local/share/remy`) keep working untouched.

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};

pub const MANIFEST_NAME: &str = "manifest.json";
pub const LAYOUT_VERSION: u32 = 1;
/// How many replaced binaries to retain for rollback.
pub const KEEP_BACKUPS: usize = 3;

/// Where the installation lives and what was installed.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct InstallManifest {
    pub layout_version: u32,
    pub version: String,
    pub channel: String,
    /// Stable: release tag (`v0.1.0`). Nightly: `"nightly"`.
    #[serde(default)]
    pub tag: Option<String>,
    /// Full commit SHA the binary was built from (`"unknown"` when unset).
    #[serde(default)]
    pub commit: String,
    pub os: String,
    pub arch: String,
    /// `{arch}-{os}` in [`crate::current_target`] vocabulary.
    pub target: String,
    pub installed_at: String,
    /// Human-readable installer identity, e.g. `"install.sh 1.0"`.
    #[serde(default)]
    pub installer: String,
}

/// Constructor parameters for [`InstallManifest::new`] (grouped so the
/// constructor stays a single argument).
#[derive(Debug, Clone)]
pub struct ManifestNew {
    pub version: String,
    pub channel: String,
    pub tag: Option<String>,
    pub commit: String,
    pub os: String,
    pub arch: String,
    pub target: String,
    pub installer: String,
}

impl InstallManifest {
    pub fn new(f: ManifestNew) -> Self {
        Self {
            layout_version: LAYOUT_VERSION,
            version: f.version,
            channel: f.channel,
            tag: f.tag,
            commit: f.commit,
            os: f.os,
            arch: f.arch,
            target: f.target,
            installed_at: install_timestamp(),
            installer: f.installer,
        }
    }

    pub fn read(root: &std::path::Path) -> Result<Self> {
        let text = std::fs::read_to_string(root.join(MANIFEST_NAME))
            .with_context(|| format!("read {}", root.join(MANIFEST_NAME).display()))?;
        let m: Self = serde_json::from_str(&text).context("parse manifest.json")?;
        if m.layout_version != LAYOUT_VERSION {
            anyhow::bail!(
                "unsupported manifest layout {} (this remy reads {})",
                m.layout_version,
                LAYOUT_VERSION
            );
        }
        Ok(m)
    }

    pub fn write(&self, root: &std::path::Path) -> Result<()> {
        let path = root.join(MANIFEST_NAME);
        let tmp = root.join(format!(
            ".manifest-{}.tmp",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_millis()
        ));
        std::fs::write(&tmp, serde_json::to_string_pretty(self)?)?;
        std::fs::rename(&tmp, &path).context("commit manifest.json")?;
        Ok(())
    }
}

/// Seconds-since-epoch install record (`installed_at`). Kept as a plain
/// string (chrono is not a dependency of remy-update).
fn install_timestamp() -> String {
    use std::time::UNIX_EPOCH;
    let secs = std::time::SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    format!("{secs}")
}

/// Map `(os, arch)` to the `{arch}-{os}` asset vocabulary used by
/// [`crate::current_target`] and the release workflows.
///
/// Accepted inputs are the values `uname -s`/`uname -m` (and their
/// PowerShell equivalents) produce. Windows ARM64 has no published
/// assets yet: it fails with an actionable error instead of fetching
/// the wrong binary.
pub fn map_target(os: &str, arch: &str) -> Result<String> {
    let os = os.trim().to_ascii_lowercase();
    let os = match os.as_str() {
        "linux" => "linux",
        "darwin" | "macos" | "mac" => "macos",
        "windows" | "mingw64_nt-10.0" | "msys_nt-10.0" | "cygwin_nt-10.0" => "windows",
        other => anyhow::bail!(
            "unsupported OS {other:?}; supported: linux, macos, windows (see docs/install.md)"
        ),
    };
    let arch = arch.trim().to_ascii_lowercase();
    let arch = match arch.as_str() {
        "x86_64" | "x64" | "amd64" => "x86_64",
        "aarch64" | "arm64" => "aarch64",
        other => {
            anyhow::bail!("unsupported CPU architecture {other:?}; supported: x86_64, aarch64")
        }
    };
    if os == "windows" && arch == "aarch64" {
        anyhow::bail!(
            "windows ARM64 has no published remy assets yet (see docs/install.md); refusing instead of installing the x86_64 binary"
        );
    }
    Ok(format!("{arch}-{os}"))
}

/// Current user's home directory via platform conventions (`HOME` on
/// Unix, `USERPROFILE` on Windows). Never guesses usernames or drives.
pub fn user_home() -> Result<std::path::PathBuf> {
    let home = std::env::var("HOME")
        .or_else(|_| std::env::var("USERPROFILE"))
        .context("neither HOME nor USERPROFILE is set; cannot locate the user home")?;
    Ok(std::path::PathBuf::from(home))
}

/// Default installation root: `<home>/remy`.
pub fn default_root() -> Result<std::path::PathBuf> {
    Ok(user_home()?.join("remy"))
}

/// If `exe` looks like `<root>/bin/remy[.exe]` and `<root>/manifest.json`
/// exists, return `<root>`. Pure filesystem check, no env involved.
pub fn find_home_for_exe(exe: &std::path::Path) -> Option<std::path::PathBuf> {
    let bin = exe.parent()?;
    if bin.file_name()?.to_str()? != "bin" {
        return None;
    }
    let root = bin.parent()?;
    if root.join(MANIFEST_NAME).is_file() {
        Some(root.to_path_buf())
    } else {
        None
    }
}

/// Resolve the installation home, if any (in order):
///
/// 1. `REMY_HOME` when it contains `manifest.json` (explicit override,
///    also used by tests and troubleshooting);
/// 2. the running binary's own `<root>` (self-contained install);
/// 3. the default `<home>/remy` when it contains `manifest.json`.
///
/// Otherwise `None` (legacy `~/.config` / `~/.local/share` mode).
pub fn resolve_home() -> Option<std::path::PathBuf> {
    if let Ok(h) = std::env::var("REMY_HOME") {
        let p = std::path::PathBuf::from(h);
        if p.join(MANIFEST_NAME).is_file() {
            return Some(p);
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(root) = find_home_for_exe(&exe) {
            return Some(root);
        }
    }
    if let Ok(def) = default_root() {
        if def.join(MANIFEST_NAME).is_file() {
            return Some(def);
        }
    }
    None
}

/// All paths of one installation root.
#[derive(Debug, Clone)]
pub struct HomeLayout {
    pub root: std::path::PathBuf,
    pub bin: std::path::PathBuf,
    pub config: std::path::PathBuf,
    pub data: std::path::PathBuf,
    pub memory: std::path::PathBuf,
    pub plugins: std::path::PathBuf,
    pub cache: std::path::PathBuf,
    pub logs: std::path::PathBuf,
    pub updates: std::path::PathBuf,
    pub backups: std::path::PathBuf,
}

impl HomeLayout {
    pub fn new(root: &std::path::Path) -> Self {
        Self {
            root: root.to_path_buf(),
            bin: root.join("bin"),
            config: root.join("config"),
            data: root.join("data"),
            memory: root.join("memory"),
            plugins: root.join("plugins"),
            cache: root.join("cache"),
            logs: root.join("logs"),
            updates: root.join("updates"),
            backups: root.join("backups"),
        }
    }

    /// Create every directory. Idempotent: existing files are never
    /// modified or deleted, so rerunning install/repair is always safe.
    pub fn ensure(&self) -> Result<()> {
        for d in [
            &self.root,
            &self.bin,
            &self.config,
            &self.data,
            &self.memory,
            &self.plugins,
            &self.cache,
            &self.logs,
            &self.updates,
            &self.backups,
        ] {
            std::fs::create_dir_all(d).with_context(|| format!("create {}", d.display()))?;
        }
        Ok(())
    }

    pub fn exe_name() -> &'static str {
        if cfg!(windows) {
            "remy.exe"
        } else {
            "remy"
        }
    }

    pub fn dest_exe(&self) -> std::path::PathBuf {
        self.bin.join(Self::exe_name())
    }

    pub fn config_file(&self) -> std::path::PathBuf {
        self.config.join("config.toml")
    }
}

/// Shell line that puts `bin` on PATH (POSIX shells).
pub fn posix_path_export(bin: &std::path::Path) -> String {
    format!("export PATH=\"{}:$PATH\"", bin.display())
}

/// Insert the PATH export into shell rc content. Idempotent: an existing
/// entry for the same `bin` (export or plain `PATH=` mention) is left
/// alone, everything else is preserved byte-for-byte.
pub fn upsert_path_export(rc_content: &str, bin: &std::path::Path) -> String {
    let needle: String = bin.to_string_lossy().into_owned();
    if rc_content.lines().any(|l| l.contains(&needle)) {
        return rc_content.to_string();
    }
    let mut out = rc_content.to_string();
    if !out.is_empty() && !out.ends_with('\n') {
        out.push('\n');
    }
    out.push_str("# remy installer: keep remy on PATH (safe to remove)\n");
    out.push_str(&posix_path_export(bin));
    out.push('\n');
    out
}

/// Sorted backup binaries (`remy-<millis>` or `remy-<millis>.exe`) in `dir`.
pub fn list_backups(dir: &std::path::Path) -> Vec<std::path::PathBuf> {
    let mut v: Vec<std::path::PathBuf> = std::fs::read_dir(dir)
        .map(|rd| {
            rd.filter_map(|e| e.ok())
                .map(|e| e.path())
                .filter(|p| {
                    p.is_file()
                        && p.file_name()
                            .and_then(|n| n.to_str())
                            .map(|n| n.starts_with("remy-"))
                            .unwrap_or(false)
                })
                .collect()
        })
        .unwrap_or_default();
    v.sort();
    v
}

/// Delete all but the newest `keep` backups. Never touches anything that
/// is not a `remy-*` backup file.
pub fn prune_backups(dir: &std::path::Path, keep: usize) -> Result<usize> {
    let all = list_backups(dir);
    let drop = all.len().saturating_sub(keep);
    for p in all.into_iter().take(drop) {
        std::fs::remove_file(&p).with_context(|| format!("prune {}", p.display()))?;
    }
    Ok(drop)
}

/// Replace `dest` with `staged`, keeping a timestamped copy of the old
/// binary in `backups_dir` (created when missing; pruned to
/// [`KEEP_BACKUPS`]).
///
/// Windows cannot overwrite a running executable, but it CAN rename it —
/// so on Windows the old binary is renamed aside first, then the staged
/// file is renamed into place. On Unix the old binary is copied aside and
/// the staged file is renamed over the destination (atomic on one fs).
pub fn replace_binary(
    dest: &std::path::Path,
    staged: &std::path::Path,
    backups_dir: &std::path::Path,
) -> Result<std::path::PathBuf> {
    std::fs::create_dir_all(backups_dir)
        .with_context(|| format!("create {}", backups_dir.display()))?;
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_millis();
    let suffix = dest
        .extension()
        .and_then(|e| e.to_str())
        .map(|e| format!(".{e}"))
        .unwrap_or_default();
    let backup = backups_dir.join(format!("remy-{stamp}{suffix}"));
    let had_previous = dest.exists();
    if had_previous {
        if cfg!(windows) {
            // Rename-away is permitted for a running image on Windows;
            // overwriting or deleting it is not.
            std::fs::rename(dest, &backup)
                .with_context(|| format!("move aside {}", dest.display()))?;
        } else {
            std::fs::copy(dest, &backup).context("back up current binary")?;
            std::fs::rename(staged, dest).with_context(|| format!("replace {}", dest.display()))?;
            let _ = prune_backups(backups_dir, KEEP_BACKUPS);
            return Ok(backup);
        }
    }
    match std::fs::rename(staged, dest) {
        Ok(()) => {}
        Err(e) => {
            // Nothing was replaced: try to put the old binary back on
            // Windows, then report without touching anything else.
            if cfg!(windows) && had_previous && !dest.exists() {
                let _ = std::fs::rename(&backup, dest);
            }
            let _ = std::fs::remove_file(staged);
            anyhow::bail!("cannot replace {} ({e}); no files changed", dest.display());
        }
    }
    let _ = prune_backups(backups_dir, KEEP_BACKUPS);
    Ok(backup)
}

/// Restore the newest backup over `dest` after verifying it executes
/// (`--version` exits 0). The pre-rollback binary is itself backed up
/// first, so rollback is reversible. Returns the restored version line.
pub fn rollback_binary(dest: &std::path::Path, backups_dir: &std::path::Path) -> Result<String> {
    let all = list_backups(backups_dir);
    let newest = all
        .last()
        .ok_or_else(|| {
            anyhow::anyhow!(
                "no backups in {}; nothing to roll back to",
                backups_dir.display()
            )
        })?
        .clone();
    let out = std::process::Command::new(&newest)
        .arg("--version")
        .output()
        .with_context(|| format!("health-check {}", newest.display()))?;
    if !out.status.success() {
        anyhow::bail!(
            "backup {} failed its health check; refusing rollback",
            newest.display()
        );
    }
    let version_line = String::from_utf8_lossy(&out.stdout).trim().to_string();
    // Preserve the current binary as a backup before overwriting it.
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_millis();
    let suffix = dest
        .extension()
        .and_then(|e| e.to_str())
        .map(|e| format!(".{e}"))
        .unwrap_or_default();
    let aside = backups_dir.join(format!("remy-pre-rollback-{stamp}{suffix}"));
    if dest.exists() {
        if cfg!(windows) {
            std::fs::rename(dest, &aside)?;
        } else {
            std::fs::copy(dest, &aside)?;
        }
    }
    // Copy (not move) the backup into place so the backup set survives.
    std::fs::copy(&newest, dest).context("restore backup")?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(dest, std::fs::Permissions::from_mode(0o755)).ok();
    }
    let out = std::process::Command::new(dest)
        .arg("--version")
        .output()
        .context("health-check restored binary")?;
    if !out.status.success() {
        anyhow::bail!("restored binary failed its health check");
    }
    Ok(version_line)
}

#[cfg(test)]
mod home_tests {
    use super::*;

    fn tmp_root(name: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!(
            "remy-home-{name}-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn target_mapping_covers_supported_platforms() {
        assert_eq!(map_target("Linux", "x86_64").unwrap(), "x86_64-linux");
        assert_eq!(map_target("linux", "aarch64").unwrap(), "aarch64-linux");
        assert_eq!(map_target("Darwin", "arm64").unwrap(), "aarch64-macos");
        assert_eq!(map_target("Darwin", "x86_64").unwrap(), "x86_64-macos");
        assert_eq!(map_target("Windows", "x86_64").unwrap(), "x86_64-windows");
        assert_eq!(map_target("windows", "AMD64").unwrap(), "x86_64-windows");
        // Wrong-platform installs fail instead of fetching the wrong asset.
        assert!(map_target("windows", "arm64").is_err());
        assert!(map_target("freebsd", "x86_64").is_err());
        assert!(map_target("linux", "riscv64").is_err());
    }

    #[test]
    fn manifest_roundtrips_and_rejects_unknown_layout() {
        let root = tmp_root("manifest");
        let m = InstallManifest::new(ManifestNew {
            version: "0.1.0".into(),
            channel: "stable".into(),
            tag: Some("v0.1.0".into()),
            commit: "abc123".into(),
            os: "linux".into(),
            arch: "x86_64".into(),
            target: "x86_64-linux".into(),
            installer: "install.sh test".into(),
        });
        m.write(&root).unwrap();
        let back = InstallManifest::read(&root).unwrap();
        assert_eq!(back, m);
        // Foreign layout versions fail loudly, never load half-wrong.
        let bad = InstallManifest {
            layout_version: 999,
            ..m
        };
        bad.write(&root).unwrap();
        assert!(InstallManifest::read(&root).is_err());
    }

    #[test]
    fn layout_ensure_is_idempotent_and_preserves_user_data() {
        let root = tmp_root("layout");
        let layout = HomeLayout::new(&root);
        layout.ensure().unwrap();
        std::fs::write(layout.config.join("config.toml"), "KEEPME").unwrap();
        layout.ensure().unwrap();
        assert_eq!(
            std::fs::read_to_string(layout.config.join("config.toml")).unwrap(),
            "KEEPME"
        );
        for d in [&layout.bin, &layout.data, &layout.backups, &layout.updates] {
            assert!(d.is_dir(), "missing {}", d.display());
        }
    }

    #[test]
    fn exe_detection_requires_bin_dir_and_manifest() {
        let root = tmp_root("detect");
        let layout = HomeLayout::new(&root);
        layout.ensure().unwrap();
        let exe = layout.dest_exe();
        // No manifest yet: not a home install.
        assert_eq!(find_home_for_exe(&exe), None);
        InstallManifest::new(ManifestNew {
            version: "0.1.0".into(),
            channel: "stable".into(),
            tag: None,
            commit: "unknown".into(),
            os: "linux".into(),
            arch: "x86_64".into(),
            target: "x86_64-linux".into(),
            installer: "test".into(),
        })
        .write(&root)
        .unwrap();
        assert_eq!(find_home_for_exe(&exe), Some(root.clone()));
        // A binary elsewhere with the same name is not a home install.
        assert_eq!(find_home_for_exe(&root.join("remy")), None);
    }

    #[test]
    fn path_export_upsert_never_duplicates() {
        let bin = std::path::Path::new("/home/u/remy/bin");
        let first = upsert_path_export("", bin);
        assert!(first.contains("/home/u/remy/bin"));
        // Second run: byte-identical, no duplicate.
        assert_eq!(upsert_path_export(&first, bin), first);
        // Unrelated rc content is preserved.
        let rc = "export EDITOR=vim\n";
        let out = upsert_path_export(rc, bin);
        assert!(out.starts_with(rc));
        assert_eq!(out.matches("/home/u/remy/bin").count(), 1);
    }

    #[test]
    fn backups_prune_keeps_newest_and_ignores_other_files() {
        let dir = tmp_root("prune");
        std::fs::write(dir.join("notes.txt"), "user file").unwrap();
        for i in 0..5 {
            std::fs::write(dir.join(format!("remy-{i}")), "bin").unwrap();
        }
        let dropped = prune_backups(&dir, 3).unwrap();
        assert_eq!(dropped, 2);
        assert_eq!(list_backups(&dir).len(), 3);
        assert!(dir.join("notes.txt").is_file(), "user file must survive");
    }

    #[test]
    fn replace_and_rollback_roundtrip_with_fake_binaries() {
        let dir = tmp_root("rb");
        let dest = dir.join("remy");
        let backups = dir.join("backups");
        let staged = dir.join("staged");
        std::fs::write(&dest, "#!/bin/sh\necho \"remy 0.1.0\"\n").unwrap();
        std::fs::write(&staged, "#!/bin/sh\necho \"remy 0.2.0\"\n").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            for p in [&dest, &staged] {
                std::fs::set_permissions(p, std::fs::Permissions::from_mode(0o755)).unwrap();
            }
        }
        replace_binary(&dest, &staged, &backups).unwrap();
        let out = std::process::Command::new(&dest)
            .arg("--version")
            .output()
            .unwrap();
        assert!(String::from_utf8_lossy(&out.stdout).contains("0.2.0"));
        let line = rollback_binary(&dest, &backups).unwrap();
        assert!(line.contains("0.1.0"), "got: {line}");
        let out = std::process::Command::new(&dest)
            .arg("--version")
            .output()
            .unwrap();
        assert!(String::from_utf8_lossy(&out.stdout).contains("0.1.0"));
        // Rollback is reversible: the 0.2.0 binary was preserved aside.
        assert!(list_backups(&backups).len() >= 2);
    }

    #[test]
    fn rollback_with_no_backups_fails_cleanly() {
        let dir = tmp_root("rbn");
        let err = rollback_binary(&dir.join("remy"), &dir.join("backups")).unwrap_err();
        assert!(err.to_string().contains("no backups"), "got: {err:#}");
    }
}
