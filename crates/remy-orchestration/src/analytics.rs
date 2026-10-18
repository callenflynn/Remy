//! Analytics-first data layer: overview cards, heatmap buckets,
//! time-series, and recent activity — all driven by persisted usage events.
//! Rendering lives in the GUI; this module owns queries + bucketing so
//! totals are testable and filters change the underlying query.

use crate::budgets::UsageEvent;
use std::collections::BTreeMap;

#[derive(Debug, Clone)]
pub struct Overview {
    pub tokens: i64,
    pub cost_cents: i64,
    pub cost_estimated: bool,
    pub requests: usize,
    pub avg_latency_ms: i64,
    pub by_model: Vec<(String, i64)>,
    pub by_provider: Vec<(String, i64)>,
}

pub fn overview(events: &[UsageEvent]) -> Overview {
    let tokens: i64 = events
        .iter()
        .map(|e| e.input_tokens + e.output_tokens)
        .sum();
    let cost_cents: i64 = events.iter().map(|e| e.cost_cents).sum();
    let cost_estimated = events.iter().any(|e| e.cost_estimated);
    let requests = events.len();
    let avg_latency_ms = if requests == 0 {
        0
    } else {
        events.iter().map(|e| e.latency_ms).sum::<i64>() / requests as i64
    };
    let mut by_model: BTreeMap<String, i64> = BTreeMap::new();
    let mut by_provider: BTreeMap<String, i64> = BTreeMap::new();
    for e in events {
        *by_model
            .entry(format!("{}/{}", e.provider, e.model))
            .or_insert(0) += e.input_tokens + e.output_tokens;
        *by_provider.entry(e.provider.clone()).or_insert(0) += e.input_tokens + e.output_tokens;
    }
    Overview {
        tokens,
        cost_cents,
        cost_estimated,
        requests,
        avg_latency_ms,
        by_model: by_model.into_iter().collect(),
        by_provider: by_provider.into_iter().collect(),
    }
}

/// GitHub-style heatmap: bucket events per UTC day. `metric` is one of
/// "requests" | "tokens" | "tasks". Empty days are represented as 0 only
/// when the caller passes the full date range — this function returns the
/// sparse counts and [`fill_range`] expands them.
pub fn heatmap(
    events: &[UsageEvent],
    metric: &str,
    task_events: &[(String, String)],
) -> BTreeMap<String, i64> {
    let mut map: BTreeMap<String, i64> = BTreeMap::new();
    match metric {
        "tasks" => {
            for (day, _) in task_events {
                *map.entry(day.clone()).or_insert(0) += 1;
            }
        }
        "tokens" => {
            for e in events {
                let day = e.created_at.format("%Y-%m-%d").to_string();
                *map.entry(day).or_insert(0) += e.input_tokens + e.output_tokens;
            }
        }
        _ => {
            // "requests" default
            for e in events {
                let day = e.created_at.format("%Y-%m-%d").to_string();
                *map.entry(day).or_insert(0) += 1;
            }
        }
    }
    map
}

/// Expand sparse counts across [start, end] inclusive (YYYY-MM-DD, UTC).
/// Empty days are 0 — accurately represented, never omitted.
pub fn fill_range(sparse: &BTreeMap<String, i64>, start: &str, end: &str) -> Vec<(String, i64)> {
    let mut out = Vec::new();
    let mut cur = start.to_string();
    while cur.as_str() <= end {
        out.push((cur.clone(), *sparse.get(&cur).unwrap_or(&0)));
        cur = next_day(&cur);
        if out.len() > 366 {
            break;
        }
    }
    out
}

fn next_day(day: &str) -> String {
    // day is YYYY-MM-DD; advance via chrono to handle month edges.
    if let Ok(d) = chrono::NaiveDate::parse_from_str(day, "%Y-%m-%d") {
        (d + chrono::Days::new(1)).format("%Y-%m-%d").to_string()
    } else {
        day.to_string()
    }
}

/// Time-series of tokens + cost per day, sorted.
pub fn time_series(events: &[UsageEvent]) -> Vec<(String, i64, i64)> {
    let mut map: BTreeMap<String, (i64, i64)> = BTreeMap::new();
    for e in events {
        let day = e.created_at.format("%Y-%m-%d").to_string();
        let v = map.entry(day).or_insert((0, 0));
        v.0 += e.input_tokens + e.output_tokens;
        v.1 += e.cost_cents;
    }
    map.into_iter().map(|(k, (t, c))| (k, t, c)).collect()
}

/// Filter events by provider/model/date range. Changing filters changes the
/// underlying result set (GUI binds directly to this).
pub fn filter_events<'a>(
    events: &'a [UsageEvent],
    provider: Option<&str>,
    model: Option<&str>,
    start: Option<&str>,
    end: Option<&str>,
) -> Vec<&'a UsageEvent> {
    events
        .iter()
        .filter(|e| {
            if let Some(p) = provider {
                if e.provider != p {
                    return false;
                }
            }
            if let Some(m) = model {
                if e.model != m {
                    return false;
                }
            }
            let day = e.created_at.format("%Y-%m-%d").to_string();
            if let Some(s) = start {
                if day.as_str() < s {
                    return false;
                }
            }
            if let Some(en) = end {
                if day.as_str() > en {
                    return false;
                }
            }
            true
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::{DateTime, Utc};

    fn ev(day: &str, tokens: i64) -> UsageEvent {
        let dt: DateTime<Utc> = format!("{day}T12:00:00Z").parse().unwrap();
        let mut e = UsageEvent::new("c", "r", "t", "a", "openai", "m", tokens, 0);
        e.created_at = dt;
        e
    }

    #[test]
    fn heatmap_buckets_and_empty_days() {
        let events = vec![
            ev("2026-01-05", 10),
            ev("2026-01-05", 5),
            ev("2026-01-07", 3),
        ];
        let sparse = heatmap(&events, "requests", &[]);
        assert_eq!(sparse.get("2026-01-05"), Some(&2));
        assert_eq!(sparse.get("2026-01-06"), None);
        let filled = fill_range(&sparse, "2026-01-05", "2026-01-07");
        assert_eq!(
            filled,
            vec![
                ("2026-01-05".to_string(), 2),
                ("2026-01-06".to_string(), 0),
                ("2026-01-07".to_string(), 1),
            ]
        );
        let tok = heatmap(&events, "tokens", &[]);
        assert_eq!(tok.get("2026-01-05"), Some(&15));
    }

    #[test]
    fn filters_change_results() {
        let mut a = ev("2026-01-05", 10);
        a.provider = "openai".into();
        let mut b = ev("2026-01-06", 10);
        b.provider = "anthropic".into();
        let events = vec![a, b];
        assert_eq!(
            filter_events(&events, Some("openai"), None, None, None).len(),
            1
        );
        assert_eq!(
            filter_events(&events, None, None, Some("2026-01-06"), Some("2026-01-06")).len(),
            1
        );
    }

    #[test]
    fn empty_state_is_zeroed() {
        let o = overview(&[]);
        assert_eq!(o.tokens, 0);
        assert_eq!(o.requests, 0);
        assert!(time_series(&[]).is_empty());
    }
}
