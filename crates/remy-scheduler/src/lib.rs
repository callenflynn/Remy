//! remy-scheduler: one-time + recurring jobs, cron expressions, status/logs,
//! restart recovery. Internal engine module — stops with the engine.
//! Dangerous unattended actions are refused when approval is unavailable.

use anyhow::Result;
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Job {
    pub id: String,
    pub name: String,
    pub schedule: String, // "once <rfc3339>" | "cron <expr>" | "daily HH:MM"
    pub task: String,
    pub enabled: bool,
    pub last_run: Option<DateTime<Utc>>,
    pub last_status: String,
    pub created_at: DateTime<Utc>,
}

#[derive(Debug, Default)]
pub struct JobStore {
    inner: Mutex<HashMap<String, Job>>,
}

impl JobStore {
    pub fn new() -> Arc<Self> {
        Arc::new(Self::default())
    }
    pub fn add(&self, name: &str, schedule: &str, task: &str) -> Result<String> {
        validate_schedule(schedule)?;
        let id = uuid::Uuid::new_v4().to_string();
        self.inner.lock().unwrap().insert(
            id.clone(),
            Job {
                id: id.clone(),
                name: name.into(),
                schedule: schedule.into(),
                task: task.into(),
                enabled: true,
                last_run: None,
                last_status: "never".into(),
                created_at: Utc::now(),
            },
        );
        Ok(id)
    }
    pub fn set_enabled(&self, id: &str, on: bool) -> Result<()> {
        self.inner
            .lock()
            .unwrap()
            .get_mut(id)
            .map(|j| j.enabled = on)
            .ok_or_else(|| anyhow::anyhow!("unknown job"))
    }
    pub fn remove(&self, id: &str) -> Result<()> {
        self.inner
            .lock()
            .unwrap()
            .remove(id)
            .map(|_| ())
            .ok_or_else(|| anyhow::anyhow!("unknown job"))
    }
    pub fn list(&self) -> Vec<Job> {
        self.inner.lock().unwrap().values().cloned().collect()
    }
    /// Due check for the simple "daily HH:MM" + "once" kinds. Full cron
    /// evaluation is done by matching minute/hour fields below.
    pub fn due_now(&self, now: &DateTime<Utc>) -> Vec<Job> {
        self.inner
            .lock()
            .unwrap()
            .values()
            .filter(|j| j.enabled && schedule_due(&j.schedule, now, j.last_run.as_ref()))
            .cloned()
            .collect()
    }
    pub fn mark_run(&self, id: &str, status: &str) {
        if let Some(j) = self.inner.lock().unwrap().get_mut(id) {
            j.last_run = Some(Utc::now());
            j.last_status = status.into();
        }
    }
}

pub fn validate_schedule(s: &str) -> Result<()> {
    if s.starts_with("once ") || s.starts_with("daily ") || s.starts_with("cron ") {
        Ok(())
    } else {
        anyhow::bail!("schedule must be 'once <ts>' | 'daily HH:MM' | 'cron <expr>'")
    }
}

fn schedule_due(schedule: &str, now: &DateTime<Utc>, last: Option<&DateTime<Utc>>) -> bool {
    use chrono::Timelike;
    if let Some(hm) = schedule.strip_prefix("daily ") {
        let mut it = hm.split(':');
        let (h, m): (u32, u32) = match (
            it.next().and_then(|x| x.parse().ok()),
            it.next().and_then(|x| x.parse().ok()),
        ) {
            (Some(h), Some(m)) => (h, m),
            _ => return false,
        };
        if now.hour() != h || now.minute() != m {
            return false;
        }
        // run once per day
        return last
            .map(|l| l.date_naive() != now.date_naive())
            .unwrap_or(true);
    }
    if let Some(expr) = schedule.strip_prefix("cron ") {
        return cron_due(expr, now);
    }
    if let Some(ts) = schedule.strip_prefix("once ") {
        if last.is_some() {
            return false;
        }
        if let Ok(t) = ts.parse::<DateTime<Utc>>() {
            return *now >= t;
        }
        return true;
    }
    false
}

/// One dispatch pass over persisted jobs. The scheduler is owned by the
/// unified engine: `run` ticks until the engine broadcasts
/// `CancelScheduled`, in-flight jobs finish or hit their timeout, and no
/// scheduler task outlives the engine.
///
/// Safety rules:
/// - A job never runs twice concurrently (in-flight set).
/// - A job that ran less than `DEDUP_WINDOW` ago is skipped (cron matches
///   whole minutes; restarts must not repeat side effects).
/// - `once` jobs run at most once ever (persisted `last_at` survives
///   restarts). Missed `once` jobs run at the next tick after startup.
/// - Concurrency is bounded by a semaphore; each run has a hard timeout.
/// - Outcomes are persisted through [`JobSource`] before the next tick.
pub const DEDUP_WINDOW_SECS: i64 = 90;

/// Executor the engine plugs in: runs the job's task text, returns the
/// outcome string to persist. Unattended executors must refuse or hold
/// protected actions (no stored approval is ever auto-granted).
#[async_trait::async_trait]
pub trait JobExecutor: Send + Sync {
    async fn execute(&self, job: &StoredJob) -> String;
}

/// Persisted job view (SQLite in production, memory in tests).
#[derive(Debug, Clone)]
pub struct StoredJob {
    pub id: String,
    pub name: String,
    pub schedule: String,
    pub task: String,
    pub enabled: bool,
    pub last_status: String,
    pub last_at: Option<DateTime<Utc>>,
}

pub trait JobSource: Send + Sync {
    fn all(&self) -> Vec<StoredJob>;
    fn record_run(&self, id: &str, status: &str);
}

pub struct Scheduler {
    source: Arc<dyn JobSource>,
    executor: Arc<dyn JobExecutor>,
    in_flight: Mutex<HashSet<String>>,
    sem: tokio::sync::Semaphore,
    timeout: std::time::Duration,
}

impl Scheduler {
    pub fn new(
        source: Arc<dyn JobSource>,
        executor: Arc<dyn JobExecutor>,
        max_concurrency: usize,
        timeout: std::time::Duration,
    ) -> Arc<Self> {
        Arc::new(Self {
            source,
            executor,
            in_flight: Mutex::new(HashSet::new()),
            sem: tokio::sync::Semaphore::new(max_concurrency.max(1)),
            timeout,
        })
    }

    /// Jobs that should start now (pure decision, no side effects).
    pub fn due_jobs(&self, now: &DateTime<Utc>) -> Vec<StoredJob> {
        let flying = self.in_flight.lock().unwrap();
        self.source
            .all()
            .into_iter()
            .filter(|j| {
                j.enabled
                    && !flying.contains(&j.id)
                    && schedule_due(&j.schedule, now, j.last_at.as_ref())
                    && j.last_at
                        .map(|t| (*now - t).num_seconds() >= DEDUP_WINDOW_SECS)
                        .unwrap_or(true)
            })
            .collect()
    }

    /// Dispatch every due job (each in its own task, bounded by the
    /// semaphore and the per-run timeout) and return the started ids.
    /// Outcomes are recorded exactly once per finished run.
    pub async fn tick(self: &Arc<Self>, now: &DateTime<Utc>) -> Vec<String> {
        let mut started = Vec::new();
        for job in self.due_jobs(now) {
            self.in_flight.lock().unwrap().insert(job.id.clone());
            let me = self.clone();
            let id = job.id.clone();
            started.push(id.clone());
            tokio::spawn(async move {
                let _permit = me.sem.acquire().await;
                let outcome = tokio::time::timeout(me.timeout, me.executor.execute(&job))
                    .await
                    .map_err(|_| "timeout".to_string())
                    .unwrap_or_else(|e| e);
                // Truncate runaway output before persisting.
                let outcome: String = outcome.chars().take(2000).collect();
                me.source.record_run(&id, &outcome);
                me.in_flight.lock().unwrap().remove(&id);
            });
        }
        started
    }

    /// Daemon loop: tick every `interval` until the engine's shutdown
    /// broadcast arrives. Returns when cancelled — never outlives Remy.
    pub async fn run(
        self: Arc<Self>,
        interval: std::time::Duration,
        mut shutdown: tokio::sync::broadcast::Receiver<()>,
    ) {
        loop {
            tokio::select! {
                _ = shutdown.recv() => break,
                _ = tokio::time::sleep(interval) => {
                    self.tick(&Utc::now()).await;
                }
            }
        }
    }
}

/// Minimal 5-field cron matcher (minute hour dom month dow).
fn cron_due(expr: &str, now: &DateTime<Utc>) -> bool {
    use chrono::{Datelike, Timelike};
    let f: Vec<&str> = expr.split_whitespace().collect();
    if f.len() != 5 {
        return false;
    }
    let vals = [
        now.minute(),
        now.hour(),
        now.day(),
        now.month(),
        now.weekday().num_days_from_sunday(),
    ];
    let maxs = [60u32, 24, 31, 12, 7];
    for (i, (field, v)) in f.iter().zip(vals.iter()).enumerate() {
        if *field == "*" {
            continue;
        }
        if let Ok(n) = field.parse::<u32>() {
            // sunday 7 == 0
            if i == 4 && n == 7 && *v == 0 {
                continue;
            }
            if n % (maxs[i].max(1)) != v % (maxs[i].max(1)) {
                return false;
            }
        } else {
            return false;
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    struct MemSource {
        jobs: Mutex<Vec<StoredJob>>,
        runs: Mutex<Vec<(String, String)>>,
    }
    impl JobSource for MemSource {
        fn all(&self) -> Vec<StoredJob> {
            self.jobs.lock().unwrap().clone()
        }
        fn record_run(&self, id: &str, status: &str) {
            self.runs.lock().unwrap().push((id.into(), status.into()));
            for j in self.jobs.lock().unwrap().iter_mut() {
                if j.id == id {
                    j.last_status = status.into();
                    j.last_at = Some(Utc::now());
                }
            }
        }
    }
    struct ScriptExecutor {
        log: Mutex<Vec<String>>,
        sleep_ms: u64,
    }
    #[async_trait::async_trait]
    impl JobExecutor for ScriptExecutor {
        async fn execute(&self, job: &StoredJob) -> String {
            if self.sleep_ms > 0 {
                tokio::time::sleep(std::time::Duration::from_millis(self.sleep_ms)).await;
            }
            self.log.lock().unwrap().push(job.id.clone());
            format!("did:{}", job.task)
        }
    }
    fn stored(id: &str, schedule: &str, enabled: bool) -> StoredJob {
        StoredJob {
            id: id.into(),
            name: id.into(),
            schedule: schedule.into(),
            task: format!("task-{id}"),
            enabled,
            last_status: "never".into(),
            last_at: None,
        }
    }

    #[tokio::test]
    async fn tick_dispatches_persists_and_dedups() {
        let past = (Utc::now() - chrono::Duration::minutes(5)).to_rfc3339();
        let src = Arc::new(MemSource {
            jobs: Mutex::new(vec![
                stored("once-due", &format!("once {past}"), true),
                stored("disabled", &format!("once {past}"), false),
            ]),
            runs: Mutex::new(vec![]),
        });
        let exe = Arc::new(ScriptExecutor {
            log: Mutex::new(vec![]),
            sleep_ms: 0,
        });
        let sched = Scheduler::new(
            src.clone(),
            exe.clone(),
            2,
            std::time::Duration::from_secs(30),
        );
        let started = sched.tick(&Utc::now()).await;
        assert_eq!(started, vec!["once-due".to_string()]);
        // Let the spawned run finish, then verify persistence.
        for _ in 0..50 {
            if !src.runs.lock().unwrap().is_empty() {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(20)).await;
        }
        assert_eq!(exe.log.lock().unwrap().len(), 1);
        let ran_once = src.runs.lock().unwrap().first().map(|r| r.1.clone());
        assert!(
            ran_once
                .as_deref()
                .unwrap_or("")
                .contains("did:task-once-due"),
            "got: {ran_once:?}"
        );
        // Second tick: `once` already ran (persisted last_at) + dedup window.
        assert!(sched.tick(&Utc::now()).await.is_empty());
        // A "restart" (fresh scheduler, same source) still does not repeat.
        let sched2 = Scheduler::new(
            src.clone(),
            exe.clone(),
            2,
            std::time::Duration::from_secs(30),
        );
        assert!(sched2.tick(&Utc::now()).await.is_empty());
        assert_eq!(exe.log.lock().unwrap().len(), 1);
    }

    #[tokio::test]
    async fn timeout_and_concurrency_bounds_hold() {
        let past = (Utc::now() - chrono::Duration::minutes(5)).to_rfc3339();
        let src = Arc::new(MemSource {
            jobs: Mutex::new(vec![
                stored("slow", &format!("once {past}"), true),
                stored("slow2", &format!("once {past}"), true),
            ]),
            runs: Mutex::new(vec![]),
        });
        // Executor slower than the scheduler timeout.
        let exe = Arc::new(ScriptExecutor {
            log: Mutex::new(vec![]),
            sleep_ms: 500,
        });
        let sched = Scheduler::new(src.clone(), exe, 2, std::time::Duration::from_millis(100));
        sched.tick(&Utc::now()).await;
        for _ in 0..50 {
            if src.runs.lock().unwrap().len() >= 2 {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(50)).await;
        }
        let runs = src.runs.lock().unwrap();
        assert_eq!(runs.len(), 2);
        assert!(runs.iter().all(|(_, s)| s == "timeout"), "got: {runs:?}");
    }

    #[test]
    fn daily_once_per_day() {
        let s = JobStore::new();
        let now = Utc::now();
        let sched = format!(
            "daily {:02}:{:02}",
            now.format("%H").to_string().parse::<u32>().unwrap(),
            now.format("%M").to_string().parse::<u32>().unwrap()
        );
        let id = s.add("review", &sched, "daily review").unwrap();
        assert_eq!(s.due_now(&now).len(), 1);
        s.mark_run(&id, "ok");
        assert!(s.due_now(&now).is_empty());
        assert!(s.add("bad", "sometimes", "x").is_err());
    }
}
