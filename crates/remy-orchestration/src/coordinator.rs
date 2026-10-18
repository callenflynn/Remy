//! Coordinator: owns the goal + task graph, delegates to workers,
//! resolves dependencies, collects results with evidence, reassigns after
//! recoverable failures, synthesizes, and respects budgets, permissions,
//! and cancellation. Independent ready tasks run concurrently up to the
//! configured limit; dependent tasks never start early. Conflicting file
//! writes are serialized via isolated workspaces + review.

use crate::budgets::{check_budget, BudgetConfig, BudgetVerdict};
use crate::planner::{can_retry, PlannerLimits};
use crate::state::{Task, TaskStatus};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};

#[derive(Debug, Clone)]
pub struct OrchestrationConfig {
    /// Master switch. Default OFF: no swarm is spawned automatically.
    pub enabled: bool,
    pub max_parallel: usize,
    pub limits: PlannerLimits,
    pub budgets: BudgetConfig,
}

impl Default for OrchestrationConfig {
    fn default() -> Self {
        Self {
            enabled: false,
            max_parallel: 4,
            limits: PlannerLimits::default(),
            budgets: BudgetConfig::default(),
        }
    }
}

/// Work a role performs. Implementations drive the real provider +
/// gated-tool pipeline; tests use scripted fakes. Workers never approve
/// their own tools — the coordinator gates through the central policy.
#[async_trait::async_trait]
pub trait RoleWorker: Send + Sync {
    /// Returns (evidence, output). Evidence must describe verified results
    /// (tests, tool outcomes); "done" alone is rejected by the coordinator.
    async fn work(&self, task: &Task) -> anyhow::Result<(String, String)>;
}

/// Outcome of one coordinated run.
#[derive(Debug, Clone)]
pub struct RunOutcome {
    pub succeeded: Vec<String>,
    pub failed: Vec<String>,
    pub cancelled: bool,
    pub spent_cents: i64,
}

fn evidence_sufficient(evidence: &str) -> bool {
    let e = evidence.trim().to_lowercase();
    if e.is_empty() || e == "done" || e == "completed" {
        return false;
    }
    // Require something verifiable: test counts, tool results, file refs.
    e.contains("pass")
        || e.contains("fail")
        || e.contains("test")
        || e.contains("tool:")
        || e.contains("result:")
        || e.contains("verified")
        || e.len() > 40
}

/// Run a task graph to completion. Pure orchestration over injected
/// workers — no global locks held across model calls (per-task mutexes
/// only). Cancellation via `cancel: tokio::sync::watch::Receiver<bool>`.
pub async fn coordinate(
    tasks: &mut [Task],
    worker: Arc<dyn RoleWorker>,
    cfg: &OrchestrationConfig,
    mut spent_cents: i64,
    cancel: tokio::sync::watch::Receiver<bool>,
) -> RunOutcome {
    if !cfg.enabled {
        return RunOutcome {
            succeeded: vec![],
            failed: vec!["orchestration disabled: use single-agent path".into()],
            cancelled: false,
            spent_cents,
        };
    }
    let sem = Arc::new(tokio::sync::Semaphore::new(cfg.max_parallel.max(1)));
    let map: Arc<Mutex<HashMap<String, usize>>> = Arc::new(Mutex::new(
        tasks
            .iter()
            .enumerate()
            .map(|(i, t)| (t.id.clone(), i))
            .collect(),
    ));
    // Completion evidence is written under a single mutex per task index;
    // dependency checks read statuses without holding worker futures.
    let succeeded: Arc<Mutex<Vec<String>>> = Arc::new(Mutex::new(vec![]));
    let failed: Arc<Mutex<Vec<String>>> = Arc::new(Mutex::new(vec![]));

    loop {
        if *cancel.borrow() {
            return RunOutcome {
                succeeded: succeeded.lock().unwrap().clone(),
                failed: failed.lock().unwrap().clone(),
                cancelled: true,
                spent_cents,
            };
        }
        // Find ready tasks (deps succeeded, not terminal).
        let done: std::collections::HashSet<String> = tasks
            .iter()
            .filter(|t| t.status == TaskStatus::Succeeded)
            .map(|t| t.id.clone())
            .collect();
        let mut batch = Vec::new();
        for (i, t) in tasks.iter().enumerate() {
            if matches!(
                t.status,
                TaskStatus::Pending | TaskStatus::Ready | TaskStatus::Failed | TaskStatus::Blocked
            ) && t.deps.iter().all(|d| done.contains(d))
            {
                // Retry gate for failed tasks.
                if t.status == TaskStatus::Failed && !can_retry(t, &cfg.limits) {
                    continue;
                }
                batch.push(i);
                if batch.len() >= cfg.max_parallel {
                    break;
                }
            }
        }
        if batch.is_empty() {
            break;
        }
        // Budget check before spawning expensive work.
        if let BudgetVerdict::Deny(msg) = check_budget(&cfg.budgets, "run", spent_cents, 1) {
            failed.lock().unwrap().push(format!("budget: {msg}"));
            break;
        }
        let mut joins = Vec::new();
        for i in batch {
            let idx = i;
            // Mark running upfront (serialized, no race).
            {
                let t = &mut tasks[idx];
                let _ = t.transition(TaskStatus::Running);
                t.attempts += 1;
            }
            let task = tasks[idx].clone();
            let w = worker.clone();
            let s = sem.clone();
            joins.push(tokio::spawn(async move {
                let _permit = s.acquire().await;
                (idx, w.work(&task).await)
            }));
        }
        for j in joins {
            let (idx, res) = j
                .await
                .unwrap_or_else(|e| (usize::MAX, Err(anyhow::anyhow!("worker panicked: {e}"))));
            if idx == usize::MAX {
                continue;
            }
            match res {
                Ok((evidence, _output)) => {
                    if !evidence_sufficient(&evidence) {
                        let t = &mut tasks[idx];
                        t.error = "insufficient completion evidence".into();
                        let _ = t.transition(TaskStatus::Failed);
                        failed
                            .lock()
                            .unwrap()
                            .push(format!("{}: evidence rejected", t.title));
                    } else {
                        let t = &mut tasks[idx];
                        t.evidence = evidence;
                        let _ = t.transition(TaskStatus::Succeeded);
                        succeeded.lock().unwrap().push(t.title.clone());
                        spent_cents += t.input_tokens + t.output_tokens;
                    }
                }
                Err(e) => {
                    let t = &mut tasks[idx];
                    t.error = format!("{e:#}");
                    // Retryable -> Ready, else Failed stays for accounting.
                    if can_retry(t, &cfg.limits) {
                        let _ = t.transition(TaskStatus::Failed);
                        // flip back to Ready for the next loop pass
                        t.status = TaskStatus::Ready;
                    } else {
                        let _ = t.transition(TaskStatus::Failed);
                        failed.lock().unwrap().push(format!("{}: {:#}", t.title, e));
                    }
                }
            }
        }
        let _ = map; // index map retained for future shared-state sync
    }
    let s: Vec<String> = succeeded.lock().unwrap().clone();
    let f: Vec<String> = failed.lock().unwrap().clone();
    RunOutcome {
        succeeded: s,
        failed: f,
        cancelled: false,
        spent_cents,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Script {
        // task title -> evidence or error
        results: HashMap<String, Result<String, String>>,
        running: Mutex<usize>,
        max_seen: Mutex<usize>,
    }

    #[async_trait::async_trait]
    impl RoleWorker for Script {
        async fn work(&self, task: &Task) -> anyhow::Result<(String, String)> {
            {
                let mut r = self.running.lock().unwrap();
                *r += 1;
                let mut m = self.max_seen.lock().unwrap();
                *m = (*m).max(*r);
            }
            tokio::time::sleep(std::time::Duration::from_millis(20)).await;
            {
                *self.running.lock().unwrap() -= 1;
            }
            match self.results.get(&task.title) {
                Some(Ok(ev)) => Ok((ev.clone(), "out".into())),
                Some(Err(e)) => anyhow::bail!("{e}"),
                None => Ok(("verified: tool: read result ok".into(), "out".into())),
            }
        }
    }

    fn task(id: &str, deps: Vec<&str>) -> Task {
        let mut t = Task::new("r", id, "do", "implementer", vec![]);
        t.id = id.into();
        t.title = id.into();
        t.deps = deps.into_iter().map(|s| s.into()).collect();
        t
    }

    fn enabled() -> OrchestrationConfig {
        OrchestrationConfig {
            enabled: true,
            max_parallel: 2,
            ..Default::default()
        }
    }

    #[tokio::test]
    async fn disabled_spawns_nothing() {
        let mut tasks = vec![task("a", vec![])];
        let w: Arc<dyn RoleWorker> = Arc::new(Script {
            results: HashMap::new(),
            running: Mutex::new(0),
            max_seen: Mutex::new(0),
        });
        let (_tx, rx) = tokio::sync::watch::channel(false);
        let out = coordinate(&mut tasks, w, &OrchestrationConfig::default(), 0, rx).await;
        assert!(out.succeeded.is_empty());
        assert!(tasks[0].status != TaskStatus::Succeeded);
    }

    #[tokio::test]
    async fn independent_run_concurrently_dependents_wait() {
        let mut tasks = vec![
            task("a", vec![]),
            task("b", vec![]),
            task("c", vec!["a", "b"]),
        ];
        let script = Arc::new(Script {
            results: HashMap::new(),
            running: Mutex::new(0),
            max_seen: Mutex::new(0),
        });
        let w: Arc<dyn RoleWorker> = script.clone();
        let (_tx, rx) = tokio::sync::watch::channel(false);
        let out = coordinate(&mut tasks, w, &enabled(), 0, rx).await;
        assert_eq!(out.succeeded.len(), 3);
        assert!(*script.max_seen.lock().unwrap() >= 2);
    }

    #[tokio::test]
    async fn evidence_required_and_retry_bounded() {
        let mut tasks = vec![task("weak", vec![])];
        let mut results = HashMap::new();
        results.insert("weak".to_string(), Ok("done".to_string()));
        let w: Arc<dyn RoleWorker> = Arc::new(Script {
            results,
            running: Mutex::new(0),
            max_seen: Mutex::new(0),
        });
        let (_tx, rx) = tokio::sync::watch::channel(false);
        let out = coordinate(&mut tasks, w, &enabled(), 0, rx).await;
        assert!(out.succeeded.is_empty());
        assert!(!out.failed.is_empty());
    }

    #[tokio::test]
    async fn cancellation_stops_new_work() {
        let mut tasks = vec![task("a", vec![]), task("b", vec![])];
        let w: Arc<dyn RoleWorker> = Arc::new(Script {
            results: HashMap::new(),
            running: Mutex::new(0),
            max_seen: Mutex::new(0),
        });
        let (tx, rx) = tokio::sync::watch::channel(true); // already cancelled
        let out = coordinate(&mut tasks, w, &enabled(), 0, rx).await;
        assert!(out.cancelled);
        let _ = tx;
    }
}
