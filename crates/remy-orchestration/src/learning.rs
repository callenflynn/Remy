//! Inspectable, reversible task learning. Observed outcomes are stored
//! separately from inferred lessons. Only verified evidence (tests passed,
//! operations confirmed) promotes to verified success. Small samples never
//! auto-create universal rules, and learning never changes the user's
//! default model, assignments, permissions, or policies.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TaskOutcome {
    pub id: String,
    pub category: String,
    pub context: String,
    pub approach: String,
    pub provider: String,
    pub model: String,
    pub tools: Vec<String>,
    pub succeeded: bool,
    /// Verified evidence, e.g. "cargo test: 42/42 passed".
    pub evidence: String,
    pub verified: bool,
    pub failure_cause: String,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub latency_ms: i64,
    pub created_at: DateTime<Utc>,
}

impl TaskOutcome {
    pub fn new(category: &str, approach: &str, provider: &str, model: &str) -> Self {
        Self {
            id: uuid::Uuid::new_v4().to_string(),
            category: category.into(),
            context: String::new(),
            approach: approach.into(),
            provider: provider.into(),
            model: model.into(),
            tools: vec![],
            succeeded: false,
            evidence: String::new(),
            verified: false,
            failure_cause: String::new(),
            input_tokens: 0,
            output_tokens: 0,
            latency_ms: 0,
            created_at: Utc::now(),
        }
    }

    /// Strong success requires verified evidence, not just "done".
    pub fn is_verified_success(&self) -> bool {
        self.succeeded && self.verified && !self.evidence.trim().is_empty()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Lesson {
    pub id: String,
    pub summary: String,
    pub category: String,
    /// Supporting outcome ids (provenance).
    pub supporting: Vec<String>,
    pub confidence: f64,
    pub enabled: bool,
    pub created_at: DateTime<Utc>,
    pub superseded_by: Option<String>,
}

#[derive(Debug, Default)]
pub struct LearningStore {
    pub outcomes: Vec<TaskOutcome>,
    pub lessons: Vec<Lesson>,
    /// Prior snapshots for revert (bounded).
    history: Vec<Vec<Lesson>>,
}

impl LearningStore {
    pub fn new() -> Self {
        Self::default()
    }

    /// Record an outcome. Bounded: identical low-value failures dedup.
    pub fn record(&mut self, o: TaskOutcome) {
        // Skip exact-duplicate unverified failures to avoid log spam.
        if !o.verified {
            let dup = self.outcomes.iter().any(|e| {
                e.category == o.category
                    && e.approach == o.approach
                    && e.failure_cause == o.failure_cause
            });
            if dup {
                return;
            }
        }
        self.outcomes.push(o);
        // Cap at 1000 outcomes.
        if self.outcomes.len() > 1000 {
            self.outcomes.remove(0);
        }
    }

    /// Suggest lessons from accumulated evidence. Requires >=3 verified
    /// successes with the same (category, approach) before proposing —
    /// small samples never become universal rules.
    pub fn suggest(&self) -> Vec<Lesson> {
        use std::collections::HashMap;
        let mut groups: HashMap<(String, String), Vec<&TaskOutcome>> = HashMap::new();
        for o in &self.outcomes {
            if o.is_verified_success() {
                groups
                    .entry((o.category.clone(), o.approach.clone()))
                    .or_default()
                    .push(o);
            }
        }
        groups
            .into_iter()
            .filter(|(_, v)| v.len() >= 3)
            .map(|((cat, app), v)| Lesson {
                id: uuid::Uuid::new_v4().to_string(),
                summary: format!("{cat}: {app} succeeded {}x (verified)", v.len()),
                category: cat,
                supporting: v.iter().map(|o| o.id.clone()).collect(),
                confidence: (v.len() as f64 / 10.0).min(0.9),
                enabled: false, // lessons start disabled; user enables
                created_at: Utc::now(),
                superseded_by: None,
            })
            .collect()
    }

    pub fn apply_lesson(&mut self, lesson: Lesson) {
        self.history.push(self.lessons.clone());
        if self.history.len() > 10 {
            self.history.remove(0);
        }
        self.lessons.push(lesson);
    }

    pub fn set_enabled(&mut self, id: &str, on: bool) -> bool {
        if let Some(l) = self.lessons.iter_mut().find(|l| l.id == id) {
            l.enabled = on;
            true
        } else {
            false
        }
    }

    pub fn delete(&mut self, id: &str) -> bool {
        let n = self.lessons.len();
        self.lessons.retain(|l| l.id != id);
        n != self.lessons.len()
    }

    /// Revert to the prior lesson set. Returns false when no history.
    pub fn revert(&mut self) -> bool {
        if let Some(prev) = self.history.pop() {
            self.lessons = prev;
            true
        } else {
            false
        }
    }

    /// Human-readable inspection.
    pub fn inspect(&self) -> String {
        let mut s = format!(
            "outcomes={} lessons={}\n",
            self.outcomes.len(),
            self.lessons.len()
        );
        for l in &self.lessons {
            s.push_str(&format!(
                "- [{}] {} (conf {:.2}, support {})\n",
                if l.enabled { "on" } else { "off" },
                l.summary,
                l.confidence,
                l.supporting.len()
            ));
        }
        s
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn verified(cat: &str, app: &str) -> TaskOutcome {
        let mut o = TaskOutcome::new(cat, app, "openai", "m");
        o.succeeded = true;
        o.verified = true;
        o.evidence = "cargo test: 10/10 passed".into();
        o
    }

    #[test]
    fn unverified_not_promoted() {
        let mut o = TaskOutcome::new("coding", "a", "p", "m");
        o.succeeded = true;
        o.verified = false;
        assert!(!o.is_verified_success());
        let mut v = verified("coding", "a");
        assert!(v.is_verified_success());
        v.evidence.clear();
        assert!(!v.is_verified_success());
    }

    #[test]
    fn needs_three_verified_before_lesson() {
        let mut s = LearningStore::new();
        s.record(verified("coding", "tdd"));
        s.record(verified("coding", "tdd"));
        assert!(s.suggest().is_empty());
        s.record(verified("coding", "tdd"));
        let lessons = s.suggest();
        assert_eq!(lessons.len(), 1);
        assert!(!lessons[0].enabled); // disabled by default
    }

    #[test]
    fn inspect_disable_delete_revert() {
        let mut s = LearningStore::new();
        for _ in 0..3 {
            s.record(verified("c", "a"));
        }
        let l = s.suggest().pop().unwrap();
        let id = l.id.clone();
        s.apply_lesson(l);
        assert!(s.set_enabled(&id, true));
        assert!(s.inspect().contains("[on]"));
        assert!(s.revert());
        assert!(s.inspect().contains("lessons=0"));
        // delete path
        for _ in 0..3 {
            s.record(verified("c", "b"));
        }
        let l2 = s.suggest().pop().unwrap();
        let id2 = l2.id.clone();
        s.apply_lesson(l2);
        assert!(s.delete(&id2));
    }

    #[test]
    fn dedups_identical_failures() {
        let mut s = LearningStore::new();
        for _ in 0..5 {
            let mut o = TaskOutcome::new("c", "a", "p", "m");
            o.failure_cause = "timeout".into();
            s.record(o);
        }
        assert_eq!(s.outcomes.len(), 1);
    }
}
