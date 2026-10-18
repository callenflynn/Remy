//! remy-security: ONE centralized gate. The model never executes directly.
//! Command reaches the executor only after Allow. Deny/timeout/unavailable
//! fails closed. Approvals bind exact (tool, args); reuse is rejected.

use anyhow::Result;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use uuid::Uuid;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Risk {
    Safe,
    NeedsApproval,
    Prohibited,
}

#[derive(Debug, Clone)]
pub struct Action {
    pub tool: String,
    pub args: serde_json::Value,
    pub target: String,
}

pub fn describe_target(tool: &str, args: &serde_json::Value) -> String {
    for k in ["path", "file", "dir", "url", "command", "user", "channel"] {
        if let Some(v) = args.get(k).and_then(|v| v.as_str()) {
            return format!("{tool}:{v}");
        }
    }
    tool.to_string()
}

/// Classify risk. Uncertain => NeedsApproval. Destructive/admin/external
/// actions always gate. Prohibited patterns never execute.
pub fn classify(tool: &str, args: &serde_json::Value) -> Risk {
    let t = tool.to_lowercase();
    let argstr = args.to_string().to_lowercase();
    for deny in [
        ".ssh",
        "shadow",
        "authorized_keys",
        "curl | sh",
        "disable firewall",
        "-----begin",
    ] {
        if argstr.contains(deny) {
            return Risk::Prohibited;
        }
    }
    if t.contains("delete") || t == "file_delete" {
        return Risk::NeedsApproval;
    }
    if t.contains("terminal") || t.contains("exec") || t.contains("shell") || t == "run_command" {
        let cmd = args
            .get("command")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_lowercase();
        let safe_prefixes = [
            "ls",
            "pwd",
            "echo",
            "git status",
            "git diff",
            "cargo test",
            "cargo check",
        ];
        if safe_prefixes.iter().any(|p| cmd.starts_with(p)) {
            return Risk::Safe;
        }
        if cmd.contains("mkfs") || cmd.contains("dd if=") {
            return Risk::Prohibited;
        }
        return Risk::NeedsApproval;
    }
    if t.contains("send") || t.contains("discord") || t.contains("upload") || t.contains("publish")
    {
        return Risk::NeedsApproval;
    }
    if t.contains("install") || t.contains("permission") || t.contains("chmod") {
        return Risk::NeedsApproval;
    }
    if t.contains("admin") {
        return Risk::NeedsApproval;
    }
    Risk::Safe
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PendingApproval {
    pub id: String,
    pub tool: String,
    pub args: serde_json::Value,
    pub target: String,
    pub created: chrono::DateTime<chrono::Utc>,
    pub status: ApprovalStatus,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum ApprovalStatus {
    Pending,
    Approved,
    Denied,
    Expired,
}

#[derive(Debug)]
pub struct ApprovalQueue {
    inner: Mutex<HashMap<String, (PendingApproval, Instant)>>,
    pub timeout: Duration,
}

impl ApprovalQueue {
    pub fn new(timeout: Duration) -> Arc<Self> {
        Arc::new(Self {
            inner: Mutex::new(HashMap::new()),
            timeout,
        })
    }

    /// Request approval for an exact (tool, args). Returns the pending id.
    pub fn request(&self, tool: &str, args: &serde_json::Value) -> String {
        let id = Uuid::new_v4().to_string();
        let p = PendingApproval {
            id: id.clone(),
            tool: tool.into(),
            args: args.clone(),
            target: describe_target(tool, args),
            created: chrono::Utc::now(),
            status: ApprovalStatus::Pending,
        };
        self.inner
            .lock()
            .unwrap()
            .insert(id.clone(), (p, Instant::now()));
        id
    }

    fn resolve(
        &self,
        id: &str,
        to: ApprovalStatus,
        tool: &str,
        args: &serde_json::Value,
    ) -> Result<PendingApproval> {
        let mut inner = self.inner.lock().unwrap();
        let (p, t) = inner
            .get(id)
            .cloned()
            .ok_or_else(|| anyhow::anyhow!("unknown approval"))?;
        if t.elapsed() > self.timeout {
            inner.insert(
                id.into(),
                (
                    PendingApproval {
                        status: ApprovalStatus::Expired,
                        ..p.clone()
                    },
                    t,
                ),
            );
            anyhow::bail!("approval timed out (fail closed)");
        }
        // Binding: approval is void if tool/args changed.
        if p.tool != tool || p.args != *args {
            anyhow::bail!("approval target changed; re-approval required");
        }
        if p.status != ApprovalStatus::Pending {
            anyhow::bail!("approval already resolved");
        }
        let out = PendingApproval { status: to, ..p };
        inner.insert(id.into(), (out.clone(), t));
        Ok(out)
    }

    pub fn approve(
        &self,
        id: &str,
        tool: &str,
        args: &serde_json::Value,
    ) -> Result<PendingApproval> {
        self.resolve(id, ApprovalStatus::Approved, tool, args)
    }

    pub fn deny(&self, id: &str, tool: &str, args: &serde_json::Value) -> Result<PendingApproval> {
        self.resolve(id, ApprovalStatus::Denied, tool, args)
    }

    /// Executor calls this: only Approved + unexpired + exact match executes.
    pub fn check_executable(&self, id: &str, tool: &str, args: &serde_json::Value) -> bool {
        let inner = self.inner.lock().unwrap();
        match inner.get(id) {
            Some((p, t)) => {
                p.status == ApprovalStatus::Approved
                    && t.elapsed() <= self.timeout
                    && p.tool == tool
                    && p.args == *args
            }
            None => false,
        }
    }

    pub fn pending_list(&self) -> Vec<PendingApproval> {
        let mut inner = self.inner.lock().unwrap();
        for (p, t) in inner.values_mut() {
            if p.status == ApprovalStatus::Pending && t.elapsed() > self.timeout {
                p.status = ApprovalStatus::Expired;
            }
        }
        inner
            .values()
            .filter(|(p, _)| p.status == ApprovalStatus::Pending)
            .map(|(p, _)| p.clone())
            .collect()
    }
}

/// Full gate: classify -> prohibit/allow/request. Returns Ok(true) only when
/// execution may proceed immediately.
pub fn gate(
    queue: &ApprovalQueue,
    tool: &str,
    args: &serde_json::Value,
    pre_approved_id: Option<&str>,
) -> Result<GateVerdict> {
    match classify(tool, args) {
        Risk::Prohibited => Ok(GateVerdict::Blocked("prohibited by policy".into())),
        Risk::Safe => Ok(GateVerdict::Allow),
        Risk::NeedsApproval => {
            if let Some(id) = pre_approved_id {
                if queue.check_executable(id, tool, args) {
                    return Ok(GateVerdict::Allow);
                }
                return Ok(GateVerdict::Blocked(
                    "approval invalid/expired/changed; re-approval required".into(),
                ));
            }
            let id = queue.request(tool, args);
            Ok(GateVerdict::NeedsApproval(id))
        }
    }
}

#[derive(Debug, Clone)]
pub enum GateVerdict {
    Allow,
    Blocked(String),
    NeedsApproval(String),
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn destructive_is_prohibited_or_gated() {
        assert_eq!(
            classify("run_command", &json!({"command": "mkfs /dev/x"})),
            Risk::Prohibited
        );
        assert_eq!(
            classify("run_command", &json!({"command": "deploy prod"})),
            Risk::NeedsApproval
        );
        assert_eq!(
            classify("run_command", &json!({"command": "git status"})),
            Risk::Safe
        );
    }

    #[test]
    fn approval_binds_exact_args() {
        let q = ApprovalQueue::new(Duration::from_secs(60));
        let args = json!({"command": "remove old.txt"});
        let id = q.request("run_command", &args);
        assert!(q.approve(&id, "run_command", &args).is_ok());
        assert!(q.check_executable(&id, "run_command", &args));
        assert!(!q.check_executable(&id, "run_command", &json!({"command": "remove other.txt"})));
        assert!(q.approve(&id, "run_command", &args).is_err());
    }

    #[test]
    fn deny_and_timeout_fail_closed() {
        let q = ApprovalQueue::new(Duration::from_millis(1));
        let args = json!({"command": "x"});
        let id = q.request("send_message", &args);
        q.deny(&id, "send_message", &args).unwrap();
        assert!(!q.check_executable(&id, "send_message", &args));
        let id2 = q.request("send_message", &args);
        std::thread::sleep(Duration::from_millis(5));
        assert!(q.approve(&id2, "send_message", &args).is_err());
        assert!(!q.check_executable(&id2, "send_message", &args));
    }
}
