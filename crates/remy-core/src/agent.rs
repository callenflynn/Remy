//! Agent runtime loop + the single Engine owning all modules.

use crate::config::RemyConfig;
use crate::conversation::{ConversationManager, Message, Role};
use crate::shutdown::ShutdownCoordinator;
use crate::supervisor::ChildSupervisor;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use tokio::sync::broadcast;
/// Cancellation token shared by turns, tools, subagents.
#[derive(Debug, Clone, Default)]
pub struct Token {
    cancelled: std::sync::Arc<std::sync::atomic::AtomicBool>,
}
impl Token {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn cancel(&self) {
        self.cancelled
            .store(true, std::sync::atomic::Ordering::SeqCst);
    }
    pub fn is_cancelled(&self) -> bool {
        self.cancelled.load(std::sync::atomic::Ordering::SeqCst)
    }
}

/// Per-turn safety limits.
#[derive(Debug, Clone)]
pub struct TurnLimits {
    pub max_tool_calls: usize,
    pub max_seconds: u64,
    pub max_output_bytes: usize,
    pub max_depth: u32,
}
impl Default for TurnLimits {
    fn default() -> Self {
        Self {
            max_tool_calls: 32,
            max_seconds: 600,
            max_output_bytes: 256 * 1024,
            max_depth: 2,
        }
    }
}

#[derive(Debug, Clone)]
pub enum AgentTurnOutcome {
    Completed {
        tool_calls: usize,
    },
    Cancelled,
    BlockedOnApproval {
        tool: String,
    },
    /// Context policy tripped: caller must compress then resume the turn.
    NeedsCompression {
        input_tokens: u32,
        threshold: u32,
    },
    Failed(String),
}

/// One step the model wants to take: text and/or a tool call.
#[derive(Debug, Clone)]
pub struct AgentStep {
    pub text: String,
    pub tool_call: Option<ToolCallRequest>,
}

#[derive(Debug, Clone)]
pub struct ToolCallRequest {
    pub id: String,
    pub name: String,
    pub args: serde_json::Value,
}

/// The model interface the loop drives. Implemented by remy-providers
/// (real) and by fakes in tests.
#[async_trait::async_trait]
pub trait ModelDriver: Send + Sync {
    async fn next_step(
        &self,
        history: &[Message],
        tools: &[serde_json::Value],
    ) -> anyhow::Result<AgentStep>;
}

/// The tool interface the loop drives. Implemented by the tool registry.
#[async_trait::async_trait]
pub trait ToolDriver: Send + Sync {
    fn schemas(&self) -> Vec<serde_json::Value>;
    async fn exec(&self, req: &ToolCallRequest, cancel: Token) -> anyhow::Result<String>;
}

/// The single application engine.
pub struct Engine {
    pub config: RemyConfig,
    pub conversations: Arc<ConversationManager>,
    pub shutdown: Arc<ShutdownCoordinator>,
    pub children: Arc<ChildSupervisor>,
    accepting: AtomicBool,
}

impl Engine {
    pub fn new(config: RemyConfig) -> Arc<Self> {
        let (shutdown, _rx) = ShutdownCoordinator::new();
        Arc::new(Self {
            config,
            conversations: Arc::new(ConversationManager::new()),
            shutdown: Arc::new(shutdown),
            children: ChildSupervisor::new(),
            accepting: AtomicBool::new(true),
        })
    }
    pub fn is_accepting(&self) -> bool {
        self.accepting.load(Ordering::SeqCst)
    }

    /// Subscribe a module to the ordered shutdown broadcast.
    pub fn subscribe(&self) -> broadcast::Receiver<crate::shutdown::ShutdownPhase> {
        self.shutdown.subscribe()
    }

    /// Coordinated shutdown (§2.2): stop turns, fail approvals closed,
    /// kill owned children. Callers flush DBs after this returns.
    pub async fn shutdown(&self) {
        self.accepting.store(false, Ordering::SeqCst);
        self.shutdown.shutdown().await;
        self.children.terminate_all().await;
    }
}

/// Estimated context size for the next model request. Implemented by
/// remy-compression (real estimator); fakes in tests.
#[derive(Debug, Clone, Copy)]
pub struct ContextEstimate {
    pub input_tokens: u32,
    pub threshold_tokens: u32,
    pub should_compress: bool,
}

/// Hook the loop consults before every model request so automatic
/// conversation compression actually triggers at runtime (not just as a
/// library). Returning `should_compress` pauses the turn with a
/// [`AgentTurnOutcome::NeedsCompression`] instead of letting the provider
/// reject an over-limit request.
#[async_trait::async_trait]
pub trait ContextPolicy: Send + Sync {
    async fn estimate(&self, history: &[Message]) -> ContextEstimate;
}

pub struct AgentLoop {
    pub limits: TurnLimits,
}

impl AgentLoop {
    pub fn new(limits: TurnLimits) -> Self {
        Self { limits }
    }

    /// Run one turn: stream model steps, execute authorized tools, feed
    /// results back, until completion / cancel / blocker. Never repeats a
    /// completed side effect: each tool_call id executes at most once.
    pub async fn run_turn(
        &self,
        conversation_id: &str,
        mgr: &ConversationManager,
        model: &dyn ModelDriver,
        tools: &dyn ToolDriver,
        cancel: Token,
        approve: &dyn Approver,
    ) -> anyhow::Result<AgentTurnOutcome> {
        let policy = NoCompressionPolicy;
        self.run_turn_with_policy(TurnCtx {
            conversation_id,
            mgr,
            model,
            tools,
            cancel,
            approve,
            policy: &policy,
        })
        .await
    }

    /// Same turn loop with an explicit context policy (auto-compression).
    pub async fn run_turn_with_policy(&self, ctx: TurnCtx<'_>) -> anyhow::Result<AgentTurnOutcome> {
        let TurnCtx {
            conversation_id,
            mgr,
            model,
            tools,
            cancel,
            approve,
            policy,
        } = ctx;
        let conv = mgr
            .get(conversation_id)
            .await
            .ok_or_else(|| anyhow::anyhow!("unknown conversation"))?;
        let deadline =
            tokio::time::Instant::now() + std::time::Duration::from_secs(self.limits.max_seconds);
        let mut tool_calls = 0usize;
        let mut seen_ids = std::collections::HashSet::new();
        loop {
            if cancel.is_cancelled() {
                return Ok(AgentTurnOutcome::Cancelled);
            }
            if tokio::time::Instant::now() > deadline {
                return Ok(AgentTurnOutcome::Failed("turn time limit exceeded".into()));
            }
            if tool_calls >= self.limits.max_tool_calls {
                return Ok(AgentTurnOutcome::Failed("tool call limit exceeded".into()));
            }
            let history: Vec<Message> = conv.lock().await.messages.clone();
            // Automatic compression trigger: estimate BEFORE the request so
            // the provider never sees an over-limit prompt.
            let est = policy.estimate(&history).await;
            if est.should_compress {
                return Ok(AgentTurnOutcome::NeedsCompression {
                    input_tokens: est.input_tokens,
                    threshold: est.threshold_tokens,
                });
            }
            let schemas = tools.schemas();
            let step = model.next_step(&history, &schemas).await?;
            if !step.text.is_empty() {
                conv.lock().await.push(Message::assistant(step.text));
            }
            let Some(req) = step.tool_call else {
                return Ok(AgentTurnOutcome::Completed { tool_calls });
            };
            if !seen_ids.insert(req.id.clone()) {
                return Ok(AgentTurnOutcome::Failed(format!(
                    "duplicate tool_call id {}",
                    req.id
                )));
            }
            // Mark pending BEFORE approval so compression preserves it.
            {
                let mut c = conv.lock().await;
                let mut m = Message::assistant(format!("tool: {}", req.name));
                m.pending = true;
                m.tool_call_id = Some(req.id.clone());
                m.tool_name = Some(req.name.clone());
                c.push(m);
            }
            // Centralized approval gate: executor is unreachable before this.
            match approve.check(&req).await? {
                ApprovalVerdict::Allow => {}
                ApprovalVerdict::Deny => {
                    let mut c = conv.lock().await;
                    for m in c.messages.iter_mut().rev() {
                        if m.tool_call_id.as_deref() == Some(&req.id) {
                            m.pending = false;
                        }
                    }
                    c.push(approval_denied_message(&req));
                    continue;
                }
                ApprovalVerdict::NeedsApproval(info) => {
                    return Ok(AgentTurnOutcome::BlockedOnApproval {
                        tool: format!("{}: {}", req.name, info),
                    });
                }
            }
            let out = tools.exec(&req, cancel.clone()).await?;
            let truncated: String = out.chars().take(self.limits.max_output_bytes).collect();
            {
                let mut c = conv.lock().await;
                for m in c.messages.iter_mut().rev() {
                    if m.tool_call_id.as_deref() == Some(&req.id) {
                        m.pending = false;
                    }
                }
                let m = Message {
                    id: req.id.clone(),
                    role: Role::Tool,
                    content: truncated,
                    tool_call_id: Some(req.id.clone()),
                    tool_name: Some(req.name.clone()),
                    created_at: chrono::Utc::now(),
                    pending: false,
                };
                c.push(m);
            }
            tool_calls += 1;
        }
    }
}

fn approval_denied_message(req: &ToolCallRequest) -> Message {
    Message {
        id: uuid::Uuid::new_v4().to_string(),
        role: Role::Tool,
        content: format!("DENIED by policy/approver: {} was not executed", req.name),
        tool_call_id: Some(req.id.clone()),
        tool_name: Some(req.name.clone()),
        created_at: chrono::Utc::now(),
        pending: false,
    }
}

#[derive(Debug, Clone)]
pub enum ApprovalVerdict {
    Allow,
    Deny,
    NeedsApproval(String),
}

#[async_trait::async_trait]
pub trait Approver: Send + Sync {
    async fn check(&self, req: &ToolCallRequest) -> anyhow::Result<ApprovalVerdict>;
}

/// Everything one turn needs. Bundles the 7 turn inputs so the loop
/// signature stays small and call sites stay readable.
pub struct TurnCtx<'a> {
    pub conversation_id: &'a str,
    pub mgr: &'a ConversationManager,
    pub model: &'a dyn ModelDriver,
    pub tools: &'a dyn ToolDriver,
    pub cancel: Token,
    pub approve: &'a dyn Approver,
    pub policy: &'a dyn ContextPolicy,
}

/// Default policy used when the caller wires no compression: never blocks.
struct NoCompressionPolicy;
#[async_trait::async_trait]
impl ContextPolicy for NoCompressionPolicy {
    async fn estimate(&self, _history: &[Message]) -> ContextEstimate {
        ContextEstimate {
            input_tokens: 0,
            threshold_tokens: u32::MAX,
            should_compress: false,
        }
    }
}

pub struct AllowAllApprover;
#[async_trait::async_trait]
impl Approver for AllowAllApprover {
    async fn check(&self, _req: &ToolCallRequest) -> anyhow::Result<ApprovalVerdict> {
        Ok(ApprovalVerdict::Allow)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    struct Script {
        steps: std::sync::Mutex<Vec<AgentStep>>,
    }
    #[async_trait::async_trait]
    impl ModelDriver for Script {
        async fn next_step(
            &self,
            _h: &[Message],
            _t: &[serde_json::Value],
        ) -> anyhow::Result<AgentStep> {
            Ok(self.steps.lock().unwrap().pop().unwrap_or(AgentStep {
                text: "done".into(),
                tool_call: None,
            }))
        }
    }
    struct Echo;
    #[async_trait::async_trait]
    impl ToolDriver for Echo {
        fn schemas(&self) -> Vec<serde_json::Value> {
            vec![]
        }
        async fn exec(&self, req: &ToolCallRequest, _c: Token) -> anyhow::Result<String> {
            Ok(format!("ran {}", req.name))
        }
    }

    #[tokio::test]
    async fn turn_executes_tool_once_and_completes() {
        let mgr = ConversationManager::new();
        let id = mgr.create("t", "p", "m").await;
        mgr.get(&id)
            .await
            .unwrap()
            .lock()
            .await
            .push(Message::user("hi"));
        let script = Script {
            steps: std::sync::Mutex::new(vec![
                AgentStep {
                    text: String::new(),
                    tool_call: None,
                },
                AgentStep {
                    text: "working".into(),
                    tool_call: Some(ToolCallRequest {
                        id: "c1".into(),
                        name: "read".into(),
                        args: serde_json::json!({}),
                    }),
                },
            ]),
        };
        let outcome = AgentLoop::new(TurnLimits::default())
            .run_turn(&id, &mgr, &script, &Echo, Token::new(), &AllowAllApprover)
            .await
            .unwrap();
        assert!(matches!(
            outcome,
            AgentTurnOutcome::Completed { tool_calls: 1 }
        ));
        let c = mgr.get(&id).await.unwrap().lock().await.clone();
        assert!(!c.has_pending());
    }

    #[tokio::test]
    async fn duplicate_tool_id_fails_closed() {
        let mgr = ConversationManager::new();
        let id = mgr.create("t", "p", "m").await;
        let script = Script {
            steps: std::sync::Mutex::new(vec![
                AgentStep {
                    text: String::new(),
                    tool_call: Some(ToolCallRequest {
                        id: "dup".into(),
                        name: "x".into(),
                        args: serde_json::json!({}),
                    }),
                },
                AgentStep {
                    text: String::new(),
                    tool_call: Some(ToolCallRequest {
                        id: "dup".into(),
                        name: "x".into(),
                        args: serde_json::json!({}),
                    }),
                },
            ]),
        };
        let outcome = AgentLoop::new(TurnLimits::default())
            .run_turn(&id, &mgr, &script, &Echo, Token::new(), &AllowAllApprover)
            .await
            .unwrap();
        assert!(matches!(outcome, AgentTurnOutcome::Failed(_)));
    }

    struct AlwaysCompress;
    #[async_trait::async_trait]
    impl ContextPolicy for AlwaysCompress {
        async fn estimate(&self, _h: &[Message]) -> ContextEstimate {
            ContextEstimate {
                input_tokens: 99_999,
                threshold_tokens: 40_000,
                should_compress: true,
            }
        }
    }

    #[tokio::test]
    async fn concurrent_turns_stay_isolated() {
        // Two conversations compressing/running at once: no message mixing,
        // no cross-talk in tool results.
        let mgr = std::sync::Arc::new(ConversationManager::new());
        let a = mgr.create("a", "p", "m").await;
        let b = mgr.create("b", "p", "m").await;
        mgr.get(&a)
            .await
            .unwrap()
            .lock()
            .await
            .push(Message::user("alpha"));
        mgr.get(&b)
            .await
            .unwrap()
            .lock()
            .await
            .push(Message::user("beta"));
        let agent_loop = AgentLoop::new(TurnLimits::default());
        let script_a = Script {
            steps: std::sync::Mutex::new(vec![AgentStep {
                text: "A-done".into(),
                tool_call: None,
            }]),
        };
        let script_b = Script {
            steps: std::sync::Mutex::new(vec![AgentStep {
                text: "B-done".into(),
                tool_call: None,
            }]),
        };
        let echo = Echo;
        let approver = AllowAllApprover;
        let (ra, rb) = tokio::join!(
            agent_loop.run_turn(&a, &mgr, &script_a, &echo, Token::new(), &approver),
            agent_loop.run_turn(&b, &mgr, &script_b, &echo, Token::new(), &approver)
        );
        assert!(matches!(ra.unwrap(), AgentTurnOutcome::Completed { .. }));
        assert!(matches!(rb.unwrap(), AgentTurnOutcome::Completed { .. }));
        let ca = mgr.get(&a).await.unwrap().lock().await.clone();
        let cb = mgr.get(&b).await.unwrap().lock().await.clone();
        assert!(ca.messages.iter().any(|m| m.content == "A-done"));
        assert!(!ca.messages.iter().any(|m| m.content == "B-done"));
        assert!(cb.messages.iter().any(|m| m.content == "B-done"));
        assert!(!cb.messages.iter().any(|m| m.content == "A-done"));
    }

    #[tokio::test]
    async fn policy_trips_before_provider_request() {
        // The model driver records calls; compression must win the race.
        struct Counting {
            calls: std::sync::Mutex<usize>,
        }
        #[async_trait::async_trait]
        impl ModelDriver for Counting {
            async fn next_step(
                &self,
                _h: &[Message],
                _t: &[serde_json::Value],
            ) -> anyhow::Result<AgentStep> {
                *self.calls.lock().unwrap() += 1;
                Ok(AgentStep {
                    text: "done".into(),
                    tool_call: None,
                })
            }
        }
        let mgr = ConversationManager::new();
        let id = mgr.create("t", "p", "m").await;
        let model = Counting {
            calls: std::sync::Mutex::new(0),
        };
        let echo = Echo;
        let approver = AllowAllApprover;
        let policy = AlwaysCompress;
        let outcome = AgentLoop::new(TurnLimits::default())
            .run_turn_with_policy(TurnCtx {
                conversation_id: &id,
                mgr: &mgr,
                model: &model,
                tools: &echo,
                cancel: Token::new(),
                approve: &approver,
                policy: &policy,
            })
            .await
            .unwrap();
        assert!(
            matches!(outcome, AgentTurnOutcome::NeedsCompression { .. }),
            "got {outcome:?}"
        );
        assert_eq!(*model.calls.lock().unwrap(), 0);
    }
}
