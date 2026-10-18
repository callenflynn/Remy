//! Shared durable execution state: runs + tasks with explicit validated
//! transitions, persisted transactionally in SQLite (via remy-store).
//! No duplication of conversation history: runs reference conversation ids.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum RunStatus {
    Pending,
    Running,
    AwaitingApproval,
    Succeeded,
    Failed,
    Blocked,
    Cancelled,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum TaskStatus {
    Pending,
    Ready,
    Running,
    Succeeded,
    Failed,
    Blocked,
    Cancelled,
    AwaitingApproval,
}

impl TaskStatus {
    pub fn is_terminal(self) -> bool {
        matches!(
            self,
            TaskStatus::Succeeded
                | TaskStatus::Failed
                | TaskStatus::Blocked
                | TaskStatus::Cancelled
        )
    }
}

/// One task in a run DAG.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Task {
    pub id: String,
    pub run_id: String,
    pub title: String,
    pub instructions: String,
    pub role: String,
    pub deps: Vec<String>,
    pub status: TaskStatus,
    pub attempts: u32,
    pub max_attempts: u32,
    pub provider: String,
    pub model: String,
    pub routing_reason: String,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub cost_cents: i64,
    pub evidence: String,
    pub error: String,
    pub idempotency_key: String,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
}

impl Task {
    pub fn new(
        run_id: &str,
        title: &str,
        instructions: &str,
        role: &str,
        deps: Vec<String>,
    ) -> Self {
        let now = Utc::now();
        Self {
            id: uuid::Uuid::new_v4().to_string(),
            run_id: run_id.into(),
            title: title.into(),
            instructions: instructions.into(),
            role: role.into(),
            deps,
            status: TaskStatus::Pending,
            attempts: 0,
            max_attempts: 3,
            provider: String::new(),
            model: String::new(),
            routing_reason: String::new(),
            input_tokens: 0,
            output_tokens: 0,
            cost_cents: 0,
            evidence: String::new(),
            error: String::new(),
            idempotency_key: uuid::Uuid::new_v4().to_string(),
            created_at: now,
            updated_at: now,
        }
    }

    /// Validated transition. Returns Err on illegal jump.
    pub fn transition(&mut self, next: TaskStatus) -> anyhow::Result<()> {
        let ok = match (self.status, next) {
            (TaskStatus::Pending, TaskStatus::Ready) => true,
            (TaskStatus::Pending, TaskStatus::Running) => true,
            (TaskStatus::Pending, TaskStatus::Cancelled) => true,
            (TaskStatus::Pending, TaskStatus::Failed) => true,
            (TaskStatus::Ready, TaskStatus::Running) => true,
            (TaskStatus::Ready, TaskStatus::Cancelled) => true,
            (TaskStatus::Ready, TaskStatus::Failed) => true,
            (TaskStatus::Running, TaskStatus::Succeeded) => true,
            (TaskStatus::Running, TaskStatus::Failed) => true,
            (TaskStatus::Running, TaskStatus::Blocked) => true,
            (TaskStatus::Running, TaskStatus::Cancelled) => true,
            (TaskStatus::Running, TaskStatus::AwaitingApproval) => true,
            (TaskStatus::AwaitingApproval, TaskStatus::Ready) => true,
            (TaskStatus::AwaitingApproval, TaskStatus::Cancelled) => true,
            (TaskStatus::Failed, TaskStatus::Ready) => true, // retry
            (TaskStatus::Failed, TaskStatus::Cancelled) => true,
            (TaskStatus::Blocked, TaskStatus::Ready) => true,
            (TaskStatus::Blocked, TaskStatus::Cancelled) => true,
            (a, b) if a == b => true,
            _ => false,
        };
        if !ok {
            anyhow::bail!("illegal task transition {:?} -> {:?}", self.status, next);
        }
        self.status = next;
        self.updated_at = Utc::now();
        Ok(())
    }
}

/// One coordinated run.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Run {
    pub id: String,
    pub goal: String,
    pub conversation_id: String,
    pub status: RunStatus,
    pub plan_version: u32,
    pub provider: String,
    pub model: String,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub completed_at: Option<DateTime<Utc>>,
    pub error: String,
}

impl Run {
    pub fn new(goal: &str, conversation_id: &str) -> Self {
        let now = Utc::now();
        Self {
            id: uuid::Uuid::new_v4().to_string(),
            goal: goal.into(),
            conversation_id: conversation_id.into(),
            status: RunStatus::Pending,
            plan_version: 1,
            provider: String::new(),
            model: String::new(),
            created_at: now,
            updated_at: now,
            completed_at: None,
            error: String::new(),
        }
    }

    pub fn transition(&mut self, next: RunStatus) -> anyhow::Result<()> {
        let ok = match (self.status, next) {
            (RunStatus::Pending, RunStatus::Running) => true,
            (RunStatus::Pending, RunStatus::Cancelled) => true,
            (RunStatus::Running, RunStatus::AwaitingApproval) => true,
            (RunStatus::AwaitingApproval, RunStatus::Running) => true,
            (RunStatus::Running, RunStatus::Succeeded) => true,
            (RunStatus::Running, RunStatus::Failed) => true,
            (RunStatus::Running, RunStatus::Blocked) => true,
            (RunStatus::Running, RunStatus::Cancelled) => true,
            (RunStatus::Blocked, RunStatus::Running) => true,
            (RunStatus::Failed, RunStatus::Running) => true, // resume
            (a, b) if a == b => true,
            _ => false,
        };
        if !ok {
            anyhow::bail!("illegal run transition {:?} -> {:?}", self.status, next);
        }
        self.status = next;
        self.updated_at = Utc::now();
        if matches!(
            next,
            RunStatus::Succeeded | RunStatus::Failed | RunStatus::Cancelled
        ) {
            self.completed_at = Some(Utc::now());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn task_transitions_validated() {
        let mut t = Task::new("r", "t", "do x", "implementer", vec![]);
        assert!(t.transition(TaskStatus::Ready).is_ok());
        assert!(t.transition(TaskStatus::Running).is_ok());
        assert!(t.transition(TaskStatus::Succeeded).is_ok());
        // terminal -> running is illegal
        assert!(t.transition(TaskStatus::Running).is_err());
    }
    #[test]
    fn run_transitions_validated() {
        let mut r = Run::new("goal", "conv");
        assert!(r.transition(RunStatus::Running).is_ok());
        assert!(r.transition(RunStatus::Succeeded).is_ok());
        assert!(r.transition(RunStatus::Running).is_err());
    }
}
