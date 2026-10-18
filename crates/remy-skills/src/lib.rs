//! remy-skills: Agent Skills standard (agentskills.io).
//! Directory with SKILL.md (name/description frontmatter) + resources.
//! Progressive disclosure: catalog (~50 tokens) -> SKILL.md -> resources.
//! Downloaded skills are untrusted: no permissions, filtered tools.

use anyhow::{Context, Result};
use std::collections::HashMap;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct Skill {
    pub name: String,
    pub description: String,
    pub path: PathBuf,
    pub version: u32,
    pub trusted: bool,
}

#[derive(Debug, Default)]
pub struct SkillManager {
    pub skills: HashMap<String, Skill>,
    pub dirs: Vec<PathBuf>,
}

impl SkillManager {
    pub fn new(dirs: Vec<PathBuf>) -> Self {
        Self {
            skills: HashMap::new(),
            dirs,
        }
    }

    /// Discover skills: scan dirs for */SKILL.md, validate frontmatter.
    pub fn discover(&mut self) -> Result<usize> {
        let mut n = 0;
        for dir in self.dirs.clone() {
            if !dir.exists() {
                continue;
            }
            for entry in walkdir::WalkDir::new(&dir)
                .max_depth(2)
                .into_iter()
                .filter_map(|e| e.ok())
            {
                if entry.file_name() != "SKILL.md" {
                    continue;
                }
                if let Ok(s) = load_skill(entry.path()) {
                    self.skills.insert(s.name.clone(), s);
                    n += 1;
                }
            }
        }
        Ok(n)
    }

    /// Lightweight catalog for prompt injection (name + description only).
    pub fn catalog(&self) -> String {
        let mut lines: Vec<String> = self
            .skills
            .values()
            .map(|s| format!("- {}: {}", s.name, s.description))
            .collect();
        lines.sort();
        lines.join("\n")
    }

    /// Activate: load full SKILL.md on demand.
    pub fn activate(&self, name: &str) -> Result<String> {
        let s = self
            .skills
            .get(name)
            .ok_or_else(|| anyhow::anyhow!("unknown skill {name}"))?;
        std::fs::read_to_string(s.path.join("SKILL.md")).context("read SKILL.md")
    }

    /// Create a skill from verified procedure. Keeps previous version.
    pub fn create(
        &mut self,
        name: &str,
        description: &str,
        body: &str,
        root: &Path,
    ) -> Result<Skill> {
        validate_name(name)?;
        let dir = root.join(name);
        std::fs::create_dir_all(dir.join("references"))?;
        let prev = dir.join("SKILL.md");
        if prev.exists() {
            let v = format!("SKILL.md.v{}", chrono::Utc::now().timestamp());
            std::fs::copy(&prev, dir.join(v))?;
        }
        let content = format!("---\nname: {name}\ndescription: {description}\n---\n\n{body}\n");
        std::fs::write(dir.join("SKILL.md"), &content)?;
        let s = Skill {
            name: name.into(),
            description: description.into(),
            path: dir,
            version: 1,
            trusted: true,
        };
        self.skills.insert(name.into(), s.clone());
        Ok(s)
    }
}

pub fn validate_name(name: &str) -> Result<()> {
    if name.is_empty() || name.len() > 64 {
        anyhow::bail!("skill name length");
    }
    if name.starts_with('-') || name.ends_with('-') || name.contains("--") {
        anyhow::bail!("skill name hyphens");
    }
    if !name
        .chars()
        .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
    {
        anyhow::bail!("skill name charset [a-z0-9-]");
    }
    Ok(())
}

pub fn load_skill(skill_md: &Path) -> Result<Skill> {
    let text = std::fs::read_to_string(skill_md)?;
    let head = text
        .strip_prefix("---")
        .and_then(|t| t.split_once("---"))
        .map(|(h, _)| h)
        .unwrap_or("");
    let mut name = String::new();
    let mut description = String::new();
    for line in head.lines() {
        if let Some(v) = line.strip_prefix("name:") {
            name = v.trim().to_string();
        }
        if let Some(v) = line.strip_prefix("description:") {
            description = v.trim().to_string();
        }
    }
    validate_name(&name)?;
    if description.is_empty() || description.len() > 1024 {
        anyhow::bail!("bad description");
    }
    let dir = skill_md
        .parent()
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| PathBuf::from("."));
    if dir.file_name().and_then(|n| n.to_str()) != Some(name.as_str()) {
        anyhow::bail!("skill dir must match name");
    }
    Ok(Skill {
        name,
        description,
        path: dir,
        version: 1,
        trusted: false,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn discover_and_activate() {
        let root = std::env::temp_dir().join(format!("remy-skill-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("pdf-processing")).unwrap();
        std::fs::write(
            root.join("pdf-processing/SKILL.md"),
            "---\nname: pdf-processing\ndescription: Extract PDF text.\n---\n\n# PDF\n",
        )
        .unwrap();
        let mut m = SkillManager::new(vec![root.clone()]);
        assert_eq!(m.discover().unwrap(), 1);
        assert!(m.catalog().contains("pdf-processing"));
        assert!(m.activate("pdf-processing").unwrap().contains("# PDF"));
        assert!(load_skill(&root.join("bad/SKILL.md")).is_err());
    }
    #[test]
    fn rejects_bad_names() {
        assert!(validate_name("Good_Name").is_err());
        assert!(validate_name("-bad").is_err());
        assert!(validate_name("a--b").is_err());
    }
}
