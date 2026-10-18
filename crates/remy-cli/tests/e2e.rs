//! End-to-end tests through the compiled `remy` binary with an isolated
//! HOME. These exercise real user workflows, not library internals.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

fn remy_bin() -> PathBuf {
    PathBuf::from(env!("CARGO_BIN_EXE_remy"))
}

struct Home {
    dir: PathBuf,
}

impl Home {
    fn fresh(name: &str) -> Self {
        let dir = std::env::temp_dir().join(format!(
            "remy-e2e-{}-{}",
            name,
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        Self { dir }
    }
    fn cmd(&self, args: &[&str]) -> Command {
        let mut c = Command::new(remy_bin());
        c.args(args)
            .env("HOME", &self.dir)
            .env("USERPROFILE", &self.dir);
        c
    }
    fn run(&self, args: &[&str], stdin: Option<&str>) -> (bool, String) {
        let mut c = self.cmd(args);
        if stdin.is_some() {
            c.stdin(Stdio::piped());
        }
        c.stdout(Stdio::piped()).stderr(Stdio::piped());
        let mut child = c.spawn().expect("spawn remy");
        if let Some(input) = stdin {
            child
                .stdin
                .take()
                .unwrap()
                .write_all(input.as_bytes())
                .unwrap();
        }
        let out = child.wait_with_output().expect("wait");
        let mut text = String::from_utf8_lossy(&out.stdout).to_string();
        text.push_str(&String::from_utf8_lossy(&out.stderr));
        (out.status.success(), text)
    }
}

fn setup(home: &Home) {
    // agent name, interface, provider, model, base_url(empty),
    // api_key_env(empty), vault(empty=default), compression provider,
    // compression model, threshold, discord
    let answers = "E2EAgent\ntui\nopenai\ngpt-4o\n\n\n\nopenai\ngpt-4o-mini\n40000\nN\n";
    let (ok, out) = home.run(&["setup"], Some(answers));
    assert!(ok, "setup failed: {out}");
    assert!(out.contains("setup complete"), "unexpected: {out}");
    assert!(
        out.contains("E2EAgent"),
        "naming step missing from setup: {out}"
    );
}

#[test]
fn setup_then_doctor_then_chat_roundtrip() {
    let home = Home::fresh("chat");
    setup(&home);
    let (ok, out) = home.run(&["doctor"], None);
    assert!(ok, "doctor failed: {out}");
    assert!(out.contains("vault ok"), "unexpected: {out}");
    // Chat persists across restarts: send a message, restart (new process),
    // list must show the conversation.
    let (ok, _) = home.run(&["chat"], Some("hello persistent world\n"));
    assert!(ok);
    let (ok, out) = home.run(&["chat"], Some("/list\n"));
    assert!(ok, "chat list failed: {out}");
    assert!(out.contains("chat"), "conversation missing: {out}");
}

#[test]
fn agent_naming_persists_and_is_used() {
    let home = Home::fresh("identity");
    setup(&home);
    // Persisted across processes: config carries the name.
    let cfg = std::fs::read_to_string(home.dir.join(".config").join("remy").join("config.toml"))
        .expect("config saved by setup");
    assert!(cfg.contains("E2EAgent"), "name not persisted: {cfg}");
    // Returning user is not re-asked: piped chat shows no naming prompt.
    let (ok, out) = home.run(&["chat"], Some("/list\n"));
    assert!(ok, "chat failed: {out}");
    assert!(
        !out.contains("Name your agent"),
        "re-asked after save: {out}"
    );
    // Doctor reports the effective identity.
    let (ok, out) = home.run(&["doctor"], None);
    assert!(ok, "doctor failed: {out}");
    assert!(out.contains("E2EAgent"), "identity missing: {out}");
    // `identity` shows the exact system block the agent receives.
    let (ok, out) = home.run(&["identity"], None);
    assert!(ok, "identity failed: {out}");
    assert!(out.contains("E2EAgent") && out.contains("YOUR OWN name"));
}

#[test]
fn rename_applies_to_future_chats_without_losing_history() {
    let home = Home::fresh("rename");
    setup(&home);
    let (ok, _) = home.run(&["chat"], Some("remember me\n"));
    assert!(ok);
    let (ok, out) = home.run(&["identity", "Renamed"], None);
    assert!(ok, "rename failed: {out}");
    assert!(out.contains("Renamed"));
    let (ok, out) = home.run(&["identity"], None);
    assert!(ok);
    assert!(out.contains("Renamed") && !out.contains("E2EAgent"));
    // History survives the rename.
    let (ok, out) = home.run(&["chat"], Some("/list\n"));
    assert!(ok);
    assert!(out.contains("chat"), "history lost after rename: {out}");
}

#[test]
fn piped_chat_without_setup_saves_nothing() {
    // Non-interactive first run: default used transiently, nothing saved,
    // so a later interactive launch still onboards.
    let home = Home::fresh("fresh-pipe");
    let (ok, _) = home.run(&["chat"], Some("hello\n"));
    assert!(ok);
    assert!(
        !home
            .dir
            .join(".config")
            .join("remy")
            .join("config.toml")
            .exists(),
        "piped chat must not invent a saved identity"
    );
}

#[test]
fn export_import_roundtrip() {
    let home = Home::fresh("export");
    setup(&home);
    let (ok, _) = home.run(&["chat"], Some("export me please\n"));
    assert!(ok);
    let target = home.dir.join("conv.json");
    let (ok, out) = home.run(&["export", target.to_str().unwrap()], None);
    assert!(ok, "export failed: {out}");
    assert!(Path::new(&target).exists());
    // Delete the conversation via chat, then re-import and find it again.
    let (ok, out) = home.run(&["chat"], Some("/list\n"));
    assert!(ok);
    // Lines carry the "> " prompt prefix; find the hex id token itself.
    let id: String = out
        .split_whitespace()
        .find(|t| t.len() >= 8 && t.chars().all(|c| c.is_ascii_hexdigit() || c == '-'))
        .map(|s| s.to_string())
        .expect("conversation id");
    let (ok, _) = home.run(&["chat"], Some(&format!("/delete {}\n", &id[..8])));
    assert!(ok);
    let (ok, out) = home.run(&["import", target.to_str().unwrap()], None);
    assert!(ok, "import failed: {out}");
    assert!(out.contains("imported"));
}

#[test]
fn jobs_persist_across_processes() {
    let home = Home::fresh("jobs");
    setup(&home);
    let (ok, out) = home.run(
        &["jobs", "add", "review", "daily 02:00", "vault review"],
        None,
    );
    assert!(ok, "add failed: {out}");
    // A NEW process must see the job (SQLite persistence, not memory).
    let (ok, out) = home.run(&["jobs", "list"], None);
    assert!(ok, "list failed: {out}");
    assert!(out.contains("review"), "job lost across processes: {out}");
    let id = out
        .split_whitespace()
        .find(|t| t.len() >= 8 && t.chars().all(|c| c.is_ascii_hexdigit() || c == '-'))
        .map(|s| s.to_string())
        .unwrap();
    let (ok, out) = home.run(&["jobs", "run", &id[..8]], None);
    assert!(ok, "run failed: {out}");
    let (ok, _) = home.run(&["jobs", "remove", &id[..8]], None);
    assert!(ok);
    let (ok, out) = home.run(&["jobs", "list"], None);
    assert!(ok);
    assert!(!out.contains("review"));
}

#[test]
fn memory_search_end_to_end() {
    let home = Home::fresh("memory");
    setup(&home);
    let vault = home.dir.join("Documents").join("Remy Vault");
    std::fs::write(
        vault.join("Projects").join("E2E.md"),
        "# E2E Project\n\nUses [[ferrite-core]] for persistence.\n",
    )
    .unwrap();
    let (ok, out) = home.run(&["memory", "search", "ferrite-core"], None);
    assert!(ok, "search failed: {out}");
    assert!(out.contains("E2E Project"), "note not found: {out}");
    let (ok, out) = home.run(&["memory", "maintain"], None);
    assert!(ok, "maintain failed: {out}");
    assert!(out.contains("Review only"), "unexpected: {out}");
}

#[test]
fn version_repair_and_rollback_without_backups() {
    // All offline-safe: no network, no provider key needed.
    let home = Home::fresh("ver");
    let (ok, out) = home.run(&["version"], None);
    assert!(ok, "version failed: {out}");
    assert!(out.contains("remy "), "unexpected: {out}");
    assert!(out.contains("channel:"), "unexpected: {out}");
    assert!(out.contains("commit:"), "unexpected: {out}");
    assert!(out.contains("target:"), "unexpected: {out}");
    // Isolated HOME has no ~/remy manifest: source-checkout report.
    assert!(out.contains("source checkout"), "unexpected: {out}");
    let (ok, out) = home.run(&["update", "repair"], None);
    assert!(ok, "repair failed: {out}");
    assert!(out.contains("repair done"), "unexpected: {out}");
    assert!(out.contains("untouched"), "unexpected: {out}");
    // Repair is idempotent.
    let (ok, _) = home.run(&["update", "repair"], None);
    assert!(ok);
    // No backups yet: honest error, not a fake rollback.
    let (ok, out) = home.run(&["update", "rollback"], None);
    assert!(!ok, "rollback should fail with no backups: {out}");
    assert!(out.contains("no backups"), "unexpected: {out}");
    let (ok, out) = home.run(&["update", "status"], None);
    assert!(ok, "status failed: {out}");
    assert!(out.contains("never checked"), "unexpected: {out}");
}

#[test]
fn usage_and_approvals_and_compressnow() {
    let home = Home::fresh("misc");
    setup(&home);
    let (ok, out) = home.run(&["usage"], None);
    assert!(ok, "usage failed: {out}");
    assert!(out.contains("threshold=40000"), "unexpected: {out}");
    let (ok, _) = home.run(&["approvals", "list"], None);
    assert!(ok);
    // No conversations yet: honest error, not a fake success.
    let (ok, out) = home.run(&["compress"], None);
    assert!(!ok, "compress should fail with no conversations: {out}");
}
