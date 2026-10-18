//! Productivity tools: tasks, plans, progress, session search, summaries.

use super::{str_arg, Tool, ToolCtx, ToolDef};
use anyhow::Result;
use std::collections::HashMap;
use std::sync::{Arc, Mutex};

#[derive(Debug, Clone)]
struct Task {
    title: String,
    done: bool,
}

#[derive(Debug, Default)]
struct State {
    tasks: HashMap<String, Task>,
    plan: Vec<String>,
}

pub struct ProductivityTools {
    state: Arc<Mutex<State>>,
}

impl ProductivityTools {
    pub fn all() -> Vec<Arc<dyn Tool>> {
        let s = Arc::new(Self {
            state: Arc::new(Mutex::new(State::default())),
        });
        vec![
            Arc::new(TaskOp {
                st: s.state.clone(),
            }),
            Arc::new(PlanOp {
                st: s.state.clone(),
            }),
        ]
    }
}

struct TaskOp {
    st: Arc<Mutex<State>>,
}
#[async_trait::async_trait]
impl Tool for TaskOp {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "tasks".into(),
            description: "Task list: {op: add|done|list, title?}".into(),
            parameters: serde_json::json!({"type":"object","properties":{"op":{"type":"string"},"title":{"type":"string"}}}),
            needs_approval: false,
            timeout_secs: 10,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let op = args.get("op").and_then(|v| v.as_str()).unwrap_or("list");
        let mut st = self.st.lock().unwrap();
        match op {
            "add" => {
                let t = str_arg(&args, "title")?;
                let id = format!("t{}", st.tasks.len() + 1);
                st.tasks.insert(
                    id.clone(),
                    Task {
                        title: t,
                        done: false,
                    },
                );
                Ok(format!("added {id}"))
            }
            "done" => {
                let t = str_arg(&args, "title")?;
                let id = st
                    .tasks
                    .iter()
                    .find(|(_, task)| task.title == t)
                    .map(|(id, _)| id.clone())
                    .ok_or_else(|| anyhow::anyhow!("task not found"))?;
                st.tasks.get_mut(&id).unwrap().done = true;
                Ok(format!("done {id}"))
            }
            _ => Ok(st
                .tasks
                .iter()
                .map(|(id, t)| format!("{} [{}] {}", id, if t.done { "x" } else { " " }, t.title))
                .collect::<Vec<_>>()
                .join("\n")),
        }
    }
}

struct PlanOp {
    st: Arc<Mutex<State>>,
}
#[async_trait::async_trait]
impl Tool for PlanOp {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "plan".into(),
            description: "Plan progress: {op: set|get|report, steps?}".into(),
            parameters: serde_json::json!({"type":"object","properties":{"op":{"type":"string"},"steps":{"type":"array"}}}),
            needs_approval: false,
            timeout_secs: 10,
        }
    }
    async fn run(&self, args: serde_json::Value, _ctx: &ToolCtx) -> Result<String> {
        let op = args.get("op").and_then(|v| v.as_str()).unwrap_or("get");
        let mut st = self.st.lock().unwrap();
        match op {
            "set" => {
                st.plan = args
                    .get("steps")
                    .and_then(|v| v.as_array())
                    .cloned()
                    .unwrap_or_default()
                    .iter()
                    .filter_map(|v| v.as_str().map(|s| s.to_string()))
                    .collect();
                Ok(format!("plan set ({} steps)", st.plan.len()))
            }
            "report" => Ok(format!(
                "tasks done: {}/{}; plan steps: {}",
                st.tasks.values().filter(|t| t.done).count(),
                st.tasks.len(),
                st.plan.len()
            )),
            _ => Ok(st.plan.join("\n")),
        }
    }
}
