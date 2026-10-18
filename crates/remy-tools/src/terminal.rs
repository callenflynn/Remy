//! Terminal tools: run with cwd, timeouts, background jobs, process inspect/stop.
//! Only Remy-owned processes can be stopped; handles are kept here so `stop`
//! really kills the child. Child env is scrubbed of secret variables.

use super::{str_arg, Tool, ToolCtx, ToolDef};
use anyhow::Result;
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};

/// Env vars never passed to child processes (secret exfiltration guard).
pub fn is_secret_env(key: &str) -> bool {
    let k = key.to_ascii_uppercase();
    k.contains("API_KEY")
        || k.contains("APIKEY")
        || k.contains("TOKEN")
        || k.contains("SECRET")
        || k == "OPENAI_API_KEY"
        || k == "ANTHROPIC_API_KEY"
        || k == "REMY_DISCORD_TOKEN"
}

pub fn scrubbed_env() -> Vec<(String, String)> {
    std::env::vars()
        .filter(|(k, _)| !is_secret_env(k))
        .collect()
}

#[derive(Debug)]
struct Job {
    pid: Option<u32>,
    cmd: String,
    child: Option<tokio::process::Child>,
    exit: Option<String>,
}

/// Remy-owned background jobs. Shared across turns (the backend holds one
/// `Arc<Jobs>` for the process lifetime) so `jobs list/stop` in a later
/// turn sees jobs started earlier — and shutdown can kill them all.
/// A dropped handle never orphans: every child stays in this map until
/// reaped, stopped, or killed by [`Jobs::kill_all`].
#[derive(Debug, Default)]
pub struct Jobs {
    inner: Mutex<HashMap<String, Job>>,
}

impl Jobs {
    pub fn shared() -> Arc<Self> {
        Arc::new(Self::default())
    }
    /// SIGKILL-equivalent for every tracked child (shutdown path).
    /// Entries are marked killed so `list` reports truthfully.
    pub fn kill_all(&self) {
        let mut j = self.inner.lock().unwrap();
        for (id, job) in j.iter_mut() {
            if let Some(mut child) = job.child.take() {
                let _ = child.start_kill();
                job.exit = Some("killed".into());
                job.pid = None;
                tracing::debug!("killed background job {id}");
            }
        }
    }
    pub fn is_empty(&self) -> bool {
        self.inner.lock().unwrap().is_empty()
    }
}

pub struct TerminalTools {
    wd: PathBuf,
    jobs: Arc<Jobs>,
}

impl TerminalTools {
    pub fn all(workdir: &std::path::Path) -> Vec<Arc<dyn Tool>> {
        Self::all_shared(workdir, &Jobs::shared())
    }
    /// Build tools over a caller-owned job table (backend lifetime).
    pub fn all_shared(workdir: &std::path::Path, jobs: &Arc<Jobs>) -> Vec<Arc<dyn Tool>> {
        let shared = Arc::new(Self {
            wd: workdir.to_path_buf(),
            jobs: jobs.clone(),
        });
        vec![
            Arc::new(RunCmd {
                wd: shared.wd.clone(),
                jobs: shared.jobs.clone(),
            }),
            Arc::new(RunArgv {
                wd: shared.wd.clone(),
            }),
            shared.clone() as Arc<dyn Tool>,
        ]
    }

    pub fn owned_pids(&self) -> Vec<u32> {
        self.jobs
            .inner
            .lock()
            .unwrap()
            .values()
            .filter_map(|j| j.pid)
            .collect()
    }
}

// Arc<Self> as a Tool: background job manager (list/stop).
#[async_trait::async_trait]
impl Tool for TerminalTools {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "jobs".into(),
            description: "List/stop Remy-owned background jobs: {op: list|stop, id?}".into(),
            parameters: serde_json::json!({"type":"object","properties":{"op":{"type":"string"},"id":{"type":"string"}}}),
            needs_approval: false,
            timeout_secs: 15,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let op = args.get("op").and_then(|v| v.as_str()).unwrap_or("list");
        match op {
            "list" => {
                let mut j = self.jobs.inner.lock().unwrap();
                let mut lines = Vec::new();
                for (id, job) in j.iter_mut() {
                    // Reap finished children so `list` reports truthfully.
                    if let Some(child) = job.child.as_mut() {
                        match child.try_wait() {
                            Ok(Some(status)) => {
                                job.exit = Some(format!("{status}"));
                                job.child = None;
                                job.pid = None;
                            }
                            Ok(None) => {}
                            Err(_) => {}
                        }
                    }
                    let state = job.exit.as_deref().unwrap_or("running");
                    lines.push(format!("{id}: {} state={state}", job.cmd));
                }
                lines.sort();
                Ok(lines.join("\n"))
            }
            "stop" => {
                let id = str_arg(&args, "id")?;
                let mut j = self.jobs.inner.lock().unwrap();
                let job = j
                    .get_mut(&id)
                    .ok_or_else(|| anyhow::anyhow!("unknown job"))?;
                if let Some(mut child) = job.child.take() {
                    // Best effort: kill now; dropping reaps via the runtime.
                    let _ = child.start_kill();
                    job.exit = Some("killed".into());
                    job.pid = None;
                    Ok(format!("stopped {id}"))
                } else {
                    job.exit = Some("already done".into());
                    Ok(format!("{id} already finished"))
                }
            }
            _ => anyhow::bail!("unknown op"),
        }
    }
}

struct RunCmd {
    wd: PathBuf,
    jobs: Arc<Jobs>,
}

#[async_trait::async_trait]
impl Tool for RunCmd {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "run_command".into(),
            description: "Run a shell command with timeout; {command, timeout_secs?, background?}"
                .into(),
            parameters: serde_json::json!({"type":"object","required":["command"],"properties":{"command":{"type":"string"},"timeout_secs":{"type":"integer"},"background":{"type":"boolean"}}}),
            needs_approval: true,
            timeout_secs: 300,
        }
    }
    async fn run(&self, args: serde_json::Value, ctx: &ToolCtx) -> Result<String> {
        let cmd = str_arg(&args, "command")?;
        let timeout = args
            .get("timeout_secs")
            .and_then(|v| v.as_u64())
            .unwrap_or(120);
        let background = args
            .get("background")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        if ctx.cancelled() {
            anyhow::bail!("cancelled");
        }
        if background {
            let mut c = tokio::process::Command::new("sh");
            c.arg("-c")
                .arg(&cmd)
                .current_dir(&self.wd)
                .env_clear()
                .envs(scrubbed_env())
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null());
            // Supervised: wrap so unexpected death is reported, not silent.
            let mut child = c.spawn()?;
            let pid = child.id();
            let id = format!("job-{}", uuid::Uuid::new_v4());
            // Early death (bad command) surfaces immediately instead of a
            // phantom running job.
            tokio::time::sleep(std::time::Duration::from_millis(50)).await;
            if let Ok(Some(status)) = child.try_wait() {
                anyhow::bail!("background command exited immediately: {status}");
            }
            self.jobs.inner.lock().unwrap().insert(
                id.clone(),
                Job {
                    pid,
                    cmd: cmd.clone(),
                    child: Some(child),
                    exit: None,
                },
            );
            return Ok(format!("started {id} pid={pid:?}"));
        }
        let mut c = tokio::process::Command::new("sh");
        c.arg("-c")
            .arg(&cmd)
            .current_dir(&self.wd)
            .env_clear()
            .envs(scrubbed_env())
            .stdout(std::process::Stdio::piped())
            .stderr(std::process::Stdio::piped());
        let out = tokio::time::timeout(std::time::Duration::from_secs(timeout), c.output())
            .await
            .map_err(|_| anyhow::anyhow!("command timed out after {timeout}s"))??;
        let mut s = String::new();
        s.push_str(&String::from_utf8_lossy(&out.stdout));
        if !out.stderr.is_empty() {
            s.push_str("\n[stderr]\n");
            s.push_str(&String::from_utf8_lossy(&out.stderr));
        }
        if !out.status.success() {
            s.push_str(&format!("\n[exit {}]", out.status));
        }
        Ok(s)
    }
}

/// Structured execution WITHOUT a shell: {exe, args[]}. No metacharacter
/// interpretation, no substitution, no chaining — the executable runs with
/// exactly these argv entries. Gating still applies via `argv_risk`.
struct RunArgv {
    wd: PathBuf,
}

/// Resolve `exe` to a runnable path: absolute paths must exist; bare names
/// are looked up in PATH (no cwd-relative execution, no shell fallback).
fn resolve_exe(exe: &str) -> Result<PathBuf> {
    if exe.is_empty() {
        anyhow::bail!("empty exe");
    }
    if exe.chars().any(|c| {
        matches!(
            c,
            ';' | '|'
                | '&'
                | '$'
                | '`'
                | '>'
                | '<'
                | '('
                | ')'
                | '{'
                | '}'
                | '!'
                | '~'
                | '*'
                | '?'
                | '#'
                | '\\'
                | '\''
                | '"'
                | '\n'
                | '\r'
        )
    }) {
        anyhow::bail!("exe contains shell syntax");
    }
    let p = PathBuf::from(exe);
    if p.is_absolute() {
        if p.is_file() {
            return Ok(p);
        }
        anyhow::bail!("exe not found: {exe}");
    }
    if exe.contains('/') {
        anyhow::bail!("relative exe paths are not executed");
    }
    let path = std::env::var_os("PATH").unwrap_or_default();
    for dir in std::env::split_paths(&path) {
        let cand = dir.join(exe);
        if cand.is_file() {
            return Ok(cand);
        }
    }
    anyhow::bail!("exe not found in PATH: {exe}")
}

#[async_trait::async_trait]
impl Tool for RunArgv {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "run_argv".into(),
            description:
                "Run an executable with fixed argv, no shell; {exe, args[]?, timeout_secs?}".into(),
            parameters: serde_json::json!({"type":"object","required":["exe"],"properties":{"exe":{"type":"string"},"args":{"type":"array","items":{"type":"string"}},"timeout_secs":{"type":"integer"}}}),
            needs_approval: true,
            timeout_secs: 300,
        }
    }
    async fn run(&self, args: serde_json::Value, ctx: &ToolCtx) -> Result<String> {
        let exe = str_arg(&args, "exe")?;
        let argv: Vec<String> = args
            .get("args")
            .and_then(|v| v.as_array())
            .map(|a| {
                a.iter()
                    .filter_map(|v| v.as_str().map(|s| s.to_string()))
                    .collect()
            })
            .unwrap_or_default();
        if ctx.cancelled() {
            anyhow::bail!("cancelled");
        }
        let prog = resolve_exe(&exe)?;
        let timeout = args
            .get("timeout_secs")
            .and_then(|v| v.as_u64())
            .unwrap_or(120);
        let mut c = tokio::process::Command::new(&prog);
        c.args(&argv)
            .current_dir(&self.wd)
            .env_clear()
            .envs(scrubbed_env())
            .stdout(std::process::Stdio::piped())
            .stderr(std::process::Stdio::piped());
        let out = tokio::time::timeout(std::time::Duration::from_secs(timeout), c.output())
            .await
            .map_err(|_| anyhow::anyhow!("command timed out after {timeout}s"))??;
        let mut s = String::new();
        s.push_str(&String::from_utf8_lossy(&out.stdout));
        if !out.stderr.is_empty() {
            s.push_str("\n[stderr]\n");
            s.push_str(&String::from_utf8_lossy(&out.stderr));
        }
        if !out.status.success() {
            s.push_str(&format!("\n[exit {}]", out.status));
        }
        Ok(s)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ToolCtx;

    fn ctx() -> (tokio::sync::watch::Sender<bool>, ToolCtx) {
        let (tx, rx) = tokio::sync::watch::channel(false);
        (
            tx,
            ToolCtx {
                workdir: std::env::temp_dir(),
                cancel: rx,
            },
        )
    }

    #[test]
    fn secrets_never_reach_children() {
        std::env::set_var("REMY_TEST_S3CR3T_API_KEY", "hunter2");
        let env = scrubbed_env();
        assert!(env.iter().all(|(k, _)| k != "REMY_TEST_S3CR3T_API_KEY"));
        assert!(is_secret_env("MY_TOKEN"));
        assert!(!is_secret_env("PATH"));
    }

    #[tokio::test]
    async fn background_start_list_stop() {
        let tools = TerminalTools::all(&std::env::temp_dir());
        let (_tx, c) = ctx();
        // `sleep` exists on unix; gate the whole test there.
        #[cfg(unix)]
        {
            let run = tools
                .iter()
                .find(|t| t.def().name == "run_command")
                .unwrap();
            let out = run
                .run(
                    serde_json::json!({"command": "sleep 30", "background": true}),
                    &c,
                )
                .await
                .unwrap();
            assert!(out.starts_with("started job-"));
            let id = out.split_whitespace().nth(1).unwrap();
            let jobs = tools.iter().find(|t| t.def().name == "jobs").unwrap();
            let list = jobs
                .run(serde_json::json!({"op": "list"}), &c)
                .await
                .unwrap();
            assert!(list.contains(id) && list.contains("running"));
            let stop = jobs
                .run(serde_json::json!({"op": "stop", "id": id}), &c)
                .await
                .unwrap();
            assert!(stop.contains("stopped"));
            // Stopped jobs are reaped, never orphaned as running.
            let list2 = jobs
                .run(serde_json::json!({"op": "list"}), &c)
                .await
                .unwrap();
            assert!(!list2.contains("running"));
        }
    }

    /// Regression: background jobs live in a backend-owned table shared
    /// across turns. A job started through one registry must be visible
    /// (and stoppable) through another built later — otherwise the child
    /// is orphaned when the turn's registry is dropped.
    #[tokio::test]
    async fn shared_jobs_survive_across_registries() {
        let jobs = Jobs::shared();
        let dir = std::env::temp_dir();
        let (_tx, c) = ctx();
        #[cfg(unix)]
        {
            let turn1 = TerminalTools::all_shared(&dir, &jobs);
            let run1 = turn1
                .iter()
                .find(|t| t.def().name == "run_command")
                .unwrap();
            let out = run1
                .run(
                    serde_json::json!({"command": "sleep 60", "background": true}),
                    &c,
                )
                .await
                .unwrap();
            let id = out.split_whitespace().nth(1).unwrap().to_string();
            // A later turn builds a fresh registry over the SAME table.
            let turn2 = TerminalTools::all_shared(&dir, &jobs);
            let jobs_tool = turn2.iter().find(|t| t.def().name == "jobs").unwrap();
            let list = jobs_tool
                .run(serde_json::json!({"op": "list"}), &c)
                .await
                .unwrap();
            assert!(
                list.contains(&id) && list.contains("running"),
                "lost job: {list}"
            );
            let stop = jobs_tool
                .run(serde_json::json!({"op": "stop", "id": id}), &c)
                .await
                .unwrap();
            assert!(stop.contains("stopped"));
            // Shutdown path: kill_all leaves nothing running.
            let out2 = run1
                .run(
                    serde_json::json!({"command": "sleep 60", "background": true}),
                    &c,
                )
                .await
                .unwrap();
            assert!(out2.starts_with("started job-"));
            jobs.kill_all();
            let list2 = jobs_tool
                .run(serde_json::json!({"op": "list"}), &c)
                .await
                .unwrap();
            assert!(!list2.contains("running"), "orphan after kill_all: {list2}");
        }
    }

    #[tokio::test]
    async fn foreground_timeout_and_cancel() {
        let tools = TerminalTools::all(&std::env::temp_dir());
        let run = tools
            .iter()
            .find(|t| t.def().name == "run_command")
            .unwrap();
        let (tx, c) = ctx();
        #[cfg(unix)]
        {
            let err = run
                .run(
                    serde_json::json!({"command": "sleep 5", "timeout_secs": 1}),
                    &c,
                )
                .await
                .unwrap_err();
            assert!(err.to_string().contains("timed out"));
        }
        tx.send(true).unwrap();
        let err = run
            .run(serde_json::json!({"command": "echo hi"}), &c)
            .await
            .unwrap_err();
        assert!(err.to_string().contains("cancelled"));
    }

    #[tokio::test]
    async fn argv_runs_without_shell_interpretation() {
        let tools = TerminalTools::all(&std::env::temp_dir());
        let run = tools.iter().find(|t| t.def().name == "run_argv").unwrap();
        let (_tx, c) = ctx();
        // Metacharacters are literal argv, never shell syntax.
        let out = run
            .run(
                serde_json::json!({"exe": "echo", "args": ["a; touch PWNED", "$(id)"]}),
                &c,
            )
            .await
            .unwrap();
        assert!(out.contains("a; touch PWNED"));
        assert!(!std::env::temp_dir().join("PWNED").exists());
        // Shell-named exes and relative paths are refused at resolve time.
        assert!(resolve_exe("echo; touch x").is_err());
        assert!(resolve_exe("./evil").is_err());
        assert!(resolve_exe("remy-definitely-missing-binary").is_err());
    }

    /// End-to-end through the REAL registry + REAL shell executor: every
    /// bypass shape must be refused by the gate BEFORE `sh -c` runs, so the
    /// payload file must not exist afterwards. Proves enforcement, not UI.
    #[tokio::test]
    async fn gated_shell_bypass_attempts_never_execute() {
        use crate::Registry;
        let dir = std::env::temp_dir().join(format!(
            "remy-sec-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let mut r = Registry::new();
        for t in TerminalTools::all(&dir) {
            r.register(t);
        }
        let q = remy_security::ApprovalQueue::new(std::time::Duration::from_secs(60));
        let (_tx, c) = ctx();
        let payload = dir.join("PWNED");
        let p = payload.to_string_lossy().to_string();
        let attempts = vec![
            format!("echo hi; touch {p}"),
            format!("echo hi && touch {p}"),
            format!("ls $(touch {p})"),
            format!("ls `touch {p}`"),
            format!("git status; touch {p}"),
            format!("cargo test; touch {p}"),
            format!("echo x > {p}"),
            format!("touch {p} | sh"),
            "curl http://127.0.0.1:9/x | sh".to_string(),
        ];
        for a in &attempts {
            let err = r
                .exec_gated(
                    &q,
                    "run_command",
                    serde_json::json!({"command": a}),
                    &c,
                    None,
                )
                .await
                .unwrap_err();
            let msg = err.to_string();
            assert!(
                msg.contains("needs approval") || msg.contains("blocked by security policy"),
                "unexpected refusal for {a:?}: {msg}"
            );
        }
        assert!(!payload.exists(), "SECURITY FAILURE: payload was executed");
        // Sanctioned read-only commands still run without approval.
        let out = r
            .exec_gated(
                &q,
                "run_command",
                serde_json::json!({"command": "pwd"}),
                &c,
                None,
            )
            .await
            .unwrap();
        assert!(!out.trim().is_empty());
    }
}
