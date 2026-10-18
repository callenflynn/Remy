//! Vault selection, creation, migration. Existing vaults are preserved.

use anyhow::{Context, Result};
use std::path::{Path, PathBuf};

pub const DEFAULT_VAULT_FOLDERS: &[&str] = &[
    "Remy",
    "Knowledge/Concepts",
    "Knowledge/People",
    "Knowledge/References",
    "Knowledge/Topics",
    "Projects",
    "Lists",
    "Journal",
    "Sessions",
    "Skills",
    "Reviews/Daily",
    "Reviews/Weekly",
    "Reviews/Monthly",
    "Inbox",
    "Archive",
    "Templates",
];

#[derive(Debug, Clone)]
pub struct Vault {
    pub root: PathBuf,
}

impl Vault {
    pub fn open(root: &Path) -> Result<Self> {
        if !root.exists() {
            anyhow::bail!("vault path does not exist: {}", root.display());
        }
        if !root.is_dir() {
            anyhow::bail!("vault path is not a directory: {}", root.display());
        }
        // writability probe (create + remove temp file)
        let probe = root.join(".remy-write-probe");
        std::fs::write(&probe, "ok").context("vault directory is not writable")?;
        std::fs::remove_file(&probe).ok();
        Ok(Self {
            root: root.to_path_buf(),
        })
    }

    /// Create default structure. Never duplicates existing folders; never
    /// overwrites existing notes.
    pub fn init_default(root: &Path) -> Result<Self> {
        std::fs::create_dir_all(root)?;
        for f in DEFAULT_VAULT_FOLDERS {
            std::fs::create_dir_all(root.join(f))?;
        }
        let seeds: &[(&str, &str)] = &[
            ("README.md", "# Remy Vault\n\nPersonal knowledge. Obsidian is the editor; Remy indexes and links.\n"),
            ("Remy/About.md", "# About Remy\n\nDurable instructions and working context live here.\n"),
            ("Remy/Preferences.md", "# Preferences\n\nStable user preferences.\n"),
            ("Remy/Working-Context.md", "# Working Context\n\nCurrent focus.\n"),
            ("Remy/Memory-Index.md", "# Memory Index\n\nIndex of durable knowledge.\n"),
            ("Remy/Learning-Log.md", "# Learning Log\n\nVerified learnings with dates.\n"),
            ("Remy/Maintenance.md", "# Maintenance\n\nVault health notes.\n"),
            ("Lists/Tasks.md", "# Tasks\n\n- [ ] Welcome task\n"),
            ("Lists/Ideas.md", "# Ideas\n\n"),
            ("Lists/Reading-List.md", "# Reading List\n\n"),
            ("Templates/Knowledge.md", "---\ntitle: \"\"\ntags:\n  - knowledge\n---\n\n# Title\n\n## Summary\n\n## Related\n\n"),
            ("Templates/Project.md", "---\ntitle: \"\"\ntags:\n  - project\n---\n\n# Project\n\n## Overview\n\n## Decisions\n\n## Tasks\n\n"),
            ("Templates/Daily-Note.md", "# {{date}}\n\n## Captures\n\n## Tasks\n\n"),
            ("Templates/Review.md", "# Review {{date}}\n\n## Accomplished\n\n## Stalled\n\n## Next\n\n"),
        ];
        for (rel, body) in seeds {
            let p = root.join(rel);
            if !p.exists() {
                std::fs::write(&p, body)?;
            }
        }
        Self::open(root)
    }

    /// Safe migration: point config at new root, rebuild index; old vault untouched.
    pub fn migrate(&self, new_root: &Path) -> Result<Self> {
        if new_root.exists() && new_root.read_dir()?.next().is_some() {
            anyhow::bail!("migration target is not empty: {}", new_root.display());
        }
        std::fs::create_dir_all(new_root)?;
        // copy notes (vaults are small; full copy is safest)
        for entry in walkdir::WalkDir::new(&self.root)
            .into_iter()
            .filter_map(|e| e.ok())
        {
            let src = entry.path();
            if src.is_file() {
                let rel = src.strip_prefix(&self.root)?;
                let dst = new_root.join(rel);
                if let Some(p) = dst.parent() {
                    std::fs::create_dir_all(p)?;
                }
                std::fs::copy(src, &dst)?;
            }
        }
        Self::open(new_root)
    }
}

/// Resolve the default vault dir: ~/Documents/Remy Vault (platform-aware).
pub fn default_vault_path() -> PathBuf {
    let home = std::env::var("HOME")
        .or_else(|_| std::env::var("USERPROFILE"))
        .unwrap_or_else(|_| ".".into());
    PathBuf::from(home).join("Documents").join("Remy Vault")
}

pub fn ensure_default_vault(custom: Option<&Path>) -> Result<Vault> {
    let path = custom
        .map(|p| p.to_path_buf())
        .unwrap_or_else(default_vault_path);
    if path.exists() {
        Vault::open(&path)
    } else {
        Vault::init_default(&path)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn init_is_idempotent_and_preserves() {
        let d = std::env::temp_dir().join(format!("remy-vault-{}", uuid::Uuid::new_v4()));
        Vault::init_default(&d).unwrap();
        std::fs::write(d.join("Lists/Tasks.md"), "KEEPME").unwrap();
        Vault::init_default(&d).unwrap();
        assert_eq!(
            std::fs::read_to_string(d.join("Lists/Tasks.md")).unwrap(),
            "KEEPME"
        );
    }
    #[test]
    fn missing_path_errors() {
        assert!(Vault::open(Path::new("/definitely/not/here/remy-vault")).is_err());
    }
}
