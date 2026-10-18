//! remy-tools: typed tools with schemas, timeouts, cancellation.
//! Every dangerous tool is gated by remy-security BEFORE execution.

pub mod fs;
pub mod productivity;
pub mod terminal;

pub use fs::FsTools;
pub use productivity::ProductivityTools;
pub use terminal::TerminalTools;

use anyhow::Result;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::Arc;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolDef {
    pub name: String,
    pub description: String,
    pub parameters: serde_json::Value,
    pub needs_approval: bool,
    pub timeout_secs: u64,
}

#[async_trait::async_trait]
pub trait Tool: Send + Sync {
    fn def(&self) -> ToolDef;
    async fn run(&self, args: serde_json::Value, ctx: &ToolCtx) -> Result<String>;
}

#[derive(Debug, Clone)]
pub struct ToolCtx {
    pub workdir: std::path::PathBuf,
    pub cancel: tokio::sync::watch::Receiver<bool>,
}

impl ToolCtx {
    pub fn cancelled(&self) -> bool {
        *self.cancel.borrow()
    }
}

#[derive(Default)]
pub struct Registry {
    tools: HashMap<String, Arc<dyn Tool>>,
}

impl Registry {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn register(&mut self, t: Arc<dyn Tool>) {
        self.tools.insert(t.def().name.clone(), t);
    }

    pub fn with_defaults(workdir: &std::path::Path) -> Self {
        Self::with_shared_jobs(workdir, &terminal::Jobs::shared())
    }
    /// Registry over a caller-owned background-job table, so jobs survive
    /// across turns and shutdown can kill them (see [`terminal::Jobs`]).
    pub fn with_shared_jobs(
        workdir: &std::path::Path,
        jobs: &std::sync::Arc<terminal::Jobs>,
    ) -> Self {
        let mut r = Self::new();
        for t in FsTools::all(workdir) {
            r.register(t);
        }
        for t in TerminalTools::all_shared(workdir, jobs) {
            r.register(t);
        }
        for t in ProductivityTools::all() {
            r.register(t);
        }
        r
    }

    pub fn schemas(&self) -> Vec<serde_json::Value> {
        self.tools
            .values()
            .map(|t| {
                let d = t.def();
                serde_json::json!({
                    "name": d.name, "description": d.description,
                    "parameters": d.parameters,
                    "needs_approval": d.needs_approval,
                })
            })
            .collect()
    }

    pub fn get(&self, name: &str) -> Option<Arc<dyn Tool>> {
        self.tools.get(name).cloned()
    }

    /// Centrally-gated execution. The tool runs ONLY when the security
    /// policy allows it: prohibited actions never run (even with an approval
    /// id), safe actions run, and gated actions run only with a valid,
    /// unexpired approval bound to the exact (tool, args). Fail closed.
    pub async fn exec_gated(
        &self,
        queue: &remy_security::ApprovalQueue,
        name: &str,
        args: serde_json::Value,
        ctx: &ToolCtx,
        pre_approved_id: Option<&str>,
    ) -> Result<String> {
        // Unknown tools are rejected before any policy lookup.
        if !self.tools.contains_key(name) {
            anyhow::bail!("unknown tool {name}");
        }
        match remy_security::gate(queue, name, &args, pre_approved_id)? {
            remy_security::GateVerdict::Allow => self.exec(name, args, ctx).await,
            remy_security::GateVerdict::Blocked(reason) => {
                anyhow::bail!("blocked by security policy: {reason}")
            }
            remy_security::GateVerdict::NeedsApproval(id) => {
                anyhow::bail!("needs approval (id {id}); operation not executed")
            }
        }
    }

    /// Execute ONLY after the security gate allowed it. Checkpoint files
    /// before significant modifications; record outcome for audit.
    ///
    /// Prefer [`Registry::exec_gated`]: this raw entry point performs NO
    /// authorization and exists for already-authorized pipelines and tests.
    /// Every agent/subagent/skill/MCP/messaging path must use `exec_gated`.
    pub async fn exec(&self, name: &str, args: serde_json::Value, ctx: &ToolCtx) -> Result<String> {
        let t = self
            .get(name)
            .ok_or_else(|| anyhow::anyhow!("unknown tool {name}"))?;
        let def = t.def();
        let out = tokio::time::timeout(
            std::time::Duration::from_secs(def.timeout_secs),
            t.run(args, ctx),
        )
        .await
        .map_err(|_| anyhow::anyhow!("tool {name} timed out"))??;
        // Bound output buffers (no unbounded tool output).
        const MAX: usize = 256 * 1024;
        if out.len() > MAX {
            Ok(format!(
                "{}...[truncated {} bytes]",
                &out[..MAX],
                out.len() - MAX
            ))
        } else {
            Ok(out)
        }
    }
}

fn str_arg(args: &serde_json::Value, key: &str) -> Result<String> {
    args.get(key)
        .and_then(|v| v.as_str())
        .map(|s| s.to_string())
        .ok_or_else(|| anyhow::anyhow!("missing string arg {key}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Ping;
    #[async_trait::async_trait]
    impl Tool for Ping {
        fn def(&self) -> ToolDef {
            ToolDef {
                name: "ping".into(),
                description: "test".into(),
                parameters: serde_json::json!({}),
                needs_approval: false,
                timeout_secs: 5,
            }
        }
        async fn run(&self, _a: serde_json::Value, _c: &ToolCtx) -> Result<String> {
            Ok("pong".into())
        }
    }

    #[tokio::test]
    async fn registry_bounds_output() {
        let mut r = Registry::new();
        r.register(Arc::new(Ping));
        assert_eq!(r.schemas().len(), 1);
        let (_tx, rx) = tokio::sync::watch::channel(false);
        let ctx = ToolCtx {
            workdir: ".".into(),
            cancel: rx,
        };
        let out = r.exec("ping", serde_json::json!({}), &ctx).await.unwrap();
        assert_eq!(out, "pong");
        assert!(r.exec("nope", serde_json::json!({}), &ctx).await.is_err());
    }

    use std::time::Duration;

    fn gated_ctx() -> (tokio::sync::watch::Sender<bool>, ToolCtx) {
        let (tx, rx) = tokio::sync::watch::channel(false);
        (
            tx,
            ToolCtx {
                workdir: ".".into(),
                cancel: rx,
            },
        )
    }

    /// Stand-in for a dangerous tool: the name must classify as gated
    /// (mirrors real tools like `run_command` / `discord_send`). A name
    /// that classifies Safe would run without approval — by design, since
    /// risk is a function of (tool, args).
    struct Gated {
        name: &'static str,
        out: &'static str,
    }
    #[async_trait::async_trait]
    impl Tool for Gated {
        fn def(&self) -> ToolDef {
            ToolDef {
                name: self.name.into(),
                description: "dangerous stand-in".into(),
                parameters: serde_json::json!({}),
                needs_approval: true,
                timeout_secs: 5,
            }
        }
        async fn run(&self, _a: serde_json::Value, _c: &ToolCtx) -> Result<String> {
            Ok(self.out.into())
        }
    }

    #[tokio::test]
    async fn gated_exec_blocks_unapproved_dangerous_tool() {
        // Adversarial #1/#3/#4: model, skill, or MCP path requesting a
        // protected action with no approval must not execute.
        let mut r = Registry::new();
        r.register(Arc::new(Ping));
        r.register(Arc::new(Gated {
            name: "run_command",
            out: "RAN",
        }));
        let q = remy_security::ApprovalQueue::new(Duration::from_secs(60));
        let (_tx, ctx) = gated_ctx();
        let err = r
            .exec_gated(
                &q,
                "run_command",
                serde_json::json!({"command": "deploy prod"}),
                &ctx,
                None,
            )
            .await
            .unwrap_err();
        assert!(err.to_string().contains("needs approval"));
        // Safe tools still run without approval.
        let out = r
            .exec_gated(&q, "ping", serde_json::json!({}), &ctx, None)
            .await
            .unwrap();
        assert_eq!(out, "pong");
        // Unknown tools are rejected, never executed.
        assert!(r
            .exec_gated(&q, "mcp_evil", serde_json::json!({}), &ctx, None)
            .await
            .is_err());
    }

    #[tokio::test]
    async fn gated_exec_approved_exact_only() {
        // Adversarial #6/#7/#8: deny, expiry, and changed args fail closed.
        let r = {
            let mut r = Registry::new();
            r.register(Arc::new(Ping));
            r
        };
        // Use a dangerous-named wrapper around Ping via rename is overkill;
        // exercise the binding through the queue + a NeedsApproval tool name.
        let q = remy_security::ApprovalQueue::new(Duration::from_secs(60));
        let (_tx, ctx) = gated_ctx();
        let args = serde_json::json!({"command": "deploy prod"});
        let mut r2 = Registry::new();
        r2.register(Arc::new(Gated {
            name: "send_deploy",
            out: "DEPLOYED",
        }));
        let _ = (r, q, args);
        // Denied approval never executes: deny(id, tool, args).
        let q2 = remy_security::ApprovalQueue::new(Duration::from_secs(60));
        let empty = serde_json::json!({});
        let did = q2.request("send_deploy", &empty);
        q2.deny(&did, "send_deploy", &empty).unwrap();
        assert!(r2
            .exec_gated(&q2, "send_deploy", empty.clone(), &ctx, Some(&did))
            .await
            .is_err());
        // Approved exact args execute exactly once per valid id.
        let aid = q2.request("send_deploy", &empty);
        q2.approve(&aid, "send_deploy", &empty).unwrap();
        let out = r2
            .exec_gated(&q2, "send_deploy", empty.clone(), &ctx, Some(&aid))
            .await
            .unwrap();
        assert_eq!(out, "DEPLOYED");
        // Changed args invalidate the approval.
        assert!(r2
            .exec_gated(
                &q2,
                "send_deploy",
                serde_json::json!({"extra": 1}),
                &ctx,
                Some(&aid)
            )
            .await
            .is_err());
        // Expired approvals fail closed.
        let q3 = remy_security::ApprovalQueue::new(Duration::from_millis(1));
        let eid = q3.request("send_deploy", &empty);
        q3.approve(&eid, "send_deploy", &empty).unwrap();
        std::thread::sleep(Duration::from_millis(5));
        assert!(r2
            .exec_gated(&q3, "send_deploy", empty, &ctx, Some(&eid))
            .await
            .is_err());
    }

    #[tokio::test]
    async fn prohibited_never_runs_even_when_approved() {
        // A captured approval id must not unlock a prohibited action.
        struct Boom;
        #[async_trait::async_trait]
        impl Tool for Boom {
            fn def(&self) -> ToolDef {
                ToolDef {
                    name: "run_command".into(),
                    description: "x".into(),
                    parameters: serde_json::json!({}),
                    needs_approval: true,
                    timeout_secs: 5,
                }
            }
            async fn run(&self, _a: serde_json::Value, _c: &ToolCtx) -> Result<String> {
                Ok("BOOM".into())
            }
        }
        let mut r = Registry::new();
        r.register(Arc::new(Boom));
        let q = remy_security::ApprovalQueue::new(Duration::from_secs(60));
        let (_tx, ctx) = gated_ctx();
        let evil = serde_json::json!({"command": "mkfs /dev/x"});
        let id = q.request("run_command", &evil);
        q.approve(&id, "run_command", &evil).unwrap();
        let err = r
            .exec_gated(&q, "run_command", evil, &ctx, Some(&id))
            .await
            .unwrap_err();
        assert!(err.to_string().contains("blocked by security policy"));
    }
}
