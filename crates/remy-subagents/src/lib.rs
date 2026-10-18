//! remy-subagents: concurrent isolated subagents. Bounded concurrency,
//! depth limit, scoped context, no self-approval. Same providers/memory/
//! compression/security engines as the parent.

use anyhow::Result;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum SubStatus {
    Queued,
    Running,
    Done,
    Failed,
    Cancelled,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Subagent {
    pub id: String,
    pub parent_conversation: String,
    pub task: String,
    pub context: String,
    pub status: SubStatus,
    pub result: String,
    pub depth: u32,
}

#[derive(Debug)]
pub struct Scheduler {
    inner: Mutex<HashMap<String, Subagent>>,
    pub max_concurrency: usize,
    pub max_depth: u32,
    running: Mutex<usize>,
}

impl Scheduler {
    pub fn new(max_concurrency: usize, max_depth: u32) -> Arc<Self> {
        Arc::new(Self {
            inner: Mutex::new(HashMap::new()),
            max_concurrency: max_concurrency.max(1),
            max_depth,
            running: Mutex::new(0),
        })
    }
    /// Spawn: bounded concurrency, depth check, scoped context only
    /// (caller passes limited context — never the full vault dump).
    pub fn spawn(&self, parent: &str, task: &str, context: &str, depth: u32) -> Result<String> {
        if depth > self.max_depth {
            anyhow::bail!("recursion depth {depth} exceeds {}", self.max_depth);
        }
        let mut running = self.running.lock().unwrap();
        if *running >= self.max_concurrency {
            anyhow::bail!("subagent concurrency limit reached");
        }
        *running += 1;
        let a = Subagent {
            id: uuid::Uuid::new_v4().to_string(),
            parent_conversation: parent.into(),
            task: task.into(),
            context: context.chars().take(8000).collect(),
            status: SubStatus::Queued,
            result: String::new(),
            depth,
        };
        let id = a.id.clone();
        self.inner.lock().unwrap().insert(id.clone(), a);
        Ok(id)
    }
    pub fn mark(&self, id: &str, status: SubStatus, result: &str) {
        if let Some(a) = self.inner.lock().unwrap().get_mut(id) {
            let was_active = matches!(a.status, SubStatus::Queued | SubStatus::Running);
            let now_done = matches!(
                status,
                SubStatus::Done | SubStatus::Failed | SubStatus::Cancelled
            );
            a.status = status;
            a.result = result.chars().take(32_768).collect();
            if was_active && now_done {
                let mut running = self.running.lock().unwrap();
                *running = running.saturating_sub(1);
            }
        }
    }
    pub fn get(&self, id: &str) -> Option<Subagent> {
        self.inner.lock().unwrap().get(id).cloned()
    }
    pub fn cancel(&self, id: &str) {
        self.mark(id, SubStatus::Cancelled, "cancelled by parent");
    }
    pub fn list(&self) -> Vec<Subagent> {
        self.inner.lock().unwrap().values().cloned().collect()
    }
}

/// Work a subagent performs. Production workers drive the shared provider
/// + gated-tool pipeline; tests use fakes. The worker NEVER approves its
/// own tool calls — every tool it touches goes through the central gate.
#[async_trait::async_trait]
pub trait Worker: Send + Sync {
    async fn work(&self, task: &str, context: &str) -> anyhow::Result<String>;
}

/// `delegate_task` tool: runs a scoped sub-task to completion and routes
/// the result back to the parent conversation. Concurrency, depth, and
/// context isolation are enforced by [`Scheduler`]; failures, cancellation,
/// and timeouts propagate as tool errors (never silent).
///
/// Args: {task: string, context?: string, parent?: string,
///        timeout_secs?: int, depth?: int}.
/// Result: `subagent <id> done: <result>` (truncated by the registry).
pub struct DelegateTool {
    sched: std::sync::Arc<Scheduler>,
    worker: std::sync::Arc<dyn Worker>,
    default_timeout_secs: u64,
    /// Primary agent's name for subagent identity headers. Never written
    /// here — delegation cannot overwrite the primary's configured name.
    primary_name: String,
}

impl DelegateTool {
    pub fn new(
        sched: std::sync::Arc<Scheduler>,
        worker: std::sync::Arc<dyn Worker>,
        default_timeout_secs: u64,
    ) -> Self {
        Self {
            sched,
            worker,
            default_timeout_secs,
            primary_name: remy_core::identity::default_agent_name(),
        }
    }
    /// Name the primary agent delegates from (usually the configured
    /// `agent_name`). Scoped to this tool; the stored config is untouched.
    pub fn with_primary_name(mut self, name: &str) -> Self {
        self.primary_name = remy_core::identity::effective_name(name);
        self
    }
}

#[async_trait::async_trait]
impl remy_tools::Tool for DelegateTool {
    fn def(&self) -> remy_tools::ToolDef {
        remy_tools::ToolDef {
            name: "delegate_task".into(),
            description: "Delegate a scoped sub-task to an isolated subagent; returns its result"
                .into(),
            parameters: serde_json::json!({"type":"object","required":["task"],"properties":{"task":{"type":"string"},"context":{"type":"string"},"parent":{"type":"string"},"timeout_secs":{"type":"integer"},"depth":{"type":"integer"}}}),
            needs_approval: false,
            timeout_secs: 900,
        }
    }
    async fn run(
        &self,
        args: serde_json::Value,
        ctx: &remy_tools::ToolCtx,
    ) -> anyhow::Result<String> {
        let task = args
            .get("task")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow::anyhow!("missing string arg task"))?
            .to_string();
        if task.trim().is_empty() {
            anyhow::bail!("empty task");
        }
        let context = args
            .get("context")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let parent = args
            .get("parent")
            .and_then(|v| v.as_str())
            .unwrap_or("direct")
            .to_string();
        let depth = args.get("depth").and_then(|v| v.as_u64()).unwrap_or(0) as u32;
        let timeout = args
            .get("timeout_secs")
            .and_then(|v| v.as_u64())
            .unwrap_or(self.default_timeout_secs);
        if ctx.cancelled() {
            anyhow::bail!("cancelled");
        }
        // Slot accounting starts here so concurrency is enforced end to end.
        let id = self
            .sched
            .spawn(&parent, &task, &context, depth)
            .map_err(|e| anyhow::anyhow!("delegation refused: {e:#}"))?;
        self.sched.mark(&id, SubStatus::Running, "");
        // Distinct subagent identity: the worker sees its own label + role
        // and knows the primary's name; it must not claim to be primary.
        let role = args
            .get("role")
            .and_then(|v| v.as_str())
            .unwrap_or("helper");
        let scoped = format!(
            "{}\n\nScoped context:\n{}",
            remy_core::identity::subagent_system_prompt(&self.primary_name, role, &id),
            context
        );
        let res = tokio::time::timeout(
            std::time::Duration::from_secs(timeout.max(1)),
            self.worker.work(&task, &scoped),
        )
        .await;
        match res {
            Ok(Ok(out)) => {
                self.sched.mark(&id, SubStatus::Done, &out);
                Ok(format!("subagent {id} done: {out}"))
            }
            Ok(Err(e)) => {
                // Failure propagates to the parent AND is recorded.
                self.sched.mark(&id, SubStatus::Failed, &format!("{e:#}"));
                anyhow::bail!("subagent {id} failed: {e:#}")
            }
            Err(_) => {
                self.sched.mark(&id, SubStatus::Failed, "timeout");
                self.sched.cancel(&id);
                anyhow::bail!("subagent {id} timed out after {timeout}s")
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use remy_tools::Tool as _;
    #[test]
    fn bounds_and_depth() {
        let s = Scheduler::new(1, 1);
        let a = s.spawn("p", "t1", "ctx", 0).unwrap();
        assert!(s.spawn("p", "t2", "ctx", 0).is_err()); // concurrency
        s.mark(&a, SubStatus::Done, "ok");
        assert!(s.spawn("p", "t3", "ctx", 0).is_ok());
        assert!(s.spawn("p", "deep", "ctx", 5).is_err()); // depth
        s.cancel(&a);
        assert_eq!(s.get(&a).unwrap().status, SubStatus::Cancelled);
    }

    struct MockWorker {
        out: String,
        fail: bool,
    }
    #[async_trait::async_trait]
    impl Worker for MockWorker {
        async fn work(&self, task: &str, _ctx: &str) -> anyhow::Result<String> {
            if self.fail {
                anyhow::bail!("worker blew up on {task}")
            } else {
                Ok(format!("{}:{}", self.out, task))
            }
        }
    }

    fn tool_ctx() -> (tokio::sync::watch::Sender<bool>, remy_tools::ToolCtx) {
        let (tx, rx) = tokio::sync::watch::channel(false);
        (
            tx,
            remy_tools::ToolCtx {
                workdir: std::env::temp_dir(),
                cancel: rx,
            },
        )
    }

    #[tokio::test]
    async fn delegate_routes_result_to_parent() {
        let sched = Scheduler::new(4, 2);
        let worker: std::sync::Arc<dyn Worker> = std::sync::Arc::new(MockWorker {
            out: "R".into(),
            fail: false,
        });
        let tool = DelegateTool::new(sched.clone(), worker, 60);
        let (_tx, ctx) = tool_ctx();
        let out = tool
            .run(
                serde_json::json!({"task": "scan", "parent": "conv-1"}),
                &ctx,
            )
            .await
            .unwrap();
        assert!(out.contains("R:scan"));
        let subs = sched.list();
        assert_eq!(subs.len(), 1);
        assert_eq!(subs[0].parent_conversation, "conv-1");
        assert_eq!(subs[0].status, SubStatus::Done);
        assert!(subs[0].result.contains("R:scan"));
        assert!(subs[0].context.len() <= 8000); // scoped, never full dump
    }

    #[tokio::test]
    async fn delegate_gives_subagent_distinct_identity() {
        struct Spy {
            seen: std::sync::Mutex<Vec<String>>,
        }
        #[async_trait::async_trait]
        impl Worker for Spy {
            async fn work(&self, _t: &str, c: &str) -> anyhow::Result<String> {
                self.seen.lock().unwrap().push(c.to_string());
                Ok("ok".into())
            }
        }
        let sched = Scheduler::new(4, 2);
        let spy: std::sync::Arc<Spy> = std::sync::Arc::new(Spy {
            seen: std::sync::Mutex::new(vec![]),
        });
        let tool = DelegateTool::new(sched, spy.clone(), 60).with_primary_name("Ada");
        let (_tx, ctx) = tool_ctx();
        tool.run(
            serde_json::json!({"task": "scan", "role": "researcher", "context": "notes"}),
            &ctx,
        )
        .await
        .unwrap();
        let seen = spy.seen.lock().unwrap();
        assert_eq!(seen.len(), 1);
        // Own label + role present, primary named, impersonation forbidden.
        assert!(seen[0].contains("subagent:researcher:"), "got: {}", seen[0]);
        assert!(seen[0].contains("\"Ada\""), "got: {}", seen[0]);
        assert!(seen[0].contains("must not claim to be"), "got: {}", seen[0]);
        // Scoped caller context still delivered.
        assert!(seen[0].contains("notes"), "got: {}", seen[0]);
    }

    #[tokio::test]
    async fn delegate_propagates_failure_and_timeout() {
        let sched = Scheduler::new(4, 2);
        let bad: std::sync::Arc<dyn Worker> = std::sync::Arc::new(MockWorker {
            out: String::new(),
            fail: true,
        });
        let tool = DelegateTool::new(sched.clone(), bad, 60);
        let (_tx, ctx) = tool_ctx();
        let err = tool
            .run(serde_json::json!({"task": "boom"}), &ctx)
            .await
            .unwrap_err();
        assert!(err.to_string().contains("failed"));
        assert_eq!(sched.list()[0].status, SubStatus::Failed);

        struct Hang;
        #[async_trait::async_trait]
        impl Worker for Hang {
            async fn work(&self, _t: &str, _c: &str) -> anyhow::Result<String> {
                tokio::time::sleep(std::time::Duration::from_secs(30)).await;
                Ok("never".into())
            }
        }
        let tool2 = DelegateTool::new(sched.clone(), std::sync::Arc::new(Hang), 60);
        let err = tool2
            .run(serde_json::json!({"task": "hang", "timeout_secs": 1}), &ctx)
            .await
            .unwrap_err();
        assert!(err.to_string().contains("timed out"));
    }

    #[tokio::test]
    async fn delegate_enforces_concurrency_and_cancel() {
        let sched = Scheduler::new(1, 2);
        // Occupy the only slot directly: delegation must refuse, not queue.
        let held = sched.spawn("p", "held", "", 0).unwrap();
        let worker: std::sync::Arc<dyn Worker> = std::sync::Arc::new(MockWorker {
            out: "R".into(),
            fail: false,
        });
        let tool = DelegateTool::new(sched.clone(), worker, 60);
        let (tx, ctx) = tool_ctx();
        let err = tool
            .run(serde_json::json!({"task": "late"}), &ctx)
            .await
            .unwrap_err();
        assert!(err.to_string().contains("concurrency"));
        sched.mark(&held, SubStatus::Done, "ok");
        // Cancelled callers never spawn: no slot consumed, no worker run.
        tx.send(true).unwrap();
        let before = sched.list().len();
        let err = tool
            .run(serde_json::json!({"task": "cancelled"}), &ctx)
            .await
            .unwrap_err();
        assert!(err.to_string().contains("cancelled"));
        assert_eq!(sched.list().len(), before);
    }
}
