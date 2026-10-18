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

#[derive(Debug, Default)]
struct Jobs {
    inner: Mutex<HashMap<String, Job>>,
}

pub struct TerminalTools {
    wd: PathBuf,
    jobs: Arc<Jobs>,
}

impl TerminalTools {
    pub fn all(workdir: &std::path::Path) -> Vec<Arc<dyn Tool>> {
        let shared = Arc::new(Self {
            wd: workdir.to_path_buf(),
            jobs: Arc::new(Jobs::default()),
        });
        vec![
            Arc::new(RunCmd {
                wd: shared.wd.clone(),
                jobs: shared.jobs.clone(),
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
}
