//! Connected Markdown knowledge graph: incremental indexing, FTS, backlinks.

use crate::{note_title, parse_frontmatter, wikilinks};
use anyhow::Result;
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct NoteMeta {
    pub path: PathBuf,
    pub title: String,
    pub aliases: Vec<String>,
    pub tags: Vec<String>,
    pub outgoing: Vec<String>,
    pub mtime: std::time::SystemTime,
    pub hash: u64,
}

fn hash_body(b: &str) -> u64 {
    use std::collections::hash_map::DefaultHasher;
    use std::hash::{Hash, Hasher};
    let mut h = DefaultHasher::new();
    b.hash(&mut h);
    h.finish()
}

#[derive(Debug, Default)]
pub struct GraphIndex {
    pub notes: HashMap<PathBuf, NoteMeta>,
    title_map: HashMap<String, PathBuf>,
}

impl GraphIndex {
    /// Incremental: only re-reads changed files (mtime+hash).
    pub fn index_vault(&mut self, root: &Path, fts: &dyn Fn(&str, &str, &str)) -> Result<usize> {
        let mut scanned = 0;
        for entry in walkdir::WalkDir::new(root)
            .into_iter()
            .filter_map(|e| e.ok())
        {
            let p = entry.path();
            if !p.is_file() || p.extension().and_then(|e| e.to_str()) != Some("md") {
                continue;
            }
            if p.extension().and_then(|e| e.to_str()) == Some("bak") {
                continue;
            }
            let meta = entry.metadata()?;
            let mtime = meta.modified().unwrap_or(std::time::UNIX_EPOCH);
            if let Some(n) = self.notes.get(p) {
                if n.mtime == mtime {
                    continue;
                } // unchanged
            }
            let body = std::fs::read_to_string(p)?;
            let hash = hash_body(&body);
            if let Some(n) = self.notes.get(p) {
                if n.hash == hash {
                    continue;
                }
            }
            let (fm, _) = parse_frontmatter(&body);
            let meta = NoteMeta {
                path: p.to_path_buf(),
                title: note_title(p, &body),
                aliases: fm.aliases.clone(),
                tags: fm.tags.clone(),
                outgoing: wikilinks(&body),
                mtime,
                hash,
            };
            fts(&p.to_string_lossy(), &meta.title, &body);
            self.title_map.insert(meta.title.clone(), p.to_path_buf());
            for a in &meta.aliases {
                self.title_map.insert(a.clone(), p.to_path_buf());
            }
            self.notes.insert(p.to_path_buf(), meta);
            scanned += 1;
        }
        Ok(scanned)
    }

    pub fn backlinks(&self, title: &str) -> Vec<PathBuf> {
        self.notes
            .values()
            .filter(|n| n.outgoing.iter().any(|o| o == title))
            .map(|n| n.path.clone())
            .collect()
    }

    /// Notes nobody links to and which link nowhere.
    pub fn orphans(&self) -> Vec<PathBuf> {
        let linked: HashSet<&str> = self
            .notes
            .values()
            .flat_map(|n| n.outgoing.iter().map(|s| s.as_str()))
            .collect();
        self.notes
            .values()
            .filter(|n| {
                !linked.contains(n.title.as_str())
                    && self.backlinks(&n.title).is_empty()
                    && n.outgoing.is_empty()
            })
            .map(|n| n.path.clone())
            .collect()
    }

    pub fn resolve(&self, name: &str) -> Option<&PathBuf> {
        self.title_map.get(name)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn graph_links_and_backlinks() {
        let d = std::env::temp_dir().join(format!("remy-graph-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&d).unwrap();
        std::fs::write(d.join("A.md"), "# A\nSee [[B]].\n").unwrap();
        std::fs::write(d.join("B.md"), "# B\nHello.\n").unwrap();
        let mut g = GraphIndex::default();
        g.index_vault(&d, &|_, _, _| {}).unwrap();
        assert_eq!(g.backlinks("B").len(), 1);
        assert!(g.resolve("A").is_some());
    }
}
