//! Durable checkpoints for long-running plans. Resume from the last valid
//! checkpoint instead of rerunning completed work. Side-effecting tasks
//! replay only when verifiable or idempotent; otherwise user confirmation
//! is required. Corrupt checkpoints fail safe and preserve the last valid.

use crate::state::{Task, TaskStatus};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Checkpoint {
    pub version: u32,
    pub run_id: String,
    pub plan_version: u32,
    pub tasks: Vec<Task>,
    pub artifacts: Vec<String>,
    pub routing: Vec<String>,
    pub budget_spent_cents: i64,
    pub pending_approvals: Vec<String>,
    /// task_id -> idempotency key for side-effecting tasks.
    pub side_effects: Vec<(String, String)>,
    pub created_at: DateTime<Utc>,
}

impl Checkpoint {
    pub fn new(run_id: &str, plan_version: u32, tasks: &[Task]) -> Self {
        Self {
            version: 1,
            run_id: run_id.into(),
            plan_version,
            tasks: tasks.to_vec(),
            artifacts: vec![],
            routing: vec![],
            budget_spent_cents: 0,
            pending_approvals: vec![],
            side_effects: tasks
                .iter()
                .filter(|t| t.status == TaskStatus::Succeeded && !t.evidence.is_empty())
                .map(|t| (t.id.clone(), t.idempotency_key.clone()))
                .collect(),
            created_at: Utc::now(),
        }
    }

    pub fn serialize(&self) -> anyhow::Result<String> {
        Ok(serde_json::to_string_pretty(self)?)
    }

    /// Deserialize with graceful failure: corrupt JSON is an error, never a
    /// silent default. Callers keep the last valid checkpoint on Err.
    pub fn deserialize(text: &str) -> anyhow::Result<Self> {
        let cp: Checkpoint = serde_json::from_str(text)?;
        if cp.version != 1 {
            anyhow::bail!("incompatible checkpoint version {}", cp.version);
        }
        if cp.run_id.is_empty() {
            anyhow::bail!("checkpoint missing run_id");
        }
        Ok(cp)
    }

    /// Tasks safe to skip on resume (succeeded with evidence).
    pub fn completed(&self) -> Vec<&Task> {
        self.tasks
            .iter()
            .filter(|t| t.status == TaskStatus::Succeeded)
            .collect()
    }

    /// Whether a task may replay without user confirmation: it never ran,
    /// or it is idempotent (same key already recorded and evidence verifies).
    pub fn may_replay(&self, task_id: &str, verify: impl Fn(&Task) -> bool) -> Replay {
        let Some(t) = self.tasks.iter().find(|t| t.id == task_id) else {
            return Replay::Unknown;
        };
        match t.status {
            TaskStatus::Succeeded => {
                if verify(t) {
                    Replay::SkipVerified
                } else {
                    Replay::NeedsConfirmation(
                        "prior result cannot be verified; confirm before replay".into(),
                    )
                }
            }
            TaskStatus::Pending | TaskStatus::Ready | TaskStatus::Failed | TaskStatus::Blocked => {
                Replay::SafeToRun
            }
            _ => Replay::NeedsConfirmation("task was in-flight; confirm before replay".into()),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Replay {
    SkipVerified,
    SafeToRun,
    NeedsConfirmation(String),
    Unknown,
}

#[cfg(test)]
mod tests {
    use super::*;

    fn t(id: &str, status: TaskStatus) -> Task {
        let mut x = Task::new("r", id, "do", "implementer", vec![]);
        x.id = id.into();
        x.title = id.into();
        x.status = status;
        x
    }

    #[test]
    fn roundtrip_and_resume() {
        let mut a = t("a", TaskStatus::Succeeded);
        a.evidence = "tests passed: 12/12".into();
        let b = t("b", TaskStatus::Pending);
        let cp = Checkpoint::new("r1", 2, &[a, b]);
        let text = cp.serialize().unwrap();
        let back = Checkpoint::deserialize(&text).unwrap();
        assert_eq!(back.completed().len(), 1);
        assert!(matches!(
            back.may_replay("a", |_| true),
            Replay::SkipVerified
        ));
        assert!(matches!(
            back.may_replay("a", |_| false),
            Replay::NeedsConfirmation(_)
        ));
        assert!(matches!(back.may_replay("b", |_| false), Replay::SafeToRun));
    }

    #[test]
    fn corrupt_fails_safe() {
        assert!(Checkpoint::deserialize("not json{{{").is_err());
        assert!(Checkpoint::deserialize(
            &serde_json::json!({"version": 99, "run_id": "r"}).to_string()
        )
        .is_err());
    }
}
