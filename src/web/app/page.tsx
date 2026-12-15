"use client";

import { FormEvent, useMemo, useState } from "react";

type Message = { role: "user" | "assistant"; content: string };
type Session = { id: string; title: string; messages: Message[] };

const apiUrl = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

const initialSessions: Session[] = [
  { id: "new", title: "New conversation", messages: [] },
];

export default function HomePage() {
  const [sessions, setSessions] = useState(initialSessions);
  const [activeId, setActiveId] = useState("new");
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const active = useMemo(
    () => sessions.find((session) => session.id === activeId) ?? sessions[0],
    [activeId, sessions],
  );

  function updateMessages(messages: Message[]) {
    setSessions((current) =>
      current.map((session) => (session.id === active.id ? { ...session, messages } : session)),
    );
  }

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || busy) return;

    const nextMessages = [...active.messages, { role: "user" as const, content: text }];
    updateMessages(nextMessages);
    setDraft("");
    setBusy(true);

    try {
      const response = await fetch(`${apiUrl}/v1/chat/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: nextMessages }),
      });
      if (!response.body) throw new Error("The API returned no stream.");

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let assistant = "";

      while (true) {
        const { value, done } = await reader.read();
        buffer += decoder.decode(value ?? new Uint8Array(), { stream: !done });
        const frames = buffer.split("\n\n");
        buffer = frames.pop() ?? "";
        for (const frame of frames) {
          const dataLine = frame.split("\n").find((line) => line.startsWith("data: "));
          if (!dataLine) continue;
          const payload = JSON.parse(dataLine.slice(6)) as { text?: string; message?: string };
          if (payload.text) {
            assistant += payload.text;
            updateMessages([...nextMessages, { role: "assistant", content: assistant }]);
          }
          if (payload.message) {
            assistant = payload.message;
            updateMessages([...nextMessages, { role: "assistant", content: assistant }]);
          }
        }
        if (done) break;
      }
    } catch (error) {
      updateMessages([
        ...nextMessages,
        {
          role: "assistant",
          content: error instanceof Error ? error.message : "The request failed.",
        },
      ]);
    } finally {
      setBusy(false);
    }
  }

  function addSession() {
    const id = crypto.randomUUID();
    setSessions((current) => [...current, { id, title: "New conversation", messages: [] }]);
    setActiveId(id);
  }

  return (
    <main className="shell">
      <aside className="sidebar">
        <div className="brand">REMY</div>
        <button className="new-session" onClick={addSession}>+ New session</button>
        <nav aria-label="Sessions">
          {sessions.map((session) => (
            <button
              className={`session ${session.id === active.id ? "active" : ""}`}
              key={session.id}
              onClick={() => setActiveId(session.id)}
            >
              {session.title}
            </button>
          ))}
        </nav>
        <div className="sidebar-foot">TOKENS / --</div>
      </aside>

      <section className="chat" aria-label="Chat">
        <header className="chat-header">
          <div><span className="status-dot" /> {active.title}</div>
          <span className="muted">LOCAL SHELL</span>
        </header>
        <div className="messages" aria-live="polite">
          {active.messages.length === 0 ? (
            <div className="empty-state">
              <p className="eyebrow">Remy</p>
              <h1>Start a conversation.</h1>
              <p>The chat shell is connected to the FastAPI SSE endpoint. Configure a provider to receive an answer.</p>
            </div>
          ) : (
            active.messages.map((message, index) => (
              <article className={`message ${message.role}`} key={`${message.role}-${index}`}>
                <span className="message-role">{message.role}</span>
                <p>{message.content}</p>
              </article>
            ))
          )}
        </div>
        <form className="composer" onSubmit={send}>
          <textarea
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            placeholder="Write a message..."
            aria-label="Message"
            rows={2}
          />
          <button type="submit" disabled={busy || !draft.trim()}>{busy ? "Sending" : "Send"}</button>
        </form>
      </section>
    </main>
  );
}
