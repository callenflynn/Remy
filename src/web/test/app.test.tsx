import fs from "node:fs";
import path from "node:path";

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { RemyApp } from "../components/RemyApp";
import { ApiError } from "../lib/api";
import type { ChatStreamInput } from "../lib/types";
import {
  createMockApi,
  makeConversation,
  makeMe,
  makeMessage,
  ownerPerson,
} from "./mockApi";

function scopeFor(input: ChatStreamInput) {
  return {
    person_id: "person-owner",
    conversation_id: input.conversationId,
    request_id: input.requestId,
  };
}

function delay(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

describe("RemyApp chat and sessions", () => {
  it("shows an empty chat with honest agent naming and starts a new session", async () => {
    const user = userEvent.setup();
    const { api } = createMockApi({ conversations: [] });
    render(<RemyApp api={api} />);

    expect(await screen.findByText("Start a conversation.")).toBeInTheDocument();
    expect(screen.getAllByText("Remy").length).toBeGreaterThan(0);
    expect(screen.getByTestId("provider-summary")).toHaveTextContent(
      "Chat provider: not configured",
    );

    await user.click(screen.getByRole("button", { name: "New conversation" }));
    await waitFor(() =>
      expect(api.createConversation).toHaveBeenCalledWith("New conversation"),
    );
    expect(
      await screen.findByRole("heading", { name: "New conversation" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Message")).toBeInTheDocument();
  });

  it("keeps the full prefix when searching detected models by keyboard", async () => {
    const user = userEvent.setup();
    const { api } = createMockApi({
      setupRequired: true,
      discoveredModels: ["alpha-chat", "abacus-chat", "beta-chat"],
    });
    render(<RemyApp api={api} />);

    const providerKey = await screen.findByLabelText("Provider API key");
    await user.type(providerKey, "test-key");
    await user.click(screen.getByRole("button", { name: "Detect available models" }));
    const modelSelect = await screen.findByLabelText("Detected models");
    await user.click(modelSelect);
    await user.keyboard("ab");

    expect(modelSelect).toHaveValue("abacus-chat");
  });

  it("isolates sessions and supports search, rename, archive, restore, and delete", async () => {
    const user = userEvent.setup();
    const conversations = [
      makeConversation("conv-a", "Alpha notes"),
      makeConversation("conv-b", "Beta notes"),
    ];
    const { api } = createMockApi({
      conversations,
      messages: {
        "conv-a": [
          makeMessage("m1", "conv-a", "user", "alpha hello"),
          makeMessage("m2", "conv-a", "assistant", "alpha reply"),
        ],
        "conv-b": [makeMessage("m3", "conv-b", "user", "beta hello")],
      },
    });
    render(<RemyApp api={api} />);

    expect(await screen.findByText("alpha reply")).toBeInTheDocument();
    expect(screen.queryByText("beta hello")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Beta notes" }));
    expect(await screen.findByText("beta hello")).toBeInTheDocument();
    expect(screen.queryByText("alpha reply")).not.toBeInTheDocument();
    expect(screen.queryByText("alpha hello")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Alpha notes" }));
    expect(await screen.findByText("alpha reply")).toBeInTheDocument();
    expect(screen.queryByText("beta hello")).not.toBeInTheDocument();

    const search = screen.getByLabelText("Search conversations");
    await user.type(search, "Beta");
    expect(screen.getByRole("button", { name: "Beta notes" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Alpha notes" })).not.toBeInTheDocument();
    await user.clear(search);

    await user.click(screen.getByRole("button", { name: "Rename Alpha notes" }));
    const titleInput = screen.getByLabelText("Conversation title");
    await user.clear(titleInput);
    await user.type(titleInput, "Alpha renamed");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(api.renameConversation).toHaveBeenCalledWith("conv-a", "Alpha renamed"),
    );
    expect(
      await screen.findByRole("heading", { name: "Alpha renamed" }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Archive Alpha renamed" }));
    await waitFor(() => expect(api.archiveConversation).toHaveBeenCalledWith("conv-a"));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Alpha renamed" })).not.toBeInTheDocument(),
    );

    await user.click(screen.getByLabelText("Show archived"));
    expect(
      await screen.findByRole("button", { name: "Alpha renamed" }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Restore Alpha renamed" }));
    await waitFor(() => expect(api.restoreConversation).toHaveBeenCalledWith("conv-a"));
    await user.click(screen.getByLabelText("Show archived"));

    await user.click(screen.getByRole("button", { name: "Delete Beta notes" }));
    await waitFor(() => expect(api.deleteConversation).toHaveBeenCalledWith("conv-b"));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Beta notes" })).not.toBeInTheDocument(),
    );
  });

  it("streams tokens with markdown, safe links, code copy, honest tok/s, and persistence", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    const streamChat = vi.fn(async (input: ChatStreamInput) => {
      const scope = scopeFor(input);
      input.onEvent({ event: "ready", data: { status: "connected", ...scope } });
      await delay(25);
      input.onEvent({ event: "token", data: { text: "**Hello** and `code`", ...scope } });
      await delay(12);
      input.onEvent({
        event: "token",
        data: {
          text:
            "\n\n```ts\nconst x = 1;\n```\n\n[site](https://example.com) [bad](javascript:alert(1)) <script>alert(1)</script>",
          ...scope,
        },
      });
      await delay(12);
      input.onEvent({ event: "done", data: { status: "complete", terminal: true, ...scope } });
    });
    const { api } = createMockApi({
      conversations: [makeConversation("conv-a", "Streaming")],
      streamChat,
    });
    const { container } = render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");

    await user.type(screen.getByLabelText("Message"), "Hi there");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() =>
      expect(api.appendMessage).toHaveBeenCalledWith("conv-a", {
        role: "user",
        content: "Hi there",
      }),
    );
    expect(screen.getByTestId("stream-rate")).toHaveTextContent("Streaming");
    expect(screen.getByTestId("stream-rate").textContent).not.toMatch(/tok\/s/);

    await waitFor(() =>
      expect(screen.getByTestId("stream-rate").textContent).toMatch(/tok\/s/),
    );
    const rateText = screen.getByTestId("stream-rate").textContent ?? "";
    expect(parseFloat(rateText)).toBeGreaterThan(0);

    const strong = await screen.findByText("Hello");
    expect(strong.tagName).toBe("STRONG");
    expect(screen.getByText("code").tagName).toBe("CODE");
    expect(await screen.findByText("const x = 1;")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Copy code" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("const x = 1;"));
    expect(screen.getByRole("button", { name: "Copy code" })).toHaveTextContent("Copied");

    const safeLink = screen.getByRole("link", { name: "site" });
    expect(safeLink).toHaveAttribute("href", "https://example.com");
    expect(safeLink).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.queryByRole("link", { name: "bad" })).not.toBeInTheDocument();
    expect(container.querySelector("script")).toBeNull();
    expect(container.textContent).toContain("<script>alert(1)</script>");

    await waitFor(() =>
      expect(screen.getByTestId("stream-rate")).toHaveTextContent("Complete"),
    );
    expect(screen.getAllByTestId("message-assistant")).toHaveLength(1);
    await waitFor(() =>
      expect(api.appendMessage).toHaveBeenCalledWith("conv-a", {
        role: "assistant",
        content: expect.stringContaining("Hello"),
      }),
    );
    expect(screen.getByTestId("message-assistant")).toHaveTextContent("complete");
  });

  it("shows provider failure honestly and supports retry", async () => {
    const user = userEvent.setup();
    let calls = 0;
    const streamChat = vi.fn(async (input: ChatStreamInput) => {
      calls += 1;
      const scope = scopeFor(input);
      input.onEvent({ event: "ready", data: { status: "connected", ...scope } });
      if (calls === 1) {
        input.onEvent({
          event: "error",
          data: {
            code: "provider_not_configured",
            message: "Set PROVIDER_API_KEY and PROVIDER_MODEL before starting a chat.",
            terminal: true,
            ...scope,
          },
        });
        return;
      }
      input.onEvent({ event: "token", data: { text: "Recovered answer", ...scope } });
      input.onEvent({ event: "done", data: { status: "complete", terminal: true, ...scope } });
    });
    const { api } = createMockApi({
      conversations: [makeConversation("conv-a", "Retry flow")],
      streamChat,
    });
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await user.type(screen.getByLabelText("Message"), "Hello agent");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByText("Provider not configured")).toBeInTheDocument();
    expect(screen.getByText(/PROVIDER_API_KEY/)).toBeInTheDocument();
    expect(screen.queryByTestId("message-assistant")).not.toBeInTheDocument();
    expect(screen.queryByText("Recovered answer")).not.toBeInTheDocument();
    expect(screen.getByTestId("stream-rate")).toHaveTextContent("Failed");

    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Recovered answer")).toBeInTheDocument();
    expect(streamChat).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("Provider not configured")).not.toBeInTheDocument();
    const userAppends = vi
      .mocked(api.appendMessage)
      .mock.calls.filter(([, payload]) => payload.role === "user");
    expect(userAppends).toHaveLength(1);
    expect(screen.getByTestId("message-assistant")).toHaveTextContent("complete");
  });

  it("cancels only the active stream and can retry cleanly", async () => {
    const user = userEvent.setup();
    let aborted = false;
    let calls = 0;
    const streamChat = vi.fn((input: ChatStreamInput) => {
      calls += 1;
      const scope = scopeFor(input);
      if (calls === 1) {
        return new Promise<void>((_resolve, reject) => {
          input.onEvent({ event: "ready", data: { status: "connected", ...scope } });
          input.onEvent({ event: "token", data: { text: "partial answer", ...scope } });
          input.signal?.addEventListener("abort", () => {
            aborted = true;
            reject(new DOMException("Aborted", "AbortError"));
          });
        });
      }
      input.onEvent({ event: "ready", data: { status: "connected", ...scope } });
      input.onEvent({ event: "token", data: { text: "complete answer", ...scope } });
      input.onEvent({ event: "done", data: { status: "complete", terminal: true, ...scope } });
      return Promise.resolve();
    });
    const { api } = createMockApi({
      conversations: [makeConversation("conv-a", "Cancel")],
      streamChat,
    });
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await user.type(screen.getByLabelText("Message"), "slow request");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByText("partial answer")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(aborted).toBe(true));
    expect(screen.getByTestId("stream-rate")).toHaveTextContent("Stopped");
    expect(screen.getByText("Generation stopped")).toBeInTheDocument();
    expect(screen.getByTestId("message-assistant")).toHaveTextContent("cancelled");

    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("complete answer")).toBeInTheDocument();
    expect(screen.queryByText("partial answer")).not.toBeInTheDocument();
    expect(streamChat).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("message-assistant")).toHaveTextContent("complete");
    expect(screen.queryByText("Generation stopped")).not.toBeInTheDocument();
  });

  it("keeps streaming state and output isolated when switching sessions", async () => {
    const user = userEvent.setup();
    let releaseToken: () => void = () => undefined;
    let releaseDone: () => void = () => undefined;
    const tokenGate = new Promise<void>((resolve) => {
      releaseToken = resolve;
    });
    const doneGate = new Promise<void>((resolve) => {
      releaseDone = resolve;
    });
    const streamChat = vi.fn(async (input: ChatStreamInput) => {
      const scope = scopeFor(input);
      input.onEvent({ event: "ready", data: { status: "connected", ...scope } });
      await tokenGate;
      input.onEvent({ event: "token", data: { text: "alpha stream", ...scope } });
      await doneGate;
      input.onEvent({ event: "done", data: { status: "complete", terminal: true, ...scope } });
    });
    const { api } = createMockApi({
      conversations: [
        makeConversation("conv-a", "Alpha"),
        makeConversation("conv-b", "Beta"),
      ],
      streamChat,
    });
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await user.type(screen.getByLabelText("Message"), "go alpha");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(streamChat).toHaveBeenCalledTimes(1));

    await user.click(screen.getByRole("button", { name: "Beta" }));
    expect(await screen.findByRole("heading", { name: "Beta" })).toBeInTheDocument();
    expect(screen.getByTestId("stream-rate")).toHaveTextContent("Idle");
    expect(screen.queryByText("go alpha")).not.toBeInTheDocument();

    releaseToken();
    await delay(10);
    expect(screen.queryByText("alpha stream")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Alpha" }));
    expect(await screen.findByText("alpha stream")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
    releaseDone();
    await waitFor(() =>
      expect(screen.getByTestId("stream-rate")).toHaveTextContent("Complete"),
    );
    expect(screen.getByTestId("message-assistant")).toHaveTextContent("complete");
  });

  it("supports mobile navigation, settings, theme switching, and never displays secrets", async () => {
    const user = userEvent.setup();
    const { api } = createMockApi({
      me: makeMe(ownerPerson, {
        chat: { configured: true, provider: "hermes", model: "chat-model" },
        images: { configured: false, provider: null, model: null },
        connectors: {
          discord: { configured: true, provider: "discord-rest", model: null },
          telegram: { configured: false, provider: null, model: null },
        },
      }),
      conversations: [makeConversation("conv-a", "Settings session")],
    });
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");

    const sidebar = screen.getByLabelText("Conversations");
    expect(sidebar).toHaveAttribute("data-open", "false");
    await user.click(screen.getByRole("button", { name: "Open conversations" }));
    expect(sidebar).toHaveAttribute("data-open", "true");
    await user.click(screen.getByRole("button", { name: "Close navigation overlay" }));
    expect(sidebar).toHaveAttribute("data-open", "false");

    await user.click(screen.getByRole("button", { name: "Settings" }));
    expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
    expect(screen.getByText("Configured (hermes)")).toBeInTheDocument();
    expect(screen.getByText("chat-model")).toBeInTheDocument();
    expect(screen.getAllByText("Not configured").length).toBeGreaterThan(0);
    expect(screen.getByText(/IMAGE_PROVIDER_API_KEY/)).toBeInTheDocument();
    expect(screen.getByText("Discord connector: Configured (discord-rest)")).toBeInTheDocument();
    expect(screen.getByText("Telegram connector: Not configured")).toBeInTheDocument();

    const frame = document.querySelector(".app-frame");
    expect(frame).toHaveAttribute("data-theme", "dark");
    await user.click(screen.getByRole("button", { name: "Switch to light theme" }));
    expect(frame).toHaveAttribute("data-theme", "light");
    expect(
      screen.getByRole("button", { name: "Switch to dark theme" }),
    ).toBeInTheDocument();

    const nameInput = screen.getByLabelText("Agent display name");
    await user.clear(nameInput);
    await user.type(nameInput, "Ada");
    expect(screen.getAllByText("Ada").length).toBeGreaterThan(0);

    const sessionSection = screen
      .getByRole("heading", { name: "Session and security" })
      .closest("section");
    expect(sessionSection).not.toBeNull();
    expect(within(sessionSection as HTMLElement).getByText("owner")).toBeInTheDocument();
    expect(
      within(sessionSection as HTMLElement).getByText("Password session (HttpOnly cookie)"),
    ).toBeInTheDocument();
    expect(within(sessionSection as HTMLElement).getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Access token")).not.toBeInTheDocument();
  });

  it("signs in with username and password and signs out", async () => {
    const user = userEvent.setup();
    const { api } = createMockApi({
      unauthenticated: true,
      conversations: [makeConversation("conv-a", "Signed in")],
      login: vi.fn(async (username: string, password: string) => {
        if (username !== "owner" || password !== "correct-password") {
          throw new ApiError(401, "Invalid username or password.");
        }
        return makeMe();
      }),
    });
    render(<RemyApp api={api} />);
    expect(
      await screen.findByRole("heading", { name: "Sign in to your workspace" }),
    ).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain("Access token");

    await user.type(screen.getByLabelText("Username"), "owner");
    await user.type(screen.getByLabelText("Password"), "wrong-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username or password.");

    await user.clear(screen.getByLabelText("Password"));
    await user.type(screen.getByLabelText("Password"), "correct-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("Start a conversation.")).toBeInTheDocument();
    expect(api.login).toHaveBeenLastCalledWith("owner", "correct-password");
    expect(document.body.innerHTML).not.toContain("correct-password");

    await user.click(screen.getByRole("button", { name: "Settings" }));
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(
      await screen.findByRole("heading", { name: "Sign in to your workspace" }),
    ).toBeInTheDocument();
    expect(api.logout).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem("remy.apiToken")).toBeNull();
  });

  it("defines responsive CSS rules for drawer navigation and full-screen panels", () => {
    const css = fs.readFileSync(
      path.resolve(process.cwd(), "src/web/app/globals.css"),
      "utf8",
    );
    expect(css).toContain("@media (max-width: 960px)");
    expect(css).toContain("@media (max-width: 560px)");
    expect(css).toMatch(/\.sidebar\.open/);
    expect(css).toMatch(/\.context-panel\s*\{[^}]*position:\s*fixed/);
  });
});
