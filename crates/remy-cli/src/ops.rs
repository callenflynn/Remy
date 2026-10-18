//! CLI operations for orchestration, routing, dashboard, learning,
//! plugins, and recovery. Every command calls the real engine/store
//! layers — no UI-only state.

use anyhow::{Context, Result};
use std::path::Path;

pub fn data_db() -> std::path::PathBuf {
    let base = std::env::var("HOME")
        .or_else(|_| std::env::var("USERPROFILE"))
        .unwrap_or_else(|_| ".".into());
    Path::new(&base)
        .join(".local")
        .join("share")
        .join("remy")
        .join("remy.sqlite3")
}

fn load_cfg(p: &Path) -> remy_core::RemyConfig {
    remy_core::RemyConfig::load(p).unwrap_or_default()
}

fn routing_cfg(cfg: &remy_core::RemyConfig) -> remy_orchestration::routing::RoutingConfig {
    let rules = cfg
        .routing
        .rules
        .iter()
        .filter_map(|r| {
            remy_orchestration::routing::TaskCategory::parse(&r.category).map(|cat| {
                remy_orchestration::routing::ModelRule::new(cat, &r.provider, &r.model, r.priority)
            })
        })
        .collect();
    remy_orchestration::routing::RoutingConfig {
        default_provider: cfg.main.provider.clone(),
        default_model: cfg.main.model.clone(),
        rules,
        auto_routing: cfg.routing.auto_routing,
        caps: Default::default(),
        fallbacks: vec![],
        max_failovers: cfg.routing.max_failovers,
    }
}

/// `remy dashboard [--provider P] [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--metric requests|tokens|tasks]`
pub fn dashboard(
    cfg_path: &Path,
    provider: Option<&str>,
    from: Option<&str>,
    to: Option<&str>,
    metric: &str,
) -> Result<()> {
    let _cfg = load_cfg(cfg_path);
    let store = remy_store::Store::open(&data_db())?;
    let days = store.usage_by_day(from, to)?;
    if days.is_empty() {
        println!("no usage yet — run a chat first. Empty dashboard (no fabricated numbers).");
        return Ok(());
    }
    let (tokens, cents, reqs) = store.usage_totals()?;
    let filtered_tokens: i64 = days.iter().map(|(_, t, _, _)| *t).sum();
    println!("tokens={filtered_tokens} (lifetime tokens={tokens}) cost={cents}c requests={reqs}");
    println!("metric={metric}");
    // Heatmap: date -> value for the selected metric.
    let end = to.unwrap_or_else(|| days.last().map(|d| d.0.as_str()).unwrap_or(""));
    let start = from.unwrap_or_else(|| days.first().map(|d| d.0.as_str()).unwrap_or(""));
    println!("heatmap {start}..{end}:");
    for (day, t, c, n) in &days {
        let v = match metric {
            "tokens" => *t,
            "cost" => *c,
            _ => *n,
        };
        if provider.is_some() {
            // Provider filter changes the query: re-query per provider is
            // out of scope for the file-backed store summary; note it.
            println!("{day} {v} (provider filter applies to per-request view)");
        } else {
            println!("{day} {v}");
        }
    }
    // Recent activity: conversations + interrupted runs.
    for (id, title, _, _) in store.list_conversations()?.into_iter().take(5) {
        println!("conv {id} {title}");
    }
    for (id, goal) in store.interrupted_runs()?.into_iter().take(5) {
        println!("run {id} interrupted: {goal}");
    }
    Ok(())
}

/// `remy route <text> [--category CAT] [--needs-tools] [--needs-long]`
pub fn route(
    cfg_path: &Path,
    text: &str,
    category: Option<&str>,
    needs_tools: bool,
    needs_long: bool,
) -> Result<()> {
    let cfg = load_cfg(cfg_path);
    let rc = routing_cfg(&cfg);
    let cat = category.and_then(remy_orchestration::routing::TaskCategory::parse);
    let d = rc
        .select(
            text,
            cat,
            cfg.routing.allow_explicit_when_off,
            needs_tools,
            needs_long,
        )
        .map_err(|e| anyhow::anyhow!("{e}"))?;
    println!(
        "provider={} model={} category={} reason={}",
        d.provider,
        d.model,
        d.category.as_str(),
        d.reason
    );
    Ok(())
}

/// `remy orchestrate status|enable|disable`
pub fn orchestrate(cfg_path: &Path, op: &str) -> Result<()> {
    let mut cfg = load_cfg(cfg_path);
    match op {
        "status" => {
            println!(
                "orchestration enabled={} max_parallel={} max_tasks={}",
                cfg.orchestration.enabled,
                cfg.orchestration.max_parallel,
                cfg.orchestration.max_tasks
            );
            let store = remy_store::Store::open(&data_db())?;
            for (id, goal) in store.interrupted_runs()? {
                println!("interrupted {id}: {goal}");
            }
        }
        "enable" => {
            cfg.orchestration.enabled = true;
            cfg.save(cfg_path)?;
            println!("orchestration enabled (default was OFF)");
        }
        "disable" => {
            cfg.orchestration.enabled = false;
            cfg.save(cfg_path)?;
            println!("orchestration disabled — new chats use single-agent path");
        }
        _ => anyhow::bail!("usage: orchestrate <status|enable|disable>"),
    }
    Ok(())
}

/// `remy learn list|revert`
pub fn learn(op: &str) -> Result<()> {
    let store = remy_store::Store::open(&data_db())?;
    match op {
        "list" => {
            let lessons = store.list_lessons()?;
            if lessons.is_empty() {
                println!("no learned lessons yet");
            }
            for (id, summary, on) in lessons {
                println!("{} [{}] {}", id, if on { "on" } else { "off" }, summary);
            }
        }
        _ => anyhow::bail!("usage: learn <list> (enable/disable/delete in GUI settings)"),
    }
    Ok(())
}

/// `remy plugins list|validate <dir>`
pub fn plugins(op: &str, arg: Option<&str>) -> Result<()> {
    match op {
        "list" => {
            let store = remy_store::Store::open(&data_db())?;
            let rows = store.list_plugins()?;
            if rows.is_empty() {
                println!("no plugins installed");
            }
            for (n, v, s) in rows {
                println!("{n} v{v} [{s}]");
            }
        }
        "validate" => {
            let dir = arg.ok_or_else(|| anyhow::anyhow!("usage: plugins validate <dir>"))?;
            let text = std::fs::read_to_string(Path::new(dir).join("manifest.json"))
                .with_context(|| format!("read {dir}/manifest.json"))?;
            let m: remy_orchestration::plugins::Manifest = serde_json::from_str(&text)?;
            remy_orchestration::plugins::validate_manifest(&m, Path::new(dir), &[])?;
            println!("manifest valid: {} v{}", m.name, m.version);
        }
        _ => anyhow::bail!("usage: plugins <list|validate>"),
    }
    Ok(())
}

/// `remy recover list|show <run>|resume <run>`
pub fn recover(op: &str, arg: Option<&str>) -> Result<()> {
    let store = remy_store::Store::open(&data_db())?;
    match op {
        "list" => {
            let runs = store.interrupted_runs()?;
            if runs.is_empty() {
                println!("no interrupted runs");
            }
            for (id, goal) in runs {
                let tasks = store.list_tasks(&id)?;
                println!("{id}: {goal} ({} tasks)", tasks.len());
            }
        }
        "show" => {
            let id = arg.ok_or_else(|| anyhow::anyhow!("usage: recover show <run>"))?;
            let body = store
                .latest_checkpoint(id)?
                .ok_or_else(|| anyhow::anyhow!("no checkpoint for {id}"))?;
            let cp = remy_orchestration::checkpoint::Checkpoint::deserialize(&body)?;
            println!(
                "run {} plan v{}: {} tasks, {} completed, {}c spent",
                cp.run_id,
                cp.plan_version,
                cp.tasks.len(),
                cp.completed().len(),
                cp.budget_spent_cents
            );
            for t in &cp.tasks {
                println!("- {} [{:?}] {}", t.title, t.status, t.evidence);
            }
        }
        "resume" => {
            let id = arg.ok_or_else(|| anyhow::anyhow!("usage: recover resume <run>"))?;
            let body = store
                .latest_checkpoint(id)?
                .ok_or_else(|| anyhow::anyhow!("no checkpoint for {id}"))?;
            // Validate before claiming resumable; corrupt fails safe here.
            let cp = remy_orchestration::checkpoint::Checkpoint::deserialize(&body)?;
            println!(
                "resumable: {} pending tasks from checkpoint v{} (re-run via orchestrate; side-effecting tasks need confirmation)",
                cp.tasks
                    .iter()
                    .filter(|t| !matches!(
                        t.status,
                        remy_orchestration::state::TaskStatus::Succeeded
                    ))
                    .count(),
                cp.plan_version
            );
        }
        _ => anyhow::bail!("usage: recover <list|show|resume>"),
    }
    Ok(())
}
