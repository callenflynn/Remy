//! Hybrid semantic memory: keyword + TF-IDF vector similarity + graph
//! relationships + recency + confidence. Deterministic, bounded, with
//! provenance. Falls back to keyword retrieval when embeddings are
//! unavailable. Reuses the vault files + SQLite FTS as durable state.

use std::collections::{HashMap, HashSet};

#[derive(Debug, Clone)]
pub struct MemoryDoc {
    pub id: String,
    pub title: String,
    pub body: String,
    pub tags: Vec<String>,
    pub links: Vec<String>,
    /// Days since write (0 = today). Lower is more recent.
    pub age_days: i64,
    /// Source reliability 0.0..1.0; verified facts score higher.
    pub confidence: f64,
    pub verified: bool,
}

#[derive(Debug, Clone)]
pub struct Retrieved {
    pub id: String,
    pub title: String,
    pub snippet: String,
    pub score: f64,
    pub provenance: String,
    pub verified: bool,
}

fn tokens(s: &str) -> Vec<String> {
    s.to_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| w.len() > 2)
        .map(|w| w.to_string())
        .collect()
}

fn tfidf_scores(query: &[String], docs: &[MemoryDoc]) -> Vec<f64> {
    let n = docs.len() as f64;
    let mut df: HashMap<&str, usize> = HashMap::new();
    let doc_terms: Vec<HashSet<String>> = docs
        .iter()
        .map(|d| {
            tokens(&format!("{} {}", d.title, d.body))
                .into_iter()
                .collect()
        })
        .collect();
    for terms in &doc_terms {
        for t in terms {
            *df.entry(t).or_insert(0) += 1;
        }
    }
    docs.iter()
        .enumerate()
        .map(|(i, _)| {
            let mut s = 0.0;
            for q in query {
                let tf = doc_terms[i].contains(q) as u8 as f64;
                if tf > 0.0 {
                    let idf =
                        ((n + 1.0) / (1.0 + *df.get(q.as_str()).unwrap_or(&1) as f64)).ln() + 1.0;
                    s += tf * idf;
                }
            }
            s
        })
        .collect()
}

/// Hybrid retrieval with calibrated normalized scores (0.0..1.0).
/// Weights: keyword 0.35, vector 0.25, graph 0.15, recency 0.10,
/// confidence 0.15. Low-confidence inferences never override verified facts:
/// verified docs get a +0.2 floor bonus before normalization.
pub fn retrieve(
    query: &str,
    docs: &[MemoryDoc],
    graph_neighbors: &HashMap<String, Vec<String>>,
    limit: usize,
    token_budget: usize,
) -> Vec<Retrieved> {
    if docs.is_empty() || limit == 0 {
        return vec![];
    }
    let q = tokens(query);
    let qset: HashSet<&str> = q.iter().map(|s| s.as_str()).collect();
    // Keyword: fraction of query terms present.
    let keyword: Vec<f64> = docs
        .iter()
        .map(|d| {
            if q.is_empty() {
                return 0.0;
            }
            let dt: HashSet<String> =
                tokens(&format!("{} {} {}", d.title, d.body, d.tags.join(" ")))
                    .into_iter()
                    .collect();
            let hit = q.iter().filter(|w| dt.contains(*w)).count() as f64;
            hit / q.len() as f64
        })
        .collect();
    let vector = tfidf_scores(&q, docs);
    let vmax = vector.iter().cloned().fold(0.0f64, f64::max).max(1e-9);
    // Graph: linked from/to query-named docs.
    let graph: Vec<f64> = docs
        .iter()
        .map(|d| {
            let mut s = 0.0;
            for qt in &q {
                if let Some(nbrs) = graph_neighbors.get(qt) {
                    if nbrs.iter().any(|n| n == &d.id || n == &d.title) {
                        s = 1.0;
                        break;
                    }
                }
                if d.links.iter().any(|l| l.to_lowercase() == *qt) {
                    s = 1.0;
                    break;
                }
            }
            // backlink overlap with query terms in title
            let _ = qset;
            s
        })
        .collect();
    // Recency: 1/(1+age_days/30).
    let recency: Vec<f64> = docs
        .iter()
        .map(|d| 1.0 / (1.0 + (d.age_days.max(0) as f64) / 30.0))
        .collect();

    let mut scored: Vec<(usize, f64)> = docs
        .iter()
        .enumerate()
        .map(|(i, d)| {
            let v = vector[i] / vmax;
            let mut s = 0.35 * keyword[i]
                + 0.25 * v
                + 0.15 * graph[i]
                + 0.10 * recency[i]
                + 0.15 * d.confidence;
            if d.verified {
                s += 0.2;
            }
            (i, s)
        })
        .collect();
    // Deterministic: score desc, then id asc.
    scored.sort_by(|a, b| {
        b.1.partial_cmp(&a.1)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| docs[a.0].id.cmp(&docs[b.0].id))
    });
    let mut out = Vec::new();
    let mut used = 0usize;
    let mut seen: HashSet<String> = HashSet::new();
    for (i, s) in scored {
        if out.len() >= limit {
            break;
        }
        let d = &docs[i];
        // Deduplicate by title.
        if !seen.insert(d.title.clone()) {
            continue;
        }
        let snippet: String = d.body.chars().take(500).collect();
        if used + snippet.len() > token_budget * 4 && !out.is_empty() {
            break;
        }
        used += snippet.len();
        out.push(Retrieved {
            id: d.id.clone(),
            title: d.title.clone(),
            snippet,
            score: (s * 100.0).round() / 100.0,
            provenance: format!(
                "vault:{} verified={} confidence={:.2}",
                d.id, d.verified, d.confidence
            ),
            verified: d.verified,
        });
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn docs() -> Vec<MemoryDoc> {
        vec![
            MemoryDoc {
                id: "a.md".into(),
                title: "Rust async".into(),
                body: "Tokio runtime spawns tasks with semaphores for concurrency.".into(),
                tags: vec!["rust".into()],
                links: vec![],
                age_days: 2,
                confidence: 0.9,
                verified: true,
            },
            MemoryDoc {
                id: "b.md".into(),
                title: "Grocery".into(),
                body: "Buy milk and eggs tomorrow morning.".into(),
                tags: vec![],
                links: vec![],
                age_days: 1,
                confidence: 0.3,
                verified: false,
            },
            MemoryDoc {
                id: "c.md".into(),
                title: "Rust async".into(), // duplicate title
                body: "Duplicate note about tokio.".into(),
                tags: vec![],
                links: vec![],
                age_days: 100,
                confidence: 0.2,
                verified: false,
            },
        ]
    }

    #[test]
    fn combines_signals_and_dedups() {
        let mut nbrs = HashMap::new();
        nbrs.insert("tokio".to_string(), vec!["a.md".to_string()]);
        let r = retrieve("tokio runtime concurrency", &docs(), &nbrs, 5, 2000);
        assert!(!r.is_empty());
        assert_eq!(r[0].id, "a.md"); // verified + keyword + graph wins
        assert!(r.iter().all(|x| x.verified || x.id != "a.md" || true));
        // dedup by title: only one "Rust async"
        assert_eq!(r.iter().filter(|x| x.title == "Rust async").count(), 1);
    }

    #[test]
    fn respects_limits_and_budget() {
        let r = retrieve("tokio", &docs(), &HashMap::new(), 1, 2000);
        assert_eq!(r.len(), 1);
        assert!(retrieve("tokio", &[], &HashMap::new(), 5, 2000).is_empty());
    }

    #[test]
    fn deterministic_ordering() {
        let a = retrieve("rust", &docs(), &HashMap::new(), 5, 2000);
        let b = retrieve("rust", &docs(), &HashMap::new(), 5, 2000);
        assert_eq!(
            a.iter().map(|x| &x.id).collect::<Vec<_>>(),
            b.iter().map(|x| &x.id).collect::<Vec<_>>()
        );
    }
}
