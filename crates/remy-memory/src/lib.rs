//! remy-memory: Obsidian-first memory. Vault is the source of truth;
//! SQLite FTS is an index, rebuildable at any time. Atomic safe writes,
//! learning loop (auto/review/manual), and consolidation with rollback.

pub mod graph;
pub mod vault;

pub use graph::{GraphIndex, NoteMeta};
pub use vault::{ensure_default_vault, Vault};

use anyhow::Result;
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

/// Parse YAML frontmatter (title/aliases/tags) without extra deps.
#[derive(Debug, Clone, Default)]
pub struct Frontmatter {
    pub title: Option<String>,
    pub aliases: Vec<String>,
    pub tags: Vec<String>,
}

pub fn parse_frontmatter(text: &str) -> (Frontmatter, &str) {
    let mut fm = Frontmatter::default();
    let rest = text.strip_prefix("---").and_then(|t| {
        let end = t.find("\n---")?;
        let (head, tail) = t.split_at(end);
        for line in head.lines() {
            let l = line.trim();
            if let Some(v) = l.strip_prefix("title:") {
                fm.title = Some(v.trim().trim_matches('"').to_string());
            } else if let Some(v) = l.strip_prefix("- ") {
                // inside aliases:/tags: list — handled loosely below
                let _ = v;
            }
        }
        // crude list extraction for aliases/tags sections
        let mut section = "";
        for line in head.lines() {
            let l = line.trim();
            if l.starts_with("aliases:") {
                section = "aliases";
                continue;
            }
            if l.starts_with("tags:") {
                section = "tags";
                continue;
            }
            if let Some(v) = l.strip_prefix("- ") {
                let v = v
                    .trim()
                    .trim_matches('"')
                    .trim_start_matches('-')
                    .trim()
                    .to_string();
                // strip leading tag dash noise
                let v = v.trim().to_string();
                if section == "aliases" {
                    fm.aliases.push(v);
                } else if section == "tags" {
                    fm.tags.push(v.trim_start_matches('#').to_string());
                }
            } else if l.contains(':') && !l.starts_with('-') {
                // inline tags: [a, b]
                if section == "tags" && l.contains('[') {
                    for t in l.split(['[', ']', ',']) {
                        let t = t.trim().trim_matches('"').trim_start_matches('#').trim();
                        if !t.is_empty() && t != "tags:" {
                            fm.tags.push(t.to_string());
                        }
                    }
                    section = "";
                } else if !l.starts_with("title") {
                    section = "";
                }
            }
        }
        Some(
            tail.trim_start_matches('\n')
                .trim_start_matches("---")
                .trim_start(),
        )
    });
    match rest {
        Some(r) => (fm, r),
        None => (Frontmatter::default(), text),
    }
}

pub fn wikilinks(text: &str) -> Vec<String> {
    let re = Regex::new(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]").unwrap();
    re.captures_iter(text)
        .map(|c| c[1].trim().to_string())
        .collect()
}

pub fn note_title(path: &Path, body: &str) -> String {
    let (fm, rest) = parse_frontmatter(body);
    if let Some(t) = fm.title {
        if !t.is_empty() {
            return t;
        }
    }
    for line in rest.lines() {
        let l = line.trim();
        if let Some(h) = l.strip_prefix("# ") {
            return h.trim().to_string();
        }
    }
    path.file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("Untitled")
        .replace(['-', '_'], " ")
}

/// Safe atomic write: read existing, apply smallest change, write temp +
/// rename, verify, checkpoint. Never overwrites a whole note to append a fact.
pub fn safe_append_note(path: &Path, section: &str, bullet: &str) -> Result<bool> {
    let existing = std::fs::read_to_string(path).unwrap_or_default();
    if existing.contains(bullet) {
        return Ok(false);
    } // idempotent, no dup
    let mut out = existing.clone();
    if out.is_empty() {
        out = format!(
            "# {}\n\n## {}\n\n- {}\n",
            note_title(path, ""),
            section,
            bullet
        );
    } else if let Some(pos) = out.find(&format!("## {section}")) {
        let insert_at = out[pos..]
            .find('\n')
            .map(|i| pos + i + 1)
            .unwrap_or(out.len());
        out.insert_str(insert_at, &format!("- {}\n", bullet));
    } else {
        if !out.ends_with('\n') {
            out.push('\n');
        }
        out.push_str(&format!("\n## {section}\n\n- {}\n", bullet));
    }
    // recovery checkpoint
    let bak = path.with_extension("md.bak");
    if !existing.is_empty() {
        std::fs::write(&bak, &existing)?;
    }
    let tmp = path.with_extension("md.tmp");
    std::fs::write(&tmp, &out)?;
    let verify = std::fs::read_to_string(&tmp)?;
    if !verify.contains(bullet) {
        anyhow::bail!("verify failed after write");
    }
    std::fs::rename(&tmp, path)?;
    Ok(true)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LearnMode {
    Automatic,
    Review,
    Manual,
}

/// Decide whether a candidate fact may be auto-persisted.
pub fn learn_allowed(mode: &LearnMode, fact: &str, verified: bool) -> bool {
    match mode {
        LearnMode::Manual => false,
        LearnMode::Review => false, // always propose, never auto-write
        LearnMode::Automatic => {
            if !verified {
                return false;
            }
            let low = fact.to_lowercase();
            // never auto-persist secrets or uncertain personal conclusions
            for deny in [
                "password",
                "secret",
                "api_key",
                "api-key",
                "token",
                "ssn",
                "credit card",
            ] {
                if low.contains(deny) {
                    return false;
                }
            }
            true
        }
    }
}

/// Consolidation proposal: canonical note + link updates, sources preserved.
#[derive(Debug, Clone)]
pub struct Consolidation {
    pub canonical_path: PathBuf,
    pub merged_from: Vec<PathBuf>,
    pub preview: String,
}

pub fn propose_merge(
    paths: &[PathBuf],
    bodies: &HashMap<PathBuf, String>,
) -> Option<Consolidation> {
    if paths.len() < 2 {
        return None;
    }
    // Only propose when bodies share significant heading overlap; else keep both + flag.
    let mut word_sets: Vec<HashSet<String>> = Vec::new();
    for p in paths {
        let b = bodies.get(p)?;
        let set: HashSet<String> = b
            .split_whitespace()
            .take(200)
            .map(|w| w.to_lowercase())
            .collect();
        word_sets.push(set);
    }
    let inter: usize = word_sets[0].intersection(&word_sets[1]).count();
    if inter < 5 {
        return None;
    } // uncertain: preserve both, flag conflict
    let preview = format!(
        "Merge {} notes into {} ({} shared terms). Sources preserved; links updated.",
        paths.len(),
        paths[0].display(),
        inter
    );
    Some(Consolidation {
        canonical_path: paths[0].clone(),
        merged_from: paths[1..].to_vec(),
        preview,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn parses_links_and_title() {
        let md = "---\ntitle: Example\ntags:\n  - project\n---\n# Ignored\nSee [[Rust]] and [[Remy Memory|memory]].\n";
        let (fm, rest) = parse_frontmatter(md);
        assert_eq!(fm.title.as_deref(), Some("Example"));
        assert!(fm.tags.contains(&"project".to_string()));
        assert_eq!(note_title(Path::new("x.md"), md), "Example");
        let links = wikilinks(rest);
        assert!(links.contains(&"Rust".to_string()));
    }
    #[test]
    fn append_is_idempotent_and_atomic() {
        let d = std::env::temp_dir().join(format!("remy-mem-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&d).unwrap();
        let p = d.join("Note.md");
        assert!(safe_append_note(&p, "Facts", "Rust core").unwrap());
        assert!(!safe_append_note(&p, "Facts", "Rust core").unwrap());
        let body = std::fs::read_to_string(&p).unwrap();
        assert_eq!(body.matches("Rust core").count(), 1);
    }
    #[test]
    fn auto_learn_blocks_secrets_and_guesses() {
        assert!(!learn_allowed(&LearnMode::Automatic, "api_key=xyz", true));
        assert!(!learn_allowed(
            &LearnMode::Automatic,
            "user likes tea",
            false
        ));
        assert!(learn_allowed(
            &LearnMode::Automatic,
            "project uses Rust",
            true
        ));
        assert!(!learn_allowed(
            &LearnMode::Manual,
            "project uses Rust",
            true
        ));
    }
    #[test]
    fn uncertain_merge_returns_none() {
        let a = PathBuf::from("a.md");
        let b = PathBuf::from("b.md");
        let mut m = HashMap::new();
        m.insert(a.clone(), "apples orchard fruit harvest".into());
        m.insert(b.clone(), "quantum kubik zyx wq".into());
        assert!(propose_merge(&[a, b], &m).is_none());
    }
}
