//! Filesystem tools: list/read/search/create/edit/patch/diff/move/metadata/git/rollback.

use super::{str_arg, Tool, ToolCtx, ToolDef};
use anyhow::{Context, Result};
use std::path::PathBuf;
use std::sync::Arc;

fn resolve(workdir: &std::path::Path, p: &str) -> Result<PathBuf> {
    let p = workdir.join(p);
    let canon_wd = workdir
        .canonicalize()
        .unwrap_or_else(|_| workdir.to_path_buf());
    let canon = if p.exists() {
        // Canonicalizing the full path resolves symlinked components.
        p.canonicalize().unwrap_or(p)
    } else {
        // Canonicalize the nearest existing ancestor so a symlinked parent
        // directory (workdir/link -> /etc) cannot smuggle writes outside.
        let mut ancestor = p.as_path();
        let mut tail: Vec<std::ffi::OsString> = Vec::new();
        while !ancestor.exists() {
            match ancestor.file_name() {
                Some(name) => tail.push(name.to_os_string()),
                None => break,
            }
            match ancestor.parent() {
                Some(par) => ancestor = par,
                None => break,
            }
        }
        let mut out = ancestor
            .canonicalize()
            .unwrap_or_else(|_| ancestor.to_path_buf());
        for comp in tail.iter().rev() {
            out.push(comp);
        }
        // Normalize any `..` the caller embedded in the tail.
        let mut norm = PathBuf::new();
        for comp in out.components() {
            use std::path::Component::*;
            match comp {
                CurDir => {}
                ParentDir => {
                    norm.pop();
                }
                c => norm.push(c),
            }
        }
        norm
    };
    if !canon.starts_with(&canon_wd) {
        anyhow::bail!("path escapes workdir");
    }
    Ok(canon)
}

pub struct FsTools;

impl FsTools {
    pub fn all(workdir: &std::path::Path) -> Vec<Arc<dyn Tool>> {
        let wd = workdir.to_path_buf();
        vec![
            Arc::new(ListFiles { wd: wd.clone() }),
            Arc::new(ReadFile { wd: wd.clone() }),
            Arc::new(SearchFiles { wd: wd.clone() }),
            Arc::new(SearchContents { wd: wd.clone() }),
            Arc::new(CreateFile { wd: wd.clone() }),
            Arc::new(EditFile { wd: wd.clone() }),
            Arc::new(PatchFile { wd: wd.clone() }),
            Arc::new(DiffFiles { wd: wd.clone() }),
            Arc::new(MoveFile { wd: wd.clone() }),
            Arc::new(DeleteFile { wd: wd.clone() }),
            Arc::new(FileMeta { wd: wd.clone() }),
            Arc::new(GitStatus { wd: wd.clone() }),
            Arc::new(GitDiff { wd: wd.clone() }),
        ]
    }

    /// Checkpoint a file before modification; returns checkpoint path.
    pub fn checkpoint(path: &std::path::Path) -> Result<PathBuf> {
        let cp = path.with_extension("remy-ckpt");
        if path.exists() {
            std::fs::copy(path, &cp)?;
        }
        Ok(cp)
    }

    pub fn rollback(path: &std::path::Path) -> Result<()> {
        let cp = path.with_extension("remy-ckpt");
        if !cp.exists() {
            anyhow::bail!("no checkpoint for {}", path.display());
        }
        std::fs::copy(&cp, path)?;
        Ok(())
    }
}

struct ListFiles {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for ListFiles {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "list_files".into(),
            description: "List files in a directory".into(),
            parameters: serde_json::json!({"type":"object","properties":{"dir":{"type":"string"}}}),
            needs_approval: false,
            timeout_secs: 30,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let dir = args.get("dir").and_then(|v| v.as_str()).unwrap_or(".");
        let base = resolve(&self.wd, dir)?;
        let mut out = Vec::new();
        for e in walkdir::WalkDir::new(&base)
            .max_depth(2)
            .into_iter()
            .filter_map(|e| e.ok())
        {
            out.push(e.path().display().to_string());
            if out.len() > 500 {
                break;
            }
        }
        Ok(out.join("\n"))
    }
}

struct ReadFile {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for ReadFile {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "read_file".into(),
            description: "Read a file".into(),
            parameters: serde_json::json!({"type":"object","required":["path"],"properties":{"path":{"type":"string"}}}),
            needs_approval: false,
            timeout_secs: 30,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let p = resolve(&self.wd, &str_arg(&args, "path")?)?;
        Ok(std::fs::read_to_string(&p).with_context(|| format!("read {}", p.display()))?)
    }
}

struct SearchFiles {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for SearchFiles {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "search_files".into(),
            description: "Search filenames by substring".into(),
            parameters: serde_json::json!({"type":"object","required":["query"],"properties":{"query":{"type":"string"}}}),
            needs_approval: false,
            timeout_secs: 30,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let q = str_arg(&args, "query")?;
        let mut out = Vec::new();
        for e in walkdir::WalkDir::new(&self.wd)
            .into_iter()
            .filter_map(|e| e.ok())
        {
            if e.path().to_string_lossy().contains(&q) {
                out.push(e.path().display().to_string());
            }
            if out.len() > 200 {
                break;
            }
        }
        Ok(out.join("\n"))
    }
}

struct SearchContents {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for SearchContents {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "search_contents".into(),
            description: "Search file contents by substring".into(),
            parameters: serde_json::json!({"type":"object","required":["query"],"properties":{"query":{"type":"string"}}}),
            needs_approval: false,
            timeout_secs: 60,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let q = str_arg(&args, "query")?;
        let mut out = Vec::new();
        for e in walkdir::WalkDir::new(&self.wd)
            .into_iter()
            .filter_map(|e| e.ok())
        {
            let p = e.path();
            if !p.is_file() {
                continue;
            }
            if let Ok(body) = std::fs::read_to_string(p) {
                for (i, line) in body.lines().enumerate() {
                    if line.contains(&q) {
                        out.push(format!("{}:{}: {}", p.display(), i + 1, line.trim()));
                    }
                    if out.len() > 200 {
                        break;
                    }
                }
            }
            if out.len() > 200 {
                break;
            }
        }
        Ok(out.join("\n"))
    }
}

struct CreateFile {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for CreateFile {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "create_file".into(),
            description: "Create a file (fails if exists)".into(),
            parameters: serde_json::json!({"type":"object","required":["path","content"],"properties":{"path":{"type":"string"},"content":{"type":"string"}}}),
            needs_approval: false,
            timeout_secs: 30,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let p = resolve(&self.wd, &str_arg(&args, "path")?)?;
        if p.exists() {
            anyhow::bail!("exists: {}", p.display());
        }
        if let Some(par) = p.parent() {
            std::fs::create_dir_all(par)?;
        }
        std::fs::write(&p, str_arg(&args, "content")?)?;
        Ok(format!("created {}", p.display()))
    }
}

struct EditFile {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for EditFile {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "edit_file".into(),
            description: "Replace exact substring in a file (with checkpoint)".into(),
            parameters: serde_json::json!({"type":"object","required":["path","old","new"],"properties":{"path":{"type":"string"},"old":{"type":"string"},"new":{"type":"string"}}}),
            needs_approval: true,
            timeout_secs: 30,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let p = resolve(&self.wd, &str_arg(&args, "path")?)?;
        let body = std::fs::read_to_string(&p)?;
        let old = str_arg(&args, "old")?;
        let new = str_arg(&args, "new")?;
        if !body.contains(&old) {
            anyhow::bail!("old string not found");
        }
        FsTools::checkpoint(&p)?;
        std::fs::write(&p, body.replacen(&old, &new, 1))?;
        Ok(format!("edited {}", p.display()))
    }
}

struct PatchFile {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for PatchFile {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "patch_file".into(),
            description: "Apply line-based patch: replaces line range start..end with text".into(),
            parameters: serde_json::json!({"type":"object","required":["path","start","end","text"],"properties":{"path":{"type":"string"},"start":{"type":"integer"},"end":{"type":"integer"},"text":{"type":"string"}}}),
            needs_approval: true,
            timeout_secs: 30,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let p = resolve(&self.wd, &str_arg(&args, "path")?)?;
        let body = std::fs::read_to_string(&p)?;
        let start = args.get("start").and_then(|v| v.as_u64()).unwrap_or(1) as usize;
        let end = args.get("end").and_then(|v| v.as_u64()).unwrap_or(1) as usize;
        let text = str_arg(&args, "text")?;
        let mut lines: Vec<&str> = body.lines().collect();
        if start < 1 || end < start || end > lines.len() + 1 {
            anyhow::bail!("bad range");
        }
        FsTools::checkpoint(&p)?;
        lines.splice(
            start - 1..end.min(lines.len()),
            text.lines().collect::<Vec<_>>(),
        );
        std::fs::write(&p, lines.join("\n"))?;
        Ok(format!("patched {}", p.display()))
    }
}

struct DiffFiles {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for DiffFiles {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "diff_files".into(),
            description: "Compare two files line by line".into(),
            parameters: serde_json::json!({"type":"object","required":["a","b"],"properties":{"a":{"type":"string"},"b":{"type":"string"}}}),
            needs_approval: false,
            timeout_secs: 30,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let a = std::fs::read_to_string(resolve(&self.wd, &str_arg(&args, "a")?)?)?;
        let b = std::fs::read_to_string(resolve(&self.wd, &str_arg(&args, "b")?)?)?;
        let mut out = Vec::new();
        for d in diff::lines(&a, &b) {
            use diff::Result::*;
            match d {
                Left(l) => out.push(format!("- {l}")),
                Right(r) => out.push(format!("+ {r}")),
                Both => {}
            }
            if out.len() > 300 {
                break;
            }
        }
        if out.is_empty() {
            Ok("identical".into())
        } else {
            Ok(out.join("\n"))
        }
    }
}

// Minimal inline line-diff to avoid another dependency.
mod diff {
    pub enum Result<'a> {
        Left(&'a str),
        Right(&'a str),
        Both,
    }
    pub fn lines<'a>(a: &'a str, b: &'a str) -> Vec<Result<'a>> {
        let al: Vec<&str> = a.lines().collect();
        let bl: Vec<&str> = b.lines().collect();
        let mut out = Vec::new();
        let mut i = 0;
        let mut j = 0;
        while i < al.len() || j < bl.len() {
            match (al.get(i), bl.get(j)) {
                (Some(x), Some(y)) if x == y => {
                    out.push(Result::Both);
                    i += 1;
                    j += 1;
                }
                (Some(x), _) => {
                    out.push(Result::Left(x));
                    i += 1;
                }
                (None, Some(y)) => {
                    out.push(Result::Right(y));
                    j += 1;
                }
                (None, None) => break,
            }
        }
        out
    }
}

struct MoveFile {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for MoveFile {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "move_file".into(),
            description: "Rename/move a file".into(),
            parameters: serde_json::json!({"type":"object","required":["from","to"],"properties":{"from":{"type":"string"},"to":{"type":"string"}}}),
            needs_approval: true,
            timeout_secs: 30,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let from = resolve(&self.wd, &str_arg(&args, "from")?)?;
        let to = resolve(&self.wd, &str_arg(&args, "to")?)?;
        if let Some(par) = to.parent() {
            std::fs::create_dir_all(par)?;
        }
        std::fs::rename(&from, &to)?;
        Ok(format!("moved to {}", to.display()))
    }
}

struct DeleteFile {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for DeleteFile {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "file_delete".into(),
            description: "Delete a file (requires approval; checkpoint kept)".into(),
            parameters: serde_json::json!({"type":"object","required":["path"],"properties":{"path":{"type":"string"}}}),
            needs_approval: true,
            timeout_secs: 30,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let p = resolve(&self.wd, &str_arg(&args, "path")?)?;
        FsTools::checkpoint(&p)?;
        std::fs::remove_file(&p)?;
        Ok(format!("deleted {}", p.display()))
    }
}

struct FileMeta {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for FileMeta {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "file_meta".into(),
            description: "Inspect file metadata".into(),
            parameters: serde_json::json!({"type":"object","required":["path"],"properties":{"path":{"type":"string"}}}),
            needs_approval: false,
            timeout_secs: 30,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let p = resolve(&self.wd, &str_arg(&args, "path")?)?;
        let m = std::fs::metadata(&p)?;
        Ok(format!(
            "size={} dir={} readonly={}",
            m.len(),
            m.is_dir(),
            m.permissions().readonly()
        ))
    }
}

struct GitStatus {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for GitStatus {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "git_status".into(),
            description: "Read git status".into(),
            parameters: serde_json::json!({"type":"object","properties":{}}),
            needs_approval: false,
            timeout_secs: 30,
        }
    }
    async fn run(&self, _args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let out = tokio::process::Command::new("git")
            .args(["status", "--short"])
            .current_dir(&self.wd)
            .output()
            .await?;
        Ok(String::from_utf8_lossy(&out.stdout).to_string())
    }
}

struct GitDiff {
    wd: PathBuf,
}
#[async_trait::async_trait]
impl Tool for GitDiff {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "git_diff".into(),
            description: "Read git diff".into(),
            parameters: serde_json::json!({"type":"object","properties":{}}),
            needs_approval: false,
            timeout_secs: 30,
        }
    }
    async fn run(&self, _args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let out = tokio::process::Command::new("git")
            .args(["diff", "--stat"])
            .current_dir(&self.wd)
            .output()
            .await?;
        Ok(String::from_utf8_lossy(&out.stdout).to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ToolCtx;

    fn ctx_for(wd: &std::path::Path) -> (tokio::sync::watch::Sender<bool>, ToolCtx) {
        let (tx, rx) = tokio::sync::watch::channel(false);
        (
            tx,
            ToolCtx {
                workdir: wd.to_path_buf(),
                cancel: rx,
            },
        )
    }

    fn tmp_base(tag: &str) -> std::path::PathBuf {
        std::env::temp_dir().join(format!(
            "remy-fs-{tag}-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ))
    }

    /// Symlinked parent dirs must not smuggle paths outside the workdir:
    /// `workdir/link -> /outside`, then `link/evil` resolves OUTSIDE and is
    /// rejected — both for existing and not-yet-existing targets.
    #[test]
    fn symlink_parent_cannot_escape_workdir() {
        let base = tmp_base("sym");
        let wd = base.join("work");
        let outside = base.join("outside");
        std::fs::create_dir_all(&wd).unwrap();
        std::fs::create_dir_all(&outside).unwrap();
        #[cfg(unix)]
        std::os::unix::fs::symlink(&outside, wd.join("link")).unwrap();
        #[cfg(unix)]
        {
            // Not-yet-existing file through the symlinked dir.
            assert!(resolve(&wd, "link/evil.txt").is_err());
            // Existing file through the symlinked dir.
            std::fs::write(outside.join("real.txt"), "x").unwrap();
            assert!(resolve(&wd, "link/real.txt").is_err());
            // Plain traversal still rejected.
            assert!(resolve(&wd, "../outside/x").is_err());
            // Legit paths still resolve.
            assert!(resolve(&wd, "sub/dir/f.txt").is_ok());
            assert!(resolve(&wd, "ok.txt").is_ok());
        }
    }

    /// End-to-end: create_file through a symlinked dir must fail and must not
    /// write outside the workdir.
    #[tokio::test]
    async fn create_through_symlink_writes_nothing_outside() {
        let base = tmp_base("sym2");
        let wd = base.join("work");
        let outside = base.join("outside");
        std::fs::create_dir_all(&wd).unwrap();
        std::fs::create_dir_all(&outside).unwrap();
        #[cfg(unix)]
        std::os::unix::fs::symlink(&outside, wd.join("link")).unwrap();
        #[cfg(unix)]
        {
            let tools = FsTools::all(&wd);
            let create = tools
                .iter()
                .find(|t| t.def().name == "create_file")
                .unwrap();
            let (_tx, c) = ctx_for(&wd);
            let err = create
                .run(
                    serde_json::json!({"path": "link/evil.txt", "content": "pwn"}),
                    &c,
                )
                .await
                .unwrap_err();
            assert!(err.to_string().contains("escapes workdir"), "got: {err:#}");
            assert!(!outside.join("evil.txt").exists());
            assert!(!outside.join("link").exists());
        }
    }
}
