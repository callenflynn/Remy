//! remy-orchestration: shared execution architecture for planning,
//! multi-agent coordination, routing, budgets, analytics, hybrid memory,
//! learning, plugins, and checkpoint/recovery.
//!
//! All features default OFF where required: orchestration and automatic
//! routing never trigger unless explicitly enabled in config. When OFF,
//! callers use the normal single-agent path with the default model.

pub mod analytics;
pub mod budgets;
pub mod checkpoint;
pub mod coordinator;
pub mod hybrid;
pub mod learning;
pub mod planner;
pub mod plugins;
pub mod routing;
pub mod state;

pub use state::{Run, RunStatus, Task, TaskStatus};
