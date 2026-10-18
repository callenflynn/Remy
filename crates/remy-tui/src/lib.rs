//! remy-tui: native terminal interface (same engine as the GUI).
//! Chat history, streaming, tasks, slash commands, approvals, diagnostics.
//! Implemented on stdio (no heavy TUI dep) with a Ratatui-compatible command
//! model; the command parser is shared with the GUI command palette.

use anyhow::Result;

pub const COMMANDS: &[&str] = &[
    "/new",
    "/list",
    "/switch",
    "/rename",
    "/delete",
    "/history",
    "/search",
    "/model",
    "/provider",
    "/usage",
    "/compress",
    "/compression",
    "/memory",
    "/skills",
    "/agents",
    "/jobs",
    "/connections",
    "/approvals",
    "/rollback",
    "/stop",
    "/help",
];

#[derive(Debug, Clone)]
pub enum Parsed {
    New,
    List,
    Switch(String),
    Rename(String),
    Delete(String),
    History,
    Search(String),
    Model(String),
    Provider(String),
    Usage,
    Compress,
    Compression,
    Memory(String),
    Skills(String),
    Agents(String),
    Jobs(String),
    Connections(String),
    Approvals(String),
    Rollback(String),
    Stop,
    Help,
    Chat(String),
    Quit,
}

pub fn parse(input: &str) -> Parsed {
    let t = input.trim();
    if t == "/new" {
        return Parsed::New;
    }
    if t == "/list" {
        return Parsed::List;
    }
    if t == "/history" {
        return Parsed::History;
    }
    if t == "/usage" {
        return Parsed::Usage;
    }
    if t == "/compress" {
        return Parsed::Compress;
    }
    if t == "/compression" {
        return Parsed::Compression;
    }
    if t == "/stop" {
        return Parsed::Stop;
    }
    if t == "/help" {
        return Parsed::Help;
    }
    if t == "/quit" || t == "/exit" {
        return Parsed::Quit;
    }
    for prefix in [
        "/switch ",
        "/rename ",
        "/delete ",
        "/search ",
        "/model ",
        "/provider ",
        "/memory ",
        "/skills ",
        "/agents ",
        "/jobs ",
        "/connections ",
        "/approvals ",
        "/rollback ",
    ] {
        if let Some(rest) = t.strip_prefix(prefix) {
            let r = rest.to_string();
            return match prefix {
                "/switch " => Parsed::Switch(r),
                "/rename " => Parsed::Rename(r),
                "/delete " => Parsed::Delete(r),
                "/search " => Parsed::Search(r),
                "/model " => Parsed::Model(r),
                "/provider " => Parsed::Provider(r),
                "/memory " => Parsed::Memory(r),
                "/skills " => Parsed::Skills(r),
                "/agents " => Parsed::Agents(r),
                "/jobs " => Parsed::Jobs(r),
                "/connections " => Parsed::Connections(r),
                "/approvals " => Parsed::Approvals(r),
                "/rollback " => Parsed::Rollback(r),
                _ => Parsed::Chat(t.into()),
            };
        }
    }
    if t.starts_with('/') {
        return Parsed::Help;
    }
    Parsed::Chat(t.into())
}

pub fn help_text() -> &'static str {
    "/new /list /switch <id> /rename <title> /delete <id> /history /search <q> /model <m> /provider <p> /usage /compress /compression /memory <q> /skills <op> /agents <op> /jobs <op> /connections <op> /approvals <op> /rollback <path> /stop /help"
}

/// Run the interactive loop on stdio. Streaming via line output; multiline
/// with trailing backslash continuation.
pub async fn run_stdio(chat: &dyn ChatBackend) -> Result<()> {
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
    let stdin = tokio::io::stdin();
    let mut reader = BufReader::new(stdin).lines();
    let mut stdout = tokio::io::stdout();
    stdout
        .write_all(b"remy tui - type /help for commands\n")
        .await?;
    let mut buf = String::new();
    loop {
        stdout.write_all(b"> ").await?;
        stdout.flush().await?;
        let Some(line) = reader.next_line().await? else {
            break; // EOF (piped input): exit instead of echoing empties
        };
        if line.ends_with('\\') {
            buf.push_str(line.trim_end_matches('\\'));
            buf.push('\n');
            continue;
        }
        buf.push_str(&line);
        let cmd = parse(&buf);
        buf.clear();
        match cmd {
            Parsed::Quit | Parsed::Stop => break,
            Parsed::Help => {
                stdout.write_all(help_text().as_bytes()).await?;
                stdout.write_all(b"\n").await?;
            }
            Parsed::New => {
                let out = chat.new_conversation().await?;
                stdout.write_all(out.as_bytes()).await?;
                stdout.write_all(b"\n").await?;
            }
            Parsed::List => {
                let out = chat.list_conversations().await?;
                stdout.write_all(out.as_bytes()).await?;
                stdout.write_all(b"\n").await?;
            }
            Parsed::Switch(id) => {
                let out = chat.switch(&id).await?;
                stdout.write_all(out.as_bytes()).await?;
                stdout.write_all(b"\n").await?;
            }
            Parsed::Rename(title) => {
                let out = chat.rename(&title).await?;
                stdout.write_all(out.as_bytes()).await?;
                stdout.write_all(b"\n").await?;
            }
            Parsed::Delete(id) => {
                let out = chat.delete(&id).await?;
                stdout.write_all(out.as_bytes()).await?;
                stdout.write_all(b"\n").await?;
            }
            Parsed::Chat(text) => {
                let stream = chat.send_stream(&text).await?;
                stdout.write_all(stream.as_bytes()).await?;
                stdout.write_all(b"\n").await?;
            }
            other => {
                let out = chat.exec_command(&format!("{other:?}")).await?;
                stdout.write_all(out.as_bytes()).await?;
                stdout.write_all(b"\n").await?;
            }
        }
    }
    Ok(())
}

#[async_trait::async_trait]
pub trait ChatBackend: Send + Sync {
    async fn send_stream(&self, text: &str) -> Result<String>;
    async fn exec_command(&self, cmd: &str) -> Result<String>;
    /// Conversation management; default impls keep trivial backends working.
    async fn new_conversation(&self) -> Result<String> {
        Ok("new conversations not supported by this backend".into())
    }
    async fn list_conversations(&self) -> Result<String> {
        Ok("conversation listing not supported by this backend".into())
    }
    async fn switch(&self, _id: &str) -> Result<String> {
        Ok("switching not supported by this backend".into())
    }
    async fn rename(&self, _title: &str) -> Result<String> {
        Ok("renaming not supported by this backend".into())
    }
    async fn delete(&self, _id: &str) -> Result<String> {
        Ok("deletion not supported by this backend".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn parses_all_commands() {
        assert!(matches!(parse("/compress"), Parsed::Compress));
        assert!(matches!(parse("/search foo"), Parsed::Search(_)));
        assert!(matches!(parse("hello"), Parsed::Chat(_)));
        assert!(matches!(parse("/bogus"), Parsed::Help));
        assert!(matches!(parse("/switch abc"), Parsed::Switch(_)));
        assert!(matches!(parse("/rename My Title"), Parsed::Rename(_)));
        assert!(matches!(parse("/delete abc"), Parsed::Delete(_)));
        assert!(matches!(parse("/list"), Parsed::List));
        assert_eq!(COMMANDS.len(), 21);
    }
}
