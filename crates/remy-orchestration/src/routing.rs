//! Unified model selection: default model + per-category rules +
//! optional automatic routing (default OFF) + bounded observable failover.
//!
//! Category names match the spec. Provider/model identifiers are never
//! hardcoded: rules store user-configured strings validated at use time.

use serde::{Deserialize, Serialize};
use std::collections::HashMap;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TaskCategory {
    General,
    Coding,
    Review,
    Creative,
    Docs,
    Research,
    Planning,
    Testing,
    LongContext,
}

impl TaskCategory {
    pub fn all() -> &'static [TaskCategory] {
        &[
            TaskCategory::General,
            TaskCategory::Coding,
            TaskCategory::Review,
            TaskCategory::Creative,
            TaskCategory::Docs,
            TaskCategory::Research,
            TaskCategory::Planning,
            TaskCategory::Testing,
            TaskCategory::LongContext,
        ]
    }
    pub fn as_str(self) -> &'static str {
        match self {
            TaskCategory::General => "general",
            TaskCategory::Coding => "coding",
            TaskCategory::Review => "review",
            TaskCategory::Creative => "creative",
            TaskCategory::Docs => "docs",
            TaskCategory::Research => "research",
            TaskCategory::Planning => "planning",
            TaskCategory::Testing => "testing",
            TaskCategory::LongContext => "long_context",
        }
    }
    pub fn parse(s: &str) -> Option<Self> {
        match s.to_lowercase().as_str() {
            "general" | "chat" => Some(TaskCategory::General),
            "coding" | "code" | "implementation" => Some(TaskCategory::Coding),
            "review" | "audit" | "auditing" => Some(TaskCategory::Review),
            "creative" | "writing" => Some(TaskCategory::Creative),
            "docs" | "documentation" | "email" => Some(TaskCategory::Docs),
            "research" => Some(TaskCategory::Research),
            "planning" | "coordination" => Some(TaskCategory::Planning),
            "testing" | "verification" | "test" => Some(TaskCategory::Testing),
            "long_context" | "long-context" | "longcontext" => Some(TaskCategory::LongContext),
            _ => None,
        }
    }
}

/// One explicit user rule: category -> provider/model with priority.
/// Lower priority number wins; ties keep config order.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ModelRule {
    pub category: TaskCategory,
    pub provider: String,
    pub model: String,
    pub priority: u32,
}

impl ModelRule {
    pub fn new(category: TaskCategory, provider: &str, model: &str, priority: u32) -> Self {
        Self {
            category,
            provider: provider.into(),
            model: model.into(),
            priority,
        }
    }
}

#[derive(Debug, Clone)]
pub struct Capability {
    pub tools: bool,
    pub streaming: bool,
    pub long_context: bool,
}

impl Default for Capability {
    fn default() -> Self {
        Self {
            tools: true,
            streaming: true,
            long_context: false,
        }
    }
}

#[derive(Debug, Clone)]
pub struct RoutingConfig {
    /// Default provider/model for ordinary chats.
    pub default_provider: String,
    pub default_model: String,
    /// Explicit per-category rules.
    pub rules: Vec<ModelRule>,
    /// Automatic routing master switch. Default OFF.
    pub auto_routing: bool,
    /// Known capabilities by "provider/model" key; unknown = conservative.
    pub caps: HashMap<String, Capability>,
    /// Priority-ordered fallback models for failover.
    pub fallbacks: Vec<(String, String)>,
    /// Max failover attempts (bounded).
    pub max_failovers: u32,
}

impl Default for RoutingConfig {
    fn default() -> Self {
        Self {
            default_provider: "openai".into(),
            default_model: "gpt-4o".into(),
            rules: vec![],
            auto_routing: false,
            caps: HashMap::new(),
            fallbacks: vec![],
            max_failovers: 2,
        }
    }
}

#[derive(Debug, Clone)]
pub struct RoutingDecision {
    pub provider: String,
    pub model: String,
    pub reason: String,
    pub category: TaskCategory,
    pub failovers: Vec<String>,
}

/// Keyword classifier: deterministic, testable. Used only when
/// auto_routing is ON; when OFF the default is always returned.
pub fn classify(text: &str) -> TaskCategory {
    let low = text.to_lowercase();
    // Order matters: specific signals before generic.
    if low.contains("audit") || low.contains("review") {
        return TaskCategory::Review;
    }
    if low.contains("test") || low.contains("verify") || low.contains("spec") {
        return TaskCategory::Testing;
    }
    if low.contains("plan") || low.contains("coordinate") || low.contains("delegate") {
        return TaskCategory::Planning;
    }
    if low.contains("research") || low.contains("investigate") || low.contains("compare") {
        return TaskCategory::Research;
    }
    if low.contains("doc") || low.contains("email") || low.contains("readme") {
        return TaskCategory::Docs;
    }
    if low.contains("poem")
        || low.contains("story")
        || low.contains("creative")
        || low.contains("novel")
    {
        return TaskCategory::Creative;
    }
    if low.contains("refactor")
        || low.contains("implement")
        || low.contains("code")
        || low.contains("function")
        || low.contains("bug")
        || low.contains("compile")
    {
        return TaskCategory::Coding;
    }
    if low.len() > 8000 {
        return TaskCategory::LongContext;
    }
    TaskCategory::General
}

fn rule_for(rules: &[ModelRule], cat: TaskCategory) -> Option<&ModelRule> {
    rules
        .iter()
        .filter(|r| r.category == cat)
        .min_by_key(|r| r.priority)
}

fn caps_key(provider: &str, model: &str) -> String {
    format!("{}/{}", provider.to_lowercase(), model.to_lowercase())
}

impl RoutingConfig {
    /// Select provider/model for a task. Records reason always.
    /// When auto_routing is OFF: default, unless `explicit_category` names
    /// a category with a configured rule AND `allow_explicit` is true
    /// (settings make this interaction unambiguous).
    pub fn select(
        &self,
        task_text: &str,
        explicit_category: Option<TaskCategory>,
        allow_explicit: bool,
        needs_tools: bool,
        needs_long_context: bool,
    ) -> Result<RoutingDecision, String> {
        // Explicit rule path (works even with auto OFF, when enabled in settings).
        if let Some(cat) = explicit_category {
            if allow_explicit {
                if let Some(rule) = rule_for(&self.rules, cat) {
                    self.check_eligible(
                        &rule.provider,
                        &rule.model,
                        needs_tools,
                        needs_long_context,
                    )?;
                    return Ok(RoutingDecision {
                        provider: rule.provider.clone(),
                        model: rule.model.clone(),
                        reason: format!(
                            "explicit {} rule (priority {})",
                            cat.as_str(),
                            rule.priority
                        ),
                        category: cat,
                        failovers: vec![],
                    });
                }
            }
        }
        if !self.auto_routing {
            return Ok(RoutingDecision {
                provider: self.default_provider.clone(),
                model: self.default_model.clone(),
                reason: "automatic routing OFF: default model".into(),
                category: TaskCategory::General,
                failovers: vec![],
            });
        }
        // Auto ON: classify, prefer category rule, else default.
        let cat = explicit_category.unwrap_or_else(|| classify(task_text));
        if let Some(rule) = rule_for(&self.rules, cat) {
            match self.check_eligible(&rule.provider, &rule.model, needs_tools, needs_long_context)
            {
                Ok(()) => {
                    return Ok(RoutingDecision {
                        provider: rule.provider.clone(),
                        model: rule.model.clone(),
                        reason: format!(
                            "auto routing: {} matched {} rule (priority {})",
                            cat.as_str(),
                            cat.as_str(),
                            rule.priority
                        ),
                        category: cat,
                        failovers: vec![],
                    })
                }
                Err(e) => {
                    // Ineligible rule: fall through to default with reason.
                    return Ok(RoutingDecision {
                        provider: self.default_provider.clone(),
                        model: self.default_model.clone(),
                        reason: format!(
                            "auto routing: {} rule {}/{} ineligible ({e}); default",
                            cat.as_str(),
                            rule.provider,
                            rule.model
                        ),
                        category: cat,
                        failovers: vec![],
                    });
                }
            }
        }
        Ok(RoutingDecision {
            provider: self.default_provider.clone(),
            model: self.default_model.clone(),
            reason: format!("auto routing: no {} rule; default", cat.as_str()),
            category: cat,
            failovers: vec![],
        })
    }

    fn check_eligible(
        &self,
        provider: &str,
        model: &str,
        needs_tools: bool,
        needs_long_context: bool,
    ) -> Result<(), String> {
        if provider.trim().is_empty() || model.trim().is_empty() {
            return Err("empty provider/model".into());
        }
        // Missing credentials produce actionable errors (env name derived
        // from provider when no custom binding is known here).
        let key_env = default_key_env(provider);
        if let Some(env) = key_env {
            if std::env::var(env).unwrap_or_default().is_empty() {
                return Err(format!("missing credential env {env}"));
            }
        }
        if let Some(caps) = self.caps.get(&caps_key(provider, model)) {
            if needs_tools && !caps.tools {
                return Err(format!("{model} lacks tool-call support"));
            }
            if needs_long_context && !caps.long_context {
                return Err(format!("{model} lacks long-context support"));
            }
        }
        // Unknown capability = conservative allow (explicitly marked unknown
        // by the caller via reason string when needed).
        Ok(())
    }
}

fn default_key_env(provider: &str) -> Option<&'static str> {
    match provider.to_lowercase().as_str() {
        "openai" => Some("OPENAI_API_KEY"),
        "anthropic" => Some("ANTHROPIC_API_KEY"),
        _ => None,
    }
}

/// Bounded failover: try candidates in order, at most max_failovers
/// follow-ups after the first attempt. Never retries after a partial
/// response combined with a side effect (caller passes
/// `side_effect_done=true` to force stop).
pub async fn failover<F, Fut>(
    candidates: &[(String, String)],
    max_failovers: u32,
    side_effect_done: bool,
    mut attempt: F,
) -> Result<(String, String, Vec<String>), String>
where
    F: FnMut(&str, &str) -> Fut,
    Fut: std::future::Future<Output = Result<(), String>>,
{
    if candidates.is_empty() {
        return Err("no eligible fallback exists".into());
    }
    let mut tried = Vec::new();
    let limit = (1 + max_failovers as usize).min(candidates.len());
    for (p, m) in candidates.iter().take(limit) {
        tried.push(format!("{p}/{m}"));
        match attempt(p, m).await {
            Ok(()) => return Ok((p.clone(), m.clone(), tried)),
            Err(e) => {
                let last = tried.join(", ");
                // Do not silently switch after a partial response + side
                // effect: surface immediately.
                if side_effect_done {
                    return Err(format!(
                        "provider {p}/{m} failed after side effect ({e}); not failing over (tried: {last})"
                    ));
                }
                if tried.len() >= limit {
                    return Err(format!("all candidates failed (tried: {last}): {e}"));
                }
            }
        }
    }
    Err(format!(
        "all candidates failed (tried: {})",
        tried.join(", ")
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cfg() -> RoutingConfig {
        RoutingConfig {
            default_provider: "openai".into(),
            default_model: "gpt-4o".into(),
            rules: vec![
                ModelRule::new(TaskCategory::Creative, "acme", "dream-1", 1),
                ModelRule::new(TaskCategory::Coding, "acme", "code-1", 5),
                ModelRule::new(TaskCategory::Coding, "acme", "code-2", 1),
            ],
            auto_routing: false,
            caps: HashMap::new(),
            fallbacks: vec![],
            max_failovers: 2,
        }
    }

    #[test]
    fn off_uses_default() {
        let c = cfg();
        let d = c
            .select("write a poem about rust", None, false, false, false)
            .unwrap();
        assert_eq!(d.model, "gpt-4o");
        assert!(d.reason.contains("OFF"));
    }

    #[test]
    fn explicit_rule_selects_priority() {
        let c = cfg();
        let d = c
            .select("x", Some(TaskCategory::Coding), true, false, false)
            .unwrap();
        // priority 1 wins over priority 5
        assert_eq!(d.model, "code-2");
        assert!(d.reason.contains("explicit"));
    }

    #[test]
    fn auto_on_classifies_and_falls_back() {
        let mut c = cfg();
        c.auto_routing = true;
        let d = c
            .select("please audit this auth module", None, false, false, false)
            .unwrap();
        // no review rule configured -> default with category recorded
        assert_eq!(d.category, TaskCategory::Review);
        assert_eq!(d.model, "gpt-4o");
    }

    #[test]
    fn missing_creds_actionable() {
        std::env::remove_var("OPENAI_API_KEY");
        let mut c = cfg();
        c.auto_routing = true;
        c.rules = vec![ModelRule::new(TaskCategory::Review, "openai", "audit-1", 1)];
        let d = c.select("audit this", None, false, false, false).unwrap();
        // ineligible rule -> default with reason naming the cause
        assert!(d.reason.contains("missing credential") || d.reason.contains("default"));
    }

    #[tokio::test]
    async fn failover_bounded_and_safe() {
        let cands = vec![
            ("a".to_string(), "m1".to_string()),
            ("b".to_string(), "m2".to_string()),
        ];
        // first fails, second succeeds
        let mut calls = 0;
        let r = failover(&cands, 2, false, |_, _| {
            calls += 1;
            let n = calls;
            async move {
                if n == 1 {
                    Err("transient 429".to_string())
                } else {
                    Ok(())
                }
            }
        })
        .await
        .unwrap();
        assert_eq!(r.1, "m2");
        assert_eq!(r.2.len(), 2);
        // side effect done: no silent switch
        let e = failover(&cands, 2, true, |_, _| async { Err("boom".to_string()) })
            .await
            .unwrap_err();
        assert!(e.contains("after side effect"));
    }
}
