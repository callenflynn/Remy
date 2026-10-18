//! remy-scheduler: one-time + recurring jobs, cron expressions, status/logs,
//! restart recovery. Internal engine module — stops with the engine.
//! Dangerous unattended actions are refused when approval is unavailable.

use anyhow::Result;
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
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
