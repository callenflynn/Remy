//! remy-core: single engine owning every subsystem lifecycle.

pub mod agent;
pub mod config;
pub mod conversation;
pub mod shutdown;
pub mod supervisor;

pub use agent::{
    AgentLoop, AgentStep, AgentTurnOutcome, AllowAllApprover, ApprovalVerdict, Approver,
    ContextEstimate, ContextPolicy, Engine, ModelDriver, Token, ToolCallRequest, ToolDriver,
    TurnCtx, TurnLimits,
};
pub use config::RemyConfig;
pub use conversation::{Conversation, ConversationManager, Message, Role};
pub use shutdown::{ShutdownCoordinator, ShutdownPhase};
pub use supervisor::ChildSupervisor;
