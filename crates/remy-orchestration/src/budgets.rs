//! Token budgets + usage accounting at the provider/request boundary.
//! Subagents, retries, and replans count toward the same parent budget.
//! Unknown usage/pricing is explicit and conservative.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UsageEvent {
    pub id: String,
    pub conversation_id: String,
    pub run_id: String,
    pub task_id: String,
    pub agent_id: String,
    pub provider: String,
    pub model: String,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub cached_tokens: i64,
    pub reasoning_tokens: i64,
    /// True when tokens/cost are estimated rather than provider-reported.
    pub estimated: bool,
    pub estimate_source: String,
    pub cost_cents: i64,
    pub cost_estimated: bool,
    pub latency_ms: i64,
    pub outcome: String,
    pub retries: u32,
    pub created_at: DateTime<Utc>,
}

impl UsageEvent {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        conv: &str,
        run: &str,
        task: &str,
        agent: &str,
        provider: &str,
        model: &str,
        input: i64,
        output: i64,
    ) -> Self {
        Self {
            id: uuid::Uuid::new_v4().to_string(),
            conversation_id: conv.into(),
            run_id: run.into(),
            task_id: task.into(),
            agent_id: agent.into(),
            provider: provider.into(),
            model: model.into(),
            input_tokens: input,
            output_tokens: output,
            cached_tokens: 0,
            reasoning_tokens: 0,
            estimated: false,
            estimate_source: String::new(),
            cost_cents: 0,
            cost_estimated: true,
            latency_ms: 0,
            outcome: "ok".into(),
            retries: 0,
            created_at: Utc::now(),
        }
    }

    pub fn estimated_cost_label(&self) -> String {
        if self.cost_estimated {
            format!("~{}c (estimated)", self.cost_cents)
        } else {
            format!("{}c", self.cost_cents)
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BudgetConfig {
    pub run_max_cents: i64,
    pub conversation_max_cents: i64,
    pub agent_max_cents: i64,
    pub request_max_cents: i64,
    /// Warn at this fraction of a hard limit (0.0..1.0).
    pub warn_fraction: f64,
}

impl Default for BudgetConfig {
    fn default() -> Self {
        Self {
            run_max_cents: 0, // 0 = unlimited
            conversation_max_cents: 0,
            agent_max_cents: 0,
            request_max_cents: 0,
            warn_fraction: 0.8,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BudgetVerdict {
    Ok,
    Warn(String),
    Deny(String),
}

/// Sum events for a scope. Caller filters by run/conv/agent.
pub fn sum_cost(events: &[UsageEvent]) -> i64 {
    events.iter().map(|e| e.cost_cents).sum()
}

/// Check remaining budget BEFORE starting expensive work. Hard limits stop
/// new work; warnings are advisory. Unknown cost is treated as non-zero:
/// when `cost_estimated` and no pricing is known, callers must pass a
/// conservative `assumed_cents` floor.
pub fn check_budget(
    cfg: &BudgetConfig,
    scope: &str,
    spent_cents: i64,
    proposed_cents: i64,
) -> BudgetVerdict {
    let limit = match scope {
        "run" => cfg.run_max_cents,
        "conversation" => cfg.conversation_max_cents,
        "agent" => cfg.agent_max_cents,
        "request" => cfg.request_max_cents,
        _ => 0,
    };
    if limit <= 0 {
        return BudgetVerdict::Ok;
    }
    if spent_cents + proposed_cents > limit {
        return BudgetVerdict::Deny(format!(
            "{scope} budget exhausted: spent {spent_cents}c + {proposed_cents}c > {limit}c"
        ));
    }
    let frac = (spent_cents + proposed_cents) as f64 / limit as f64;
    if frac >= cfg.warn_fraction {
        return BudgetVerdict::Warn(format!(
            "{scope} budget {spent_cents}c/{limit}c ({:.0}%)",
            frac * 100.0
        ));
    }
    BudgetVerdict::Ok
}

/// Aggregate totals by day (UTC) for charts/heatmap. Returns sorted
/// (date, tokens, cents, requests).
pub fn aggregate_by_day(events: &[UsageEvent]) -> Vec<(String, i64, i64, usize)> {
    use std::collections::BTreeMap;
    let mut map: BTreeMap<String, (i64, i64, usize)> = BTreeMap::new();
    for e in events {
        let day = e.created_at.format("%Y-%m-%d").to_string();
        let v = map.entry(day).or_insert((0, 0, 0));
        v.0 += e.input_tokens + e.output_tokens;
        v.1 += e.cost_cents;
        v.2 += 1;
    }
    map.into_iter().map(|(k, (t, c, n))| (k, t, c, n)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn budgets_gate_expensive_work() {
        let cfg = BudgetConfig {
            run_max_cents: 100,
            warn_fraction: 0.8,
            ..Default::default()
        };
        assert_eq!(check_budget(&cfg, "run", 10, 10), BudgetVerdict::Ok);
        assert!(matches!(
            check_budget(&cfg, "run", 75, 10),
            BudgetVerdict::Warn(_)
        ));
        assert!(matches!(
            check_budget(&cfg, "run", 95, 10),
            BudgetVerdict::Deny(_)
        ));
        // unlimited when 0
        let free = BudgetConfig::default();
        assert_eq!(check_budget(&free, "run", 99999, 99999), BudgetVerdict::Ok);
    }

    #[test]
    fn aggregation_matches_fixtures() {
        let day1: DateTime<Utc> = "2026-01-05T12:00:00Z".parse().unwrap();
        let mut a = UsageEvent::new("c", "r", "t", "a", "openai", "m", 100, 50);
        a.created_at = day1;
        a.cost_cents = 3;
        let mut b = UsageEvent::new("c", "r", "t", "a", "openai", "m", 10, 10);
        b.created_at = day1;
        b.cost_cents = 1;
        let agg = aggregate_by_day(&[a, b]);
        assert_eq!(agg.len(), 1);
        assert_eq!(agg[0].1, 170);
        assert_eq!(agg[0].2, 4);
        assert_eq!(agg[0].3, 2);
    }

    #[test]
    fn estimated_cost_labeled() {
        let mut e = UsageEvent::new("c", "r", "t", "a", "p", "m", 1, 1);
        e.cost_cents = 5;
        e.cost_estimated = true;
        assert!(e.estimated_cost_label().contains("estimated"));
        e.cost_estimated = false;
        assert!(!e.estimated_cost_label().contains("estimated"));
    }
}
