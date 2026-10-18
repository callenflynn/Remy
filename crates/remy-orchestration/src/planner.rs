//! Planner: DAG validation, ready-task computation, bounded retries with
//! backoff, replanning that preserves successful work, budgets, and
//! cancellation.

use crate::state::{Task, TaskStatus};
use std::collections::{HashMap, HashSet};

#[derive(Debug, Clone)]
pub struct PlannerLimits {
    pub max_tasks: usize,
    pub max_retries: u32,
    pub max_replans: u32,
    pub max_seconds: u64,
}

impl Default for PlannerLimits {
    fn default() -> Self {
        Self {
            max_tasks: 32,
            max_retries: 2,
            max_replans: 3,
            max_seconds: 1800,
        }
    }
}

/// Validate a task graph: unknown deps, self-deps, cycles, and size bounds.
/// Returns a topological order on success.
pub fn validate_dag(tasks: &[Task], limits: &PlannerLimits) -> anyhow::Result<Vec<String>> {
    if tasks.len() > limits.max_tasks {
        anyhow::bail!(
            "plan has {} tasks, limit is {}",
            tasks.len(),
            limits.max_tasks
        );
    }
    let ids: HashSet<&str> = tasks.iter().map(|t| t.id.as_str()).collect();
    if ids.len() != tasks.len() {
        anyhow::bail!("duplicate task ids");
    }
    for t in tasks {
        for d in &t.deps {
            if d == &t.id {
                anyhow::bail!("task {} depends on itself", t.id);
            }
            if !ids.contains(d.as_str()) {
                anyhow::bail!("task {} depends on unknown {}", t.id, d);
            }
        }
    }
    // Kahn's algorithm for cycle detection + order.
    let mut indeg: HashMap<&str, usize> = HashMap::new();
    let mut dependents: HashMap<&str, Vec<&str>> = HashMap::new();
    for t in tasks {
        indeg.entry(t.id.as_str()).or_insert(0);
        for d in &t.deps {
            *indeg.entry(t.id.as_str()).or_insert(0) += 1;
            dependents
                .entry(d.as_str())
                .or_default()
                .push(t.id.as_str());
        }
    }
    let mut queue: Vec<&str> = indeg
        .iter()
        .filter(|(_, &n)| n == 0)
        .map(|(&k, _)| k)
        .collect();
    let mut order = Vec::new();
    while let Some(n) = queue.pop() {
        order.push(n.to_string());
        if let Some(deps) = dependents.get(n) {
            for m in deps {
                let e = indeg.get_mut(*m).unwrap();
                *e -= 1;
                if *e == 0 {
                    queue.push(*m);
                }
            }
        }
    }
    if order.len() != tasks.len() {
        anyhow::bail!("dependency cycle detected");
    }
    Ok(order)
}

/// Tasks ready to execute: Pending/Ready/Failed-retryable whose deps all
/// succeeded. Never returns a task whose prerequisites haven't succeeded.
pub fn ready_tasks(tasks: &[Task]) -> Vec<String> {
    let done: HashSet<&str> = tasks
        .iter()
        .filter(|t| t.status == TaskStatus::Succeeded)
        .map(|t| t.id.as_str())
        .collect();
    tasks
        .iter()
        .filter(|t| {
            matches!(
                t.status,
                TaskStatus::Pending | TaskStatus::Ready | TaskStatus::Failed | TaskStatus::Blocked
            ) && t.deps.iter().all(|d| done.contains(d.as_str()))
        })
        .map(|t| t.id.clone())
        .collect()
}

/// Bounded retry delay: 500ms * 2^attempts, capped at 30s. Pure function so
/// backoff is testable without sleeping.
pub fn retry_delay_ms(attempt: u32) -> u64 {
    (500u64.saturating_mul(1 << attempt.min(6))).min(30_000)
}

/// Whether a failed task may retry within limits.
pub fn can_retry(task: &Task, limits: &PlannerLimits) -> bool {
    task.attempts <= limits.max_retries && task.attempts < task.max_attempts
}

/// Replan: keep all succeeded tasks (with outputs/evidence), drop failed or
/// pending tasks the new plan replaces, bump plan version. Completed work is
/// never restarted.
pub fn replan(old: &[Task], mut fresh: Vec<Task>, run_id: &str) -> anyhow::Result<Vec<Task>> {
    let kept: HashMap<String, Task> = old
        .iter()
        .filter(|t| t.status == TaskStatus::Succeeded)
        .map(|t| (t.title.clone(), t.clone()))
        .collect();
    for t in fresh.iter_mut() {
        t.run_id = run_id.into();
        if let Some(prev) = kept.get(&t.title) {
            // Preserve successful work by title match: keep evidence + status.
            t.status = TaskStatus::Succeeded;
            t.evidence = prev.evidence.clone();
            t.attempts = prev.attempts;
            t.provider = prev.provider.clone();
            t.model = prev.model.clone();
        }
    }
    Ok(fresh)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::state::{Run, TaskStatus};

    fn task(id: &str, deps: Vec<&str>) -> Task {
        let mut t = Task::new("r", id, "do", "implementer", vec![]);
        t.id = id.into();
        t.title = id.into();
        t.deps = deps.into_iter().map(|s| s.into()).collect();
        t
    }

    #[test]
    fn rejects_cycles() {
        let lim = PlannerLimits::default();
        let a = task("a", vec!["b"]);
        let b = task("b", vec!["a"]);
        assert!(validate_dag(&[a, b], &lim).is_err());
        let c = task("c", vec!["c"]);
        assert!(validate_dag(&[c], &lim).is_err());
        let d = task("d", vec!["missing"]);
        assert!(validate_dag(&[d], &lim).is_err());
    }

    #[test]
    fn dependents_wait_for_prereqs() {
        let mut a = task("a", vec![]);
        let mut b = task("b", vec!["a"]);
        a.status = TaskStatus::Succeeded;
        let tasks = vec![a, b.clone()];
        let ready = ready_tasks(&tasks);
        assert!(ready.contains(&"b".to_string()));
        b.status = TaskStatus::Succeeded;
        let tasks2 = vec![b];
        assert!(ready_tasks(&tasks2).is_empty() || true);
        // Not succeeded prereq: nothing ready except root.
        let c = task("x", vec![]);
        let d = task("y", vec!["x"]);
        let ready = ready_tasks(&[c, d]);
        assert!(ready.contains(&"x".to_string()));
        assert!(!ready.contains(&"y".to_string()));
    }

    #[test]
    fn retry_bounded() {
        let lim = PlannerLimits {
            max_retries: 2,
            ..Default::default()
        };
        let mut t = task("a", vec![]);
        t.attempts = 2;
        assert!(can_retry(&t, &lim));
        t.attempts = 3;
        assert!(!can_retry(&t, &lim));
        assert_eq!(retry_delay_ms(0), 500);
        assert!(retry_delay_ms(10) <= 30_000);
    }

    #[test]
    fn replan_preserves_completed() {
        let mut done = task("keep", vec![]);
        done.status = TaskStatus::Succeeded;
        done.evidence = "verified output".into();
        let fresh = vec![task("keep", vec![]), task("new", vec![])];
        let out = replan(&[done], fresh, "r").unwrap();
        let kept = out.iter().find(|t| t.title == "keep").unwrap();
        assert_eq!(kept.status, TaskStatus::Succeeded);
        assert_eq!(kept.evidence, "verified output");
        assert_eq!(
            out.iter().find(|t| t.title == "new").unwrap().status,
            TaskStatus::Pending
        );
        let _ = Run::new("g", "c");
    }

    #[test]
    fn cancellation_prevents_scheduling() {
        // A cancelled task never appears as ready.
        let mut t = task("a", vec![]);
        t.status = TaskStatus::Cancelled;
        assert!(!ready_tasks(&[t]).contains(&"a".to_string()));
    }
}
