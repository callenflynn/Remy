//! Native Iced renderer over the shared engine. No agent state lives here:
//! every action goes through [`crate::GuiEngine`] (same runtime the TUI
//! uses), approvals resolve through the central queue, and the transcript
//! is the persisted conversation history.

use super::{ApprovalView, ConvView, DashboardView, GuiEngine, MsgView, OrchSettings, StatusView};
use iced::widget::{button, checkbox, column, container, row, scrollable, text, text_input};
use iced::{Element, Length, Subscription, Task};
use std::sync::Arc;

pub fn run(engine: Arc<dyn GuiEngine>) -> iced::Result {
    iced::application(
        {
            let engine = engine.clone();
            move || {
                let mut app = App::new(engine.clone());
                let task = app.refresh_all();
                (app, task)
            }
        },
        App::update,
        App::view,
    )
    .title("Remy")
    .subscription(App::subscription)
    .run()
}

struct App {
    engine: Arc<dyn GuiEngine>,
    convs: Vec<ConvView>,
    active: Option<String>,
    history: Vec<MsgView>,
    approvals: Vec<ApprovalView>,
    status: Option<StatusView>,
    dashboard: Option<DashboardView>,
    orch: Option<OrchSettings>,
    input: String,
    rename: String,
    /// Primary agent name: None = loading, Some("") = first launch
    /// (naming required before chatting).
    agent_name: Option<String>,
    name_input: String,
    notice: String,
    working: bool,
    show_settings: bool,
    set_provider: String,
    set_model: String,
    /// Channel switch staged after a downgrade warning (confirm sends it
    /// again with confirmation; nothing is installed either way).
    pending_channel: Option<String>,
}

#[derive(Debug, Clone)]
enum Message {
    ConvsLoaded(Result<Vec<ConvView>, String>),
    HistoryLoaded(Result<Vec<MsgView>, String>),
    ApprovalsLoaded(Result<Vec<ApprovalView>, String>),
    StatusLoaded(Result<StatusView, String>),
    Tick,
    InputChanged(String),
    RenameChanged(String),
    Send,
    Sent(Result<String, String>),
    Select(String),
    NewChat,
    ChatCreated(Result<String, String>),
    DeleteActive,
    Deleted(Result<(), String>),
    RenameActive,
    Renamed(Result<(), String>),
    Approve(String),
    Deny(String),
    Decided(Result<(), String>),
    Continue,
    ToggleSettings,
    CompressionToggled(bool),
    SettingChanged,
    ProviderChanged(String),
    ModelChanged(String),
    ApplyModel,
    ModelApplied(Result<(), String>),
    ChannelSwitch(String),
    ChannelSwitched(Result<String, String>),
    ConfirmChannelSwitch,
    CheckUpdates,
    UpdatesChecked(Result<String, String>),
    DashboardLoaded(Result<DashboardView, String>),
    OrchLoaded(Result<OrchSettings, String>),
    OrchToggled(bool),
    RoutingToggled(bool),
    NameLoaded(Result<String, String>),
    NameInputChanged(String),
    SaveName,
    NameSaved(Result<(), String>),
    Refresh,
}

impl App {
    fn new(engine: Arc<dyn GuiEngine>) -> Self {
        Self {
            engine,
            convs: vec![],
            active: None,
            history: vec![],
            approvals: vec![],
            status: None,
            input: String::new(),
            rename: String::new(),
            notice: String::from("starting…"),
            working: false,
            show_settings: false,
            set_provider: String::new(),
            set_model: String::new(),
            pending_channel: None,
            dashboard: None,
            orch: None,
            agent_name: None,
            name_input: String::new(),
        }
    }

    fn refresh_all(&mut self) -> Task<Message> {
        Task::batch(vec![
            self.load_convs(),
            self.load_history(),
            self.load_approvals(),
            self.load_status(),
            self.load_dashboard(),
            self.load_orch(),
            self.load_name(),
        ])
    }

    fn load_convs(&self) -> Task<Message> {
        let e = self.engine.clone();
        Task::perform(
            async move { e.convs().await.map_err(|e| e.to_string()) },
            Message::ConvsLoaded,
        )
    }

    fn load_history(&self) -> Task<Message> {
        let e = self.engine.clone();
        let id = self.active.clone();
        Task::perform(
            async move {
                match id {
                    Some(id) => e.history(&id).await.map_err(|e| e.to_string()),
                    None => Ok(vec![]),
                }
            },
            Message::HistoryLoaded,
        )
    }

    fn load_approvals(&self) -> Task<Message> {
        let e = self.engine.clone();
        Task::perform(
            async move { e.approvals().await.map_err(|e| e.to_string()) },
            Message::ApprovalsLoaded,
        )
    }

    fn load_status(&self) -> Task<Message> {
        let e = self.engine.clone();
        Task::perform(
            async move { e.status().await.map_err(|e| e.to_string()) },
            Message::StatusLoaded,
        )
    }

    fn load_dashboard(&self) -> Task<Message> {
        let e = self.engine.clone();
        Task::perform(
            async move {
                e.dashboard("requests", None, None)
                    .await
                    .map_err(|e| e.to_string())
            },
            Message::DashboardLoaded,
        )
    }

    fn load_orch(&self) -> Task<Message> {
        let e = self.engine.clone();
        Task::perform(
            async move { e.orch_settings().await.map_err(|e| e.to_string()) },
            Message::OrchLoaded,
        )
    }

    fn load_name(&self) -> Task<Message> {
        let e = self.engine.clone();
        Task::perform(
            async move { e.agent_name().await.map_err(|e| e.to_string()) },
            Message::NameLoaded,
        )
    }

    fn update(&mut self, message: Message) -> Task<Message> {
        match message {
            Message::ConvsLoaded(Ok(c)) => {
                // Preserve selection; default to the first conversation.
                if self.active.is_none() {
                    self.active = c.first().map(|c| c.id.clone());
                    return Task::batch(vec![self.load_history()]);
                }
                self.convs = c;
                Task::none()
            }
            Message::ConvsLoaded(Err(e)) => {
                self.notice = format!("conversations: {e}");
                Task::none()
            }
            Message::HistoryLoaded(Ok(h)) => {
                self.history = h;
                self.working = false;
                Task::none()
            }
            Message::HistoryLoaded(Err(e)) => {
                self.notice = format!("history: {e}");
                self.working = false;
                Task::none()
            }
            Message::ApprovalsLoaded(Ok(a)) => {
                self.approvals = a;
                Task::none()
            }
            Message::ApprovalsLoaded(Err(e)) => {
                self.notice = format!("approvals: {e}");
                Task::none()
            }
            Message::StatusLoaded(Ok(s)) => {
                if self.set_provider.is_empty() {
                    self.set_provider = s.provider.clone();
                    self.set_model = s.model.clone();
                }
                self.status = Some(s);
                Task::none()
            }
            Message::StatusLoaded(Err(e)) => {
                self.notice = format!("status: {e}");
                Task::none()
            }
            Message::Tick => self.load_approvals(),
            Message::InputChanged(v) => {
                self.input = v;
                Task::none()
            }
            Message::RenameChanged(v) => {
                self.rename = v;
                Task::none()
            }
            Message::Send => {
                // No silent bypass: chat waits until the agent is named.
                if self.agent_name.as_deref().unwrap_or("").trim().is_empty() {
                    self.notice = String::from("Name your agent first (confirm below). ");
                    return Task::none();
                }
                if self.input.trim().is_empty() || self.working {
                    return Task::none();
                }
                let text = std::mem::take(&mut self.input);
                self.working = true;
                self.notice = String::from("working…");
                let e = self.engine.clone();
                let conv = self.active.clone();
                Task::perform(
                    async move { e.send(conv, Some(text)).await.map_err(|e| e.to_string()) },
                    Message::Sent,
                )
            }
            Message::Sent(Ok(reply)) => {
                self.notice = reply.lines().next().unwrap_or("done").to_string();
                self.working = false;
                Task::batch(vec![self.load_history(), self.load_approvals()])
            }
            Message::Sent(Err(e)) => {
                self.notice = format!("send failed: {e}");
                self.working = false;
                Task::none()
            }
            Message::Select(id) => {
                self.active = Some(id);
                self.notice.clear();
                self.load_history()
            }
            Message::NewChat => {
                let e = self.engine.clone();
                Task::perform(
                    async move { e.new_conv().await.map_err(|e| e.to_string()) },
                    Message::ChatCreated,
                )
            }
            Message::ChatCreated(Ok(id)) => {
                self.active = Some(id);
                self.input.clear();
                Task::batch(vec![self.load_convs(), self.load_history()])
            }
            Message::ChatCreated(Err(e)) => {
                self.notice = format!("new chat: {e}");
                Task::none()
            }
            Message::DeleteActive => match self.active.clone() {
                Some(id) => {
                    let e = self.engine.clone();
                    Task::perform(
                        async move { e.delete_conv(&id).await.map_err(|e| e.to_string()) },
                        Message::Deleted,
                    )
                }
                None => Task::none(),
            },
            Message::Deleted(Ok(())) => {
                self.active = None;
                Task::batch(vec![self.load_convs(), self.load_history()])
            }
            Message::Deleted(Err(e)) => {
                self.notice = format!("delete: {e}");
                Task::none()
            }
            Message::RenameActive => match (self.active.clone(), self.rename.trim()) {
                (Some(id), t) if !t.is_empty() => {
                    let t = t.to_string();
                    let e = self.engine.clone();
                    Task::perform(
                        async move { e.rename_conv(&id, &t).await.map_err(|e| e.to_string()) },
                        Message::Renamed,
                    )
                }
                _ => Task::none(),
            },
            Message::Renamed(Ok(())) => {
                self.rename.clear();
                self.load_convs()
            }
            Message::Renamed(Err(e)) => {
                self.notice = format!("rename: {e}");
                Task::none()
            }
            Message::Approve(id) => {
                let e = self.engine.clone();
                Task::perform(
                    async move { e.approve(&id).await.map_err(|e| e.to_string()) },
                    Message::Decided,
                )
            }
            Message::Deny(id) => {
                let e = self.engine.clone();
                Task::perform(
                    async move { e.deny(&id).await.map_err(|e| e.to_string()) },
                    Message::Decided,
                )
            }
            Message::Decided(Ok(())) => {
                // After a decision the paused turn must be resumed explicitly.
                self.notice = String::from("decision recorded — continuing turn…");
                self.working = true;
                let e = self.engine.clone();
                let conv = self.active.clone();
                Task::perform(
                    async move { e.send(conv, None).await.map_err(|e| e.to_string()) },
                    Message::Sent,
                )
            }
            Message::Decided(Err(e)) => {
                self.notice = format!("approval: {e}");
                Task::batch(vec![self.load_approvals()])
            }
            Message::Continue => {
                self.working = true;
                let e = self.engine.clone();
                let conv = self.active.clone();
                Task::perform(
                    async move { e.send(conv, None).await.map_err(|e| e.to_string()) },
                    Message::Sent,
                )
            }
            Message::ToggleSettings => {
                self.show_settings = !self.show_settings;
                Task::none()
            }
            Message::CompressionToggled(on) => {
                let e = self.engine.clone();
                Task::perform(
                    async move { e.set_compression(on).await.map_err(|e| e.to_string()) },
                    |_| Message::SettingChanged,
                )
            }
            Message::SettingChanged => {
                Task::batch(vec![self.load_status(), self.load_orch(), self.load_name()])
            }
            Message::NameLoaded(Ok(n)) => {
                // Empty = first launch: prefill the default, require confirm.
                if n.trim().is_empty() && self.name_input.is_empty() {
                    self.name_input = "Remy".into();
                    self.notice = String::from("Welcome! Name your agent to begin.");
                }
                self.agent_name = Some(n);
                Task::none()
            }
            Message::NameLoaded(Err(e)) => {
                self.notice = format!("identity: {e}");
                Task::none()
            }
            Message::NameInputChanged(v) => {
                self.name_input = v;
                Task::none()
            }
            Message::SaveName => {
                // Empty input confirms the default (same as TUI/setup).
                let raw = if self.name_input.trim().is_empty() {
                    "Remy".to_string()
                } else {
                    self.name_input.clone()
                };
                let e = self.engine.clone();
                Task::perform(
                    async move { e.set_agent_name(&raw).await.map_err(|e| e.to_string()) },
                    Message::NameSaved,
                )
            }
            Message::NameSaved(Ok(())) => {
                self.notice = String::from("agent name saved");
                self.load_name()
            }
            Message::NameSaved(Err(e)) => {
                self.notice = format!("invalid name: {e} (max 48 chars, single line)");
                Task::none()
            }
            Message::DashboardLoaded(Ok(d)) => {
                self.dashboard = Some(d);
                Task::none()
            }
            Message::DashboardLoaded(Err(e)) => {
                self.notice = format!("dashboard: {e}");
                Task::none()
            }
            Message::OrchLoaded(Ok(o)) => {
                self.orch = Some(o);
                Task::none()
            }
            Message::OrchLoaded(Err(e)) => {
                self.notice = format!("settings: {e}");
                Task::none()
            }
            Message::OrchToggled(on) => {
                let e = self.engine.clone();
                Task::perform(
                    async move { e.set_orchestration(on).await.map_err(|e| e.to_string()) },
                    |_| Message::SettingChanged,
                )
            }
            Message::RoutingToggled(on) => {
                let e = self.engine.clone();
                Task::perform(
                    async move { e.set_routing(on).await.map_err(|e| e.to_string()) },
                    |_| Message::SettingChanged,
                )
            }
            Message::ProviderChanged(v) => {
                self.set_provider = v;
                Task::none()
            }
            Message::ModelChanged(v) => {
                self.set_model = v;
                Task::none()
            }
            Message::ApplyModel => {
                let e = self.engine.clone();
                let (p, m) = (self.set_provider.clone(), self.set_model.clone());
                Task::perform(
                    async move { e.set_model(&p, &m).await.map_err(|e| e.to_string()) },
                    Message::ModelApplied,
                )
            }
            Message::ModelApplied(Ok(())) => {
                self.notice = String::from("model updated (saved to config)");
                self.load_status()
            }
            Message::ModelApplied(Err(e)) => {
                self.notice = format!("model: {e}");
                Task::none()
            }
            Message::ChannelSwitch(ch) => {
                self.pending_channel = Some(ch.clone());
                let e = self.engine.clone();
                Task::perform(
                    async move {
                        e.set_update_channel(&ch, false)
                            .await
                            .map_err(|e| e.to_string())
                    },
                    Message::ChannelSwitched,
                )
            }
            Message::ChannelSwitched(Ok(report)) => {
                self.pending_channel = None;
                self.notice = report
                    .lines()
                    .next()
                    .unwrap_or("channel switched")
                    .to_string();
                self.load_status()
            }
            Message::ChannelSwitched(Err(e)) => match e.strip_prefix("DOWNGRADE_CONFIRM:") {
                Some(report) => {
                    // First click stages only; the confirm button re-sends
                    // the staged channel with confirmation. The installed
                    // binary is untouched either way.
                    self.notice =
                        format!("would downgrade: {}", report.lines().next().unwrap_or(""));
                    Task::none()
                }
                None => {
                    self.pending_channel = None;
                    self.notice = format!("channel: {e}");
                    Task::none()
                }
            },
            Message::ConfirmChannelSwitch => match self.pending_channel.clone() {
                Some(ch) => {
                    let e = self.engine.clone();
                    Task::perform(
                        async move {
                            e.set_update_channel(&ch, true)
                                .await
                                .map_err(|e| e.to_string())
                        },
                        Message::ChannelSwitched,
                    )
                }
                None => Task::none(),
            },
            Message::CheckUpdates => {
                let e = self.engine.clone();
                Task::perform(
                    async move { e.update_check().await.map_err(|e| e.to_string()) },
                    Message::UpdatesChecked,
                )
            }
            Message::UpdatesChecked(Ok(summary)) => {
                self.notice = summary.lines().next().unwrap_or("checked").to_string();
                self.load_status()
            }
            Message::UpdatesChecked(Err(e)) => {
                self.notice = format!("update check: {e}");
                Task::none()
            }
            Message::Refresh => self.refresh_all(),
        }
    }

    fn subscription(&self) -> Subscription<Message> {
        iced::time::every(std::time::Duration::from_secs(2)).map(|_| Message::Tick)
    }

    fn view(&self) -> Element<'_, Message> {
        let mut sidebar = column![
            text("Remy").size(22),
            button("＋ New chat").on_press(Message::NewChat),
        ]
        .spacing(8)
        .padding(10);
        for c in &self.convs {
            let label = if Some(&c.id) == self.active.as_ref() {
                format!("▶ {}", c.title)
            } else {
                c.title.clone()
            };
            sidebar = sidebar.push(
                button(text(label).size(14))
                    .on_press(Message::Select(c.id.clone()))
                    .width(Length::Fill),
            );
        }
        sidebar = sidebar.push(text(&self.notice).size(12));
        let sidebar = container(sidebar).width(Length::Fixed(240.0));

        let mut main = column![].spacing(8).padding(10);
        // First-launch naming: blocks chat until confirmed (no bypass).
        if self.agent_name.as_deref().unwrap_or("x").trim().is_empty() {
            main = main.push(
                column![
                    text("Welcome! What do you want to name your agent?").size(16),
                    text("Your assistant's own name (empty = Remy).").size(12),
                    row![
                        text_input("Agent name…", &self.name_input)
                            .on_input(Message::NameInputChanged)
                            .on_submit(Message::SaveName),
                        button("Confirm name").on_press(Message::SaveName),
                    ]
                    .spacing(8),
                ]
                .spacing(6),
            );
        }
        // Transcript: tool records render inline so activity is visible.
        let mut transcript = column![].spacing(6);
        for m in &self.history {
            let prefix = match m.role.as_str() {
                "user" => "you",
                "tool" => "tool",
                _ => "remy",
            };
            transcript = transcript.push(text(format!("[{prefix}] {}", m.text)).size(14));
        }
        main = main.push(scrollable(transcript).height(Length::Fill));

        // Pending approvals with exact action + arguments.
        for a in &self.approvals {
            main = main.push(
                column![
                    text(format!("approval: {} {}", a.tool, a.target)).size(14),
                    text(&a.args).size(11),
                    row![
                        button("Approve").on_press(Message::Approve(a.id.clone())),
                        button("Deny").on_press(Message::Deny(a.id.clone())),
                        button("Continue turn").on_press(Message::Continue),
                    ]
                    .spacing(8),
                ]
                .spacing(4),
            );
        }

        main = main.push(
            row![
                text_input("message…", &self.input)
                    .on_input(Message::InputChanged)
                    .on_submit(Message::Send),
                button("Send").on_press(Message::Send),
            ]
            .spacing(8),
        );
        main = main.push(
            row![
                text_input("rename active chat…", &self.rename).on_input(Message::RenameChanged),
                button("Rename").on_press(Message::RenameActive),
                button("Delete").on_press(Message::DeleteActive),
                button(if self.show_settings {
                    "Hide settings"
                } else {
                    "Settings"
                })
                .on_press(Message::ToggleSettings),
                button("Refresh").on_press(Message::Refresh),
            ]
            .spacing(8),
        );
        if self.working {
            main = main.push(text("working…").size(12));
        }

        if self.show_settings {
            let (provider, model, compression, threshold, update, channel, latest, available) =
                match &self.status {
                    Some(s) => (
                        s.provider.as_str(),
                        s.model.as_str(),
                        s.compression,
                        s.threshold_tokens.to_string(),
                        s.update.as_str(),
                        s.update_channel.as_str(),
                        s.update_latest.as_str(),
                        s.update_available,
                    ),
                    None => ("…", "…", true, "…".into(), "…", "…", "…", false),
                };
            let mut settings = column![
                text(format!("provider: {provider}  model: {model}")).size(13),
                text(format!("compression threshold: {threshold} tokens")).size(13),
                text(format!("updates: {update}")).size(13),
                text(format!(
                    "channel: {channel}  latest: {latest}{}",
                    if available { " (update available)" } else { "" }
                ))
                .size(13),
                row![
                    button("stable channel").on_press(Message::ChannelSwitch("stable".into())),
                    button("nightly channel").on_press(Message::ChannelSwitch("nightly".into())),
                    button("Check for updates").on_press(Message::CheckUpdates),
                ]
                .spacing(8),
                checkbox(compression)
                    .label("automatic compression")
                    .on_toggle(Message::CompressionToggled),
                row![
                    text_input("provider", &self.set_provider).on_input(Message::ProviderChanged),
                    text_input("model", &self.set_model).on_input(Message::ModelChanged),
                    button("Apply model").on_press(Message::ApplyModel),
                ]
                .spacing(8),
                row![
                    text_input("agent name", &self.name_input).on_input(Message::NameInputChanged),
                    button("Rename agent").on_press(Message::SaveName),
                ]
                .spacing(8),
            ]
            .spacing(6);
            if self.pending_channel.is_some() {
                settings = settings.push(
                    row![
                        text("switching would downgrade the next install").size(13),
                        button("Confirm switch").on_press(Message::ConfirmChannelSwitch),
                    ]
                    .spacing(8),
                );
            }
            // Analytics landing (real persisted usage; empty -> zeros).
            match &self.dashboard {
                Some(d) if d.requests > 0 => {
                    settings = settings.push(
                        text(format!(
                            "usage: {} tokens, {}c, {} requests ({} models)",
                            d.tokens,
                            d.cost_cents,
                            d.requests,
                            d.by_model.len()
                        ))
                        .size(13),
                    );
                    let heat: String = d
                        .heatmap
                        .iter()
                        .take(7)
                        .map(|(day, v)| format!("{day}:{v}"))
                        .collect::<Vec<_>>()
                        .join(" ");
                    if !heat.is_empty() {
                        settings = settings.push(text(format!("activity: {heat}")).size(12));
                    }
                }
                _ => {
                    settings =
                        settings.push(text("usage: no data yet — run a chat first").size(13));
                }
            }
            // Orchestration + routing toggles (both default OFF).
            let (orch_on, route_on, parallel) = match &self.orch {
                Some(o) => (
                    o.orchestration_enabled,
                    o.auto_routing,
                    o.max_parallel.to_string(),
                ),
                None => (false, false, "…".into()),
            };
            settings = settings.push(
                column![
                    checkbox(orch_on)
                        .label("multi-agent orchestration (default OFF)")
                        .on_toggle(Message::OrchToggled),
                    checkbox(route_on)
                        .label("automatic model routing (default OFF)")
                        .on_toggle(Message::RoutingToggled),
                    text(format!("max parallel workers: {parallel}")).size(12),
                ]
                .spacing(4),
            );
            main = main.push(settings);
        }

        row![sidebar, main].into()
    }
}

/// Scriptable engine for headless tests of the message flow.
#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    struct Script {
        sends: Mutex<Vec<(Option<String>, Option<String>)>>,
        history: Vec<MsgView>,
        approvals: Vec<ApprovalView>,
        decided: Mutex<Vec<(String, bool)>>,
    }
    #[async_trait::async_trait]
    impl GuiEngine for Script {
        async fn convs(&self) -> anyhow::Result<Vec<ConvView>> {
            Ok(vec![ConvView {
                id: "c1".into(),
                title: "first".into(),
                provider: "p".into(),
                model: "m".into(),
            }])
        }
        async fn history(&self, _id: &str) -> anyhow::Result<Vec<MsgView>> {
            Ok(self.history.clone())
        }
        async fn send(&self, conv: Option<String>, text: Option<String>) -> anyhow::Result<String> {
            self.sends.lock().unwrap().push((conv, text));
            Ok("turn done".into())
        }
        async fn approvals(&self) -> anyhow::Result<Vec<ApprovalView>> {
            Ok(self.approvals.clone())
        }
        async fn approve(&self, id: &str) -> anyhow::Result<()> {
            self.decided.lock().unwrap().push((id.into(), true));
            Ok(())
        }
        async fn deny(&self, id: &str) -> anyhow::Result<()> {
            self.decided.lock().unwrap().push((id.into(), false));
            Ok(())
        }
        async fn new_conv(&self) -> anyhow::Result<String> {
            Ok("c-new".into())
        }
        async fn delete_conv(&self, _id: &str) -> anyhow::Result<()> {
            Ok(())
        }
        async fn rename_conv(&self, _id: &str, _t: &str) -> anyhow::Result<()> {
            Ok(())
        }
        async fn status(&self) -> anyhow::Result<StatusView> {
            Ok(StatusView {
                provider: "p".into(),
                model: "m".into(),
                compression: true,
                threshold_tokens: 1000,
                update: "ok".into(),
                update_channel: "stable".into(),
                update_latest: "v0.1.0".into(),
                update_available: false,
            })
        }
        async fn update_channel(&self) -> anyhow::Result<String> {
            Ok("stable".into())
        }
        async fn set_update_channel(&self, _c: &str, _confirm: bool) -> anyhow::Result<String> {
            Ok("switched".into())
        }
        async fn update_check(&self) -> anyhow::Result<String> {
            Ok("up to date".into())
        }
        async fn set_compression(&self, _on: bool) -> anyhow::Result<()> {
            Ok(())
        }
        async fn set_model(&self, _p: &str, _m: &str) -> anyhow::Result<()> {
            Ok(())
        }
        async fn dashboard(
            &self,
            _m: &str,
            _f: Option<String>,
            _t: Option<String>,
        ) -> anyhow::Result<DashboardView> {
            Ok(DashboardView {
                tokens: 0,
                cost_cents: 0,
                cost_estimated: false,
                requests: 0,
                avg_latency_ms: 0,
                by_model: vec![],
                heatmap: vec![],
                series: vec![],
            })
        }
        async fn orch_settings(&self) -> anyhow::Result<OrchSettings> {
            Ok(OrchSettings {
                orchestration_enabled: false,
                auto_routing: false,
                max_parallel: 4,
                run_budget_cents: 0,
                conversation_budget_cents: 0,
                learning_enabled: true,
            })
        }
        async fn set_orchestration(&self, _on: bool) -> anyhow::Result<()> {
            Ok(())
        }
        async fn set_routing(&self, _on: bool) -> anyhow::Result<()> {
            Ok(())
        }
        async fn agent_name(&self) -> anyhow::Result<String> {
            Ok("Remy".into())
        }
        async fn set_agent_name(&self, _name: &str) -> anyhow::Result<()> {
            Ok(())
        }
    }

    fn test_app() -> (App, Arc<Script>) {
        let script = Arc::new(Script {
            sends: Mutex::new(vec![]),
            history: vec![MsgView {
                role: "user".into(),
                text: "hi".into(),
            }],
            approvals: vec![ApprovalView {
                id: "a1".into(),
                tool: "run_command".into(),
                args: "{}".into(),
                target: "t".into(),
            }],
            decided: Mutex::new(vec![]),
        });
        (App::new(script.clone()), script)
    }

    #[test]
    fn pure_updates_change_state_without_tasks() {
        let (mut app, _) = test_app();
        let _ = app.update(Message::InputChanged("hello".into()));
        assert_eq!(app.input, "hello");
        let _ = app.update(Message::Select("c1".into()));
        assert_eq!(app.active.as_deref(), Some("c1"));
        let _ = app.update(Message::ToggleSettings);
        assert!(app.show_settings);
        // First conversation list selects the first chat (fresh app, no
        // selection yet).
        let (mut app2, _) = test_app();
        let _ = app2.update(Message::ConvsLoaded(Ok(vec![ConvView {
            id: "z".into(),
            title: "z".into(),
            provider: "p".into(),
            model: "m".into(),
        }])));
        assert_eq!(app2.active.as_deref(), Some("z"));
    }

    #[test]
    fn naming_blocks_send_until_confirmed() {
        let (mut app, _) = test_app();
        app.active = Some("c1".into());
        app.input = "hi".into();
        // Name unknown/empty: Send is refused, input preserved.
        app.agent_name = Some("".into());
        let _ = app.update(Message::Send);
        assert!(!app.working);
        assert_eq!(app.input, "hi");
        assert!(app.notice.contains("Name your agent"));
        // First-load populates the default for one-click confirm.
        let _ = app.update(Message::NameLoaded(Ok("".into())));
        assert_eq!(app.name_input, "Remy");
        // Invalid saves surface the validation error, state unchanged.
        let _ = app.update(Message::NameSaved(Err("too long".into())));
        assert!(app.notice.contains("invalid name"));
        // After the confirmed name loads, Send proceeds.
        let _ = app.update(Message::NameLoaded(Ok("Ada".into())));
        let _ = app.update(Message::Send);
        assert!(app.working);
        assert!(app.input.is_empty());
    }

    #[test]
    fn send_clears_input_and_flags_working() {
        let (mut app, _) = test_app();
        app.active = Some("c1".into());
        app.agent_name = Some("Remy".into());
        app.input = "hi".into();
        let _ = app.update(Message::Send);
        assert!(app.input.is_empty());
        assert!(app.working);
        // Completion clears the flag and surfaces the reply.
        let _ = app.update(Message::Sent(Ok("turn done".into())));
        assert!(!app.working);
        assert!(app.notice.contains("turn done"));
    }

    #[test]
    fn approval_decision_marks_continuing() {
        // The resume send itself runs as an iced Task; engine-level
        // approve-then-resume is covered by the Backend GuiEngine tests.
        let (mut app, _) = test_app();
        app.active = Some("c1".into());
        let _ = app.update(Message::Decided(Ok(())));
        assert!(app.working);
        assert!(app.notice.contains("continuing"));
        let _ = app.update(Message::Decided(Err("gone".into())));
        assert!(app.notice.contains("gone"));
    }

    #[test]
    fn approvals_and_status_land_in_state() {
        let (mut app, _) = test_app();
        let _ = app.update(Message::ApprovalsLoaded(Ok(vec![ApprovalView {
            id: "a9".into(),
            tool: "t".into(),
            args: "{}".into(),
            target: "x".into(),
        }])));
        assert_eq!(app.approvals.len(), 1);
        let _ = app.update(Message::StatusLoaded(Ok(StatusView {
            provider: "anthropic".into(),
            model: "m2".into(),
            compression: false,
            threshold_tokens: 5,
            update: "u".into(),
            update_channel: "nightly".into(),
            update_latest: "abc1234".into(),
            update_available: true,
        })));
        assert_eq!(app.status.as_ref().unwrap().model, "m2");
        assert_eq!(app.set_model, "m2");
        assert_eq!(app.status.as_ref().unwrap().update_channel, "nightly");
        assert!(app.status.as_ref().unwrap().update_available);
    }

    #[test]
    fn channel_switch_stages_downgrade_until_confirmed() {
        let (mut app, _) = test_app();
        let _ = app.update(Message::ChannelSwitch("stable".into()));
        assert_eq!(app.pending_channel.as_deref(), Some("stable"));
        // Downgrade warning stages; the confirm button stays available.
        let _ = app.update(Message::ChannelSwitched(Err(
            "DOWNGRADE_CONFIRM:stable is older".into(),
        )));
        assert_eq!(app.pending_channel.as_deref(), Some("stable"));
        assert!(app.notice.contains("downgrade"));
        // Success clears the staging.
        let _ = app.update(Message::ChannelSwitched(Ok("switched".into())));
        assert!(app.pending_channel.is_none());
        // Plain errors clear the staging too.
        let _ = app.update(Message::ChannelSwitch("nightly".into()));
        let _ = app.update(Message::ChannelSwitched(Err("offline".into())));
        assert!(app.pending_channel.is_none());
        assert!(app.notice.contains("offline"));
    }

    #[test]
    fn update_check_notice_lands() {
        let (mut app, _) = test_app();
        let _ = app.update(Message::UpdatesChecked(Ok(
            "stable up to date at v0.1.0".into()
        )));
        assert!(app.notice.contains("up to date"));
        let _ = app.update(Message::UpdatesChecked(Err("offline".into())));
        assert!(app.notice.contains("offline"));
    }
}
