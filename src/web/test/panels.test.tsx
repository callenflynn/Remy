import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { RemyApp } from "../components/RemyApp";
import { ApiError } from "../lib/api";
import type { ChatStreamInput } from "../lib/types";
import {
  createMockApi,
  makeApproval,
  makeArtifact,
  makeConversation,
  makeMe,
  makeMemory,
  ownerPerson,
  publicPerson,
  readOnlyTrustedPerson,
  trustedPerson,
} from "./mockApi";

async function openTab(user: ReturnType<typeof userEvent.setup>, tab: string) {
  await user.click(screen.getByRole("button", { name: "Context" }));
  await user.click(await screen.findByRole("tab", { name: tab }));
}

describe("Approval panel", () => {
  it("shows exact approval details and lets only the owner decide other people's requests", async () => {
    const user = userEvent.setup();
    const approvals = [
      makeApproval("appr-friend"),
      makeApproval("appr-self", {
        requested_by_person_id: ownerPerson.id,
        action: "file.write",
        resource: "workspace:notes.md",
      }),
      makeApproval("appr-done", {
        status: "denied",
        decided_at: "2026-12-16T10:05:00.000Z",
        decided_by_person_id: ownerPerson.id,
      }),
    ];
    const { api } = createMockApi({
      me: makeMe(ownerPerson),
      conversations: [makeConversation("conv-a", "Approvals session")],
      approvals,
    });
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await openTab(user, "Approvals");

    const friendCard = await screen.findByTestId("approval-appr-friend");
    expect(within(friendCard).getByText("external_message.send")).toBeInTheDocument();
    expect(
      within(friendCard).getByText("channel:email:friend@example.test"),
    ).toBeInTheDocument();
    expect(within(friendCard).getByText("Send a project update")).toBeInTheDocument();
    expect(within(friendCard).getByText("recipient")).toBeInTheDocument();
    expect(friendCard).toHaveTextContent("recipient: friend@example.test");
    expect(within(friendCard).getByText(/Sends one external message/)).toBeInTheDocument();
    expect(within(friendCard).getByText(/One-time single-use approval/)).toBeInTheDocument();
    expect(within(friendCard).getByText("Awaiting owner decision")).toBeInTheDocument();

    const selfCard = within(screen.getByTestId("approval-appr-self"));
    expect(selfCard.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(selfCard.queryByRole("button", { name: "Deny" })).not.toBeInTheDocument();
    expect(
      selfCard.getByText(/You cannot approve your own request/),
    ).toBeInTheDocument();

    const doneCard = within(screen.getByTestId("approval-appr-done"));
    expect(doneCard.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(doneCard.getByText(/denied by person-owner/)).toBeInTheDocument();

    await user.click(within(friendCard).getByRole("button", { name: "Approve" }));
    await waitFor(() =>
      expect(api.decideApproval).toHaveBeenCalledWith("appr-friend", "approve"),
    );
    await waitFor(() =>
      expect(
        within(screen.getByTestId("approval-appr-friend")).queryByRole("button", {
          name: "Approve",
        }),
      ).not.toBeInTheDocument(),
    );
    expect(
      within(screen.getByTestId("approval-appr-friend")).getByText("approved"),
    ).toBeInTheDocument();
  });

  it("shows safe decision errors and supports deny", async () => {
    const user = userEvent.setup();
    const { api } = createMockApi({
      me: makeMe(ownerPerson),
      conversations: [makeConversation("conv-a", "Approval error")],
      approvals: [makeApproval("appr-friend")],
    });
    vi.mocked(api.decideApproval).mockRejectedValueOnce(
      new ApiError(403, "Approval is expired or already decided."),
    );
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await openTab(user, "Approvals");
    const card = await screen.findByTestId("approval-appr-friend");

    await user.click(within(card).getByRole("button", { name: "Approve" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Approval is expired or already decided.",
    );
    expect(within(card).getByRole("button", { name: "Approve" })).toBeEnabled();

    await user.click(within(card).getByRole("button", { name: "Deny" }));
    await waitFor(() =>
      expect(api.decideApproval).toHaveBeenCalledWith("appr-friend", "deny"),
    );
    await waitFor(() =>
      expect(within(card).getByText("denied")).toBeInTheDocument(),
    );
    expect(within(card).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });

  it("hides decision controls for trusted rank 1 users", async () => {
    const user = userEvent.setup();
    const { api } = createMockApi({
      me: makeMe(trustedPerson),
      conversations: [makeConversation("conv-a", "Shared session")],
      approvals: [
        makeApproval("appr-friend", {
          conversation_id: "conv-a",
          requested_by_person_id: "person-other",
        }),
      ],
    });
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await openTab(user, "Approvals");
    const card = await screen.findByTestId("approval-appr-friend");
    expect(within(card).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Deny" })).not.toBeInTheDocument();
    expect(within(card).getByText("Owner approval required.")).toBeInTheDocument();
  });
});

describe("Memory panel", () => {
  it("supports propose, commit, correct, dispute, archive, restore, and delete", async () => {
    const user = userEvent.setup();
    const { api } = createMockApi({
      me: makeMe(ownerPerson),
      conversations: [makeConversation("conv-a", "Memory session")],
      recentMemories: {
        "conv-a": [
          makeMemory("m-recent", "conv-a", {
            content: "Owner prefers concise updates",
            provenance: "stated",
            claim_status: "stated",
            confidence: 0.9,
          }),
        ],
      },
      archivedMemories: {
        "conv-a": [
          makeMemory("m-archived", "conv-a", {
            content: "Old archived preference",
            state: "archived",
            archived_at: "2026-12-01T09:00:00.000Z",
          }),
        ],
      },
    });
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await openTab(user, "Memory");
    const recentCard = await screen.findByTestId("memory-m-recent");
    expect(within(recentCard).getByText("Owner prefers concise updates")).toBeInTheDocument();
    expect(within(recentCard).getAllByText("stated").length).toBeGreaterThanOrEqual(2);
    expect(within(recentCard).getByText("0.90")).toBeInTheDocument();
    expect(within(recentCard).getByText("chat:turn:1")).toBeInTheDocument();
    expect(screen.getByText("Recent 1 · Archived 1")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Memory content"), "Likes orange tea");
    await user.selectOptions(screen.getByLabelText("Memory type"), "preference");
    await user.selectOptions(screen.getByLabelText("Memory provenance"), "inferred");
    await user.click(screen.getByRole("button", { name: "Propose memory" }));
    await waitFor(() =>
      expect(api.proposeMemory).toHaveBeenCalledWith({
        conversation_id: "conv-a",
        content: "Likes orange tea",
        memory_type: "preference",
        provenance: "inferred",
        importance: 1,
      }),
    );
    const proposedCard = await screen.findByTestId("memory-mem-1");
    expect(within(proposedCard).getByText("Likes orange tea")).toBeInTheDocument();
    expect(within(proposedCard).getByText("proposed")).toBeInTheDocument();
    expect(within(proposedCard).getByText("preference")).toBeInTheDocument();

    await user.click(within(proposedCard).getByRole("button", { name: "Commit" }));
    await waitFor(() => expect(api.commitMemory).toHaveBeenCalledWith("mem-1"));
    await waitFor(() =>
      expect(within(proposedCard).queryByRole("button", { name: "Commit" })).not.toBeInTheDocument(),
    );
    expect(within(proposedCard).getByText("committed")).toBeInTheDocument();

    await user.click(within(proposedCard).getByRole("button", { name: "Correct" }));
    const correctionInput = within(proposedCard).getByLabelText("Correct memory content");
    await user.clear(correctionInput);
    await user.type(correctionInput, "Likes orange tea daily");
    await user.click(within(proposedCard).getByRole("button", { name: "Save correction" }));
    await waitFor(() =>
      expect(api.correctMemory).toHaveBeenCalledWith("mem-1", {
        content: "Likes orange tea daily",
        reason: "Corrected in web app",
      }),
    );
    expect(await within(proposedCard).findByText("Likes orange tea daily")).toBeInTheDocument();

    await user.click(within(proposedCard).getByRole("button", { name: "Dispute" }));
    await user.type(within(proposedCard).getByLabelText("Dispute reason"), "Maybe outdated");
    await user.click(within(proposedCard).getByRole("button", { name: "Confirm dispute" }));
    await waitFor(() =>
      expect(api.disputeMemory).toHaveBeenCalledWith("mem-1", "Maybe outdated"),
    );
    expect(within(proposedCard).getByText("disputed")).toBeInTheDocument();
    expect(within(proposedCard).getByText("Disputed: Maybe outdated")).toBeInTheDocument();

    await user.click(within(proposedCard).getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(api.archiveMemory).toHaveBeenCalledWith("mem-1"));
    const archivedSection = () =>
      screen.getByRole("heading", { name: "Archived" }).closest("section") as HTMLElement;
    const recentSection = () =>
      screen.getByRole("heading", { name: "Recent" }).closest("section") as HTMLElement;
    await waitFor(() =>
      expect(within(archivedSection()).getByTestId("memory-mem-1")).toBeInTheDocument(),
    );
    expect(within(recentSection()).queryByTestId("memory-mem-1")).not.toBeInTheDocument();

    const archivedCard = within(archivedSection()).getByTestId("memory-mem-1");
    await user.click(within(archivedCard).getByRole("button", { name: "Restore" }));
    await waitFor(() => expect(api.restoreMemory).toHaveBeenCalledWith("mem-1"));
    await waitFor(() =>
      expect(within(recentSection()).getByTestId("memory-mem-1")).toBeInTheDocument(),
    );
    expect(within(archivedSection()).queryByTestId("memory-mem-1")).not.toBeInTheDocument();

    const restoredCard = within(recentSection()).getByTestId("memory-mem-1");
    await user.click(within(restoredCard).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(api.deleteMemory).toHaveBeenCalledWith("mem-1"));
    await waitFor(() =>
      expect(screen.queryByTestId("memory-mem-1")).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("Likes orange tea daily")).not.toBeInTheDocument();
  });

  it("searches authorized records with optional archived results and shows propose errors", async () => {
    const user = userEvent.setup();
    const { api } = createMockApi({
      me: makeMe(ownerPerson),
      conversations: [makeConversation("conv-a", "Search session")],
      recentMemories: {
        "conv-a": [
          makeMemory("m-tea", "conv-a", { content: "Likes tea" }),
          makeMemory("m-city", "conv-a", { content: "Lives in Lisbon" }),
        ],
      },
      archivedMemories: {
        "conv-a": [
          makeMemory("m-arch", "conv-a", {
            content: "Archived tea note",
            state: "archived",
          }),
        ],
      },
    });
    vi.mocked(api.proposeMemory).mockRejectedValueOnce(
      new ApiError(403, "Memory writes require explicit authorization."),
    );
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await openTab(user, "Memory");
    await screen.findByTestId("memory-m-tea");

    await user.type(screen.getByLabelText("Memory content"), "Blocked memory");
    await user.click(screen.getByRole("button", { name: "Propose memory" }));
    expect(
      await screen.findByText("Memory writes require explicit authorization."),
    ).toBeInTheDocument();

    await user.type(screen.getByLabelText("Search memories"), "tea");
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() =>
      expect(api.searchMemories).toHaveBeenCalledWith("tea", "conv-a", false),
    );
    const resultsSection = () =>
      screen.getByRole("heading", { name: "Search results" }).closest("section") as HTMLElement;
    await waitFor(() => expect(within(resultsSection()).getByTestId("memory-m-tea")).toBeInTheDocument());
    expect(within(resultsSection()).queryByTestId("memory-m-city")).not.toBeInTheDocument();
    expect(within(resultsSection()).queryByTestId("memory-m-arch")).not.toBeInTheDocument();

    await user.click(screen.getByLabelText("Include archived"));
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() =>
      expect(api.searchMemories).toHaveBeenCalledWith("tea", "conv-a", true),
    );
    await waitFor(() => expect(within(resultsSection()).getByTestId("memory-m-arch")).toBeInTheDocument());

    await user.click(within(resultsSection()).getByRole("button", { name: "Clear" }));
    expect(screen.queryByRole("heading", { name: "Search results" })).not.toBeInTheDocument();
  });

  it("renders read-only memory access for trusted users without memory:write", async () => {
    const user = userEvent.setup();
    const { api } = createMockApi({
      me: makeMe(readOnlyTrustedPerson),
      conversations: [makeConversation("conv-a", "Shared memory")],
      recentMemories: {
        "conv-a": [
          makeMemory("m-shared", "conv-a", {
            content: "Shared preference",
            owner_person_id: ownerPerson.id,
          }),
        ],
      },
    });
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await openTab(user, "Memory");
    const card = await screen.findByTestId("memory-m-shared");
    expect(screen.getByText(/Read-only memory access/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Memory content")).not.toBeInTheDocument();
    for (const name of ["Commit", "Correct", "Dispute", "Archive", "Restore", "Delete"]) {
      expect(within(card).queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(screen.getByLabelText("Search memories")).toBeInTheDocument();
    expect(screen.getByText("Read-only memory access. Write capability is required to change records.")).toBeInTheDocument();
  });

  it("keeps public rank 2 users in local chat with no memory or approval access", async () => {
    const user = userEvent.setup();
    const { api } = createMockApi({
      me: makeMe(publicPerson),
      conversations: [makeConversation("conv-private", "Private owner chat")],
      recentMemories: {
        "conv-private": [makeMemory("m-private", "conv-private", { content: "Private secret" })],
      },
      approvals: [makeApproval("appr-private", { conversation_id: "conv-private" })],
    });
    render(<RemyApp api={api} />);
    expect(await screen.findByText("Start a conversation.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Public chat" })).toBeInTheDocument();
    expect(screen.queryByText("Private owner chat")).not.toBeInTheDocument();
    expect(screen.queryByText("Private secret")).not.toBeInTheDocument();
    expect(api.listConversations).not.toHaveBeenCalled();
    expect(api.listRecentMemories).not.toHaveBeenCalled();
    expect(api.listApprovals).not.toHaveBeenCalled();

    await openTab(user, "Memory");
    expect(
      screen.getByText(/Memory is not available for public chat/),
    ).toBeInTheDocument();
    expect(screen.queryByLabelText("Memory content")).not.toBeInTheDocument();
    expect(screen.queryByText("Private secret")).not.toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Approvals" }));
    expect(
      screen.getByText("No approval requests for this conversation."),
    ).toBeInTheDocument();
    expect(screen.queryByText("appr-private")).not.toBeInTheDocument();
  });
});

describe("Artifact panel", () => {
  it("renders charts with table fallback, tables, code, markdown, and honest image states", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    const anchorClick = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);
    const artifacts = [
      makeArtifact("art-chart", "conv-a", {
        artifact_type: "chart",
        title: "Revenue",
        payload: {
          chart_type: "line",
          title: "Revenue",
          labels: ["Q1", "Q2"],
          series: [{ name: "Sales", values: [10, 20] }],
          x_axis_label: "Quarter",
          y_axis_label: "USD",
          annotations: [{ label: "Launch" }],
          source: "Ledger",
          theme: { name: "dark" },
        },
      }),
      makeArtifact("art-table", "conv-a", {
        artifact_type: "table",
        title: "Team table",
        payload: {
          columns: ["Name", "Score"],
          rows: [
            ["Ada", 10],
            ["Grace", null],
          ],
        },
      }),
      makeArtifact("art-code", "conv-a", {
        artifact_type: "code",
        title: "Snippet",
        payload: { content: "const y = 2;", language: "ts" },
      }),
      makeArtifact("art-markdown", "conv-a", {
        artifact_type: "markdown",
        title: "Notes doc",
        payload: { content: "## Notes\n\nSafe **bold**" },
      }),
      makeArtifact("art-image-failed", "conv-a", {
        artifact_type: "image",
        title: "Hero image",
        status: "failed",
        error_code: "provider_not_configured",
        error_message: "Image provider is not configured.",
        payload: {},
      }),
      makeArtifact("art-image-ready", "conv-a", {
        artifact_type: "image",
        title: "Sunrise",
        status: "ready",
        content_url: "/v1/artifacts/art-image-ready/content",
        provider: "openai-images",
        model: "img-model",
        alt_text: "Orange sunrise over hills",
        payload: {},
      }),
      makeArtifact("art-image-pending", "conv-a", {
        artifact_type: "image",
        title: "Pending art",
        status: "pending",
        payload: {},
      }),
    ];
    const { api } = createMockApi({
      me: makeMe(ownerPerson, {
        images: { configured: false, provider: null, model: null },
      }),
      conversations: [
        makeConversation("conv-a", "Artifacts session"),
        makeConversation("conv-b", "Other session"),
      ],
      artifacts: {
        "conv-a": artifacts,
        "conv-b": [
          makeArtifact("art-beta", "conv-b", {
            artifact_type: "text",
            title: "Beta artifact",
            payload: { content: "Only beta" },
          }),
        ],
      },
      imageResult: { url: "blob:mock-image", mediaType: "image/png" },
      retryResult: (artifact) =>
        makeArtifact(artifact.id, artifact.conversation_id, {
          artifact_type: "image",
          title: "Hero image",
          status: "ready",
          content_url: `/v1/artifacts/${artifact.id}/content`,
          provider: "openai-images",
          model: "img-model",
          alt_text: "Orange sunrise over hills",
          payload: {},
        }),
    });
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await openTab(user, "Artifacts");

    const chartCard = await screen.findByTestId("artifact-art-chart");
    await waitFor(() => expect(within(chartCard).getByRole("heading", { name: "Revenue" })).toBeInTheDocument());
    const chartSvg = within(chartCard).getByRole("img", { name: "Revenue" });
    expect(chartSvg.tagName.toLowerCase()).toBe("svg");
    expect(chartCard.querySelector("polyline")).not.toBeNull();
    expect(chartSvg.querySelectorAll("circle").length).toBeGreaterThanOrEqual(2);
    expect(within(chartCard).getByText("Sales")).toBeInTheDocument();
    expect(within(chartCard).getByText("Launch")).toBeInTheDocument();
    expect(within(chartCard).getByText("Source: Ledger")).toBeInTheDocument();
    await user.click(within(chartCard).getByRole("button", { name: "Show table" }));
    const chartTable = within(chartCard).getByRole("table", { name: "Revenue data table" });
    expect(within(chartTable).getByText("Q1")).toBeInTheDocument();
    expect(within(chartTable).getByText("10")).toBeInTheDocument();
    await user.click(within(chartCard).getByRole("button", { name: "Show chart" }));
    expect(within(chartCard).getByRole("img", { name: "Revenue" })).toBeInTheDocument();

    const tableCard = screen.getByTestId("artifact-art-table");
    const table = within(tableCard).getByRole("table", { name: "Team table data table" });
    expect(within(table).getByText("Ada")).toBeInTheDocument();
    expect(within(table).getByText("—")).toBeInTheDocument();

    const codeCard = screen.getByTestId("artifact-art-code");
    expect(within(codeCard).getByText("const y = 2;")).toBeInTheDocument();
    await user.click(within(codeCard).getByRole("button", { name: "Copy code" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("const y = 2;"));

    const markdownCard = screen.getByTestId("artifact-art-markdown");
    expect(within(markdownCard).getByText("Notes")).toBeInTheDocument();
    expect(within(markdownCard).getByText("bold").tagName).toBe("STRONG");

    const failedCard = screen.getByTestId("artifact-art-image-failed");
    expect(
      within(failedCard).getByText("Image provider is not configured."),
    ).toBeInTheDocument();
    expect(within(failedCard).getByText(/IMAGE_PROVIDER_API_KEY/)).toBeInTheDocument();
    expect(within(failedCard).queryByRole("img")).not.toBeInTheDocument();
    expect(failedCard.querySelector("img")).toBeNull();
    await user.click(within(failedCard).getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(api.retryArtifact).toHaveBeenCalledWith("art-image-failed"),
    );
    expect(api.getArtifactImage).toHaveBeenCalledWith("art-image-failed", expect.anything());
    const retriedImage = await within(failedCard).findByRole("img", {
      name: "Orange sunrise over hills",
    });
    expect(retriedImage).toHaveAttribute("src", "blob:mock-image");
    expect(
      within(failedCard).getByText("Provider: openai-images · Model: img-model"),
    ).toBeInTheDocument();

    const readyCard = screen.getByTestId("artifact-art-image-ready");
    const readyImage = await within(readyCard).findByRole("img", {
      name: "Orange sunrise over hills",
    });
    expect(readyImage).toHaveAttribute("src", "blob:mock-image");
    expect(
      within(readyCard).getByText("Provider: openai-images · Model: img-model"),
    ).toBeInTheDocument();

    const pendingCard = screen.getByTestId("artifact-art-image-pending");
    expect(within(pendingCard).getByText("Generating image…")).toBeInTheDocument();
    expect(within(pendingCard).queryByRole("img")).not.toBeInTheDocument();

    await user.click(within(codeCard).getByRole("button", { name: "Export" }));
    await waitFor(() => expect(api.exportArtifact).toHaveBeenCalledWith("art-code"));
    expect(
      await within(codeCard).findByRole("button", { name: "Exported" }),
    ).toBeInTheDocument();
    expect(anchorClick).toHaveBeenCalled();

    await user.click(within(tableCard).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(api.deleteArtifact).toHaveBeenCalledWith("art-table"));
    await waitFor(() =>
      expect(screen.queryByTestId("artifact-art-table")).not.toBeInTheDocument(),
    );

    await user.click(screen.getByRole("button", { name: "Other session" }));
    const betaCard = await screen.findByTestId("artifact-art-beta");
    expect(within(betaCard).getByText("Only beta")).toBeInTheDocument();
    expect(screen.queryByTestId("artifact-art-chart")).not.toBeInTheDocument();
    expect(screen.queryByText("Revenue")).not.toBeInTheDocument();
    expect(api.listArtifacts).toHaveBeenCalledWith("conv-b");
    anchorClick.mockRestore();
  });

  it("hides write-only artifact controls for read-only trusted users", async () => {
    const user = userEvent.setup();
    const { api } = createMockApi({
      me: makeMe(readOnlyTrustedPerson),
      conversations: [makeConversation("conv-a", "Shared artifacts")],
      artifacts: {
        "conv-a": [
          makeArtifact("art-failed-image", "conv-a", {
            artifact_type: "image",
            title: "Shared image",
            status: "failed",
            error_code: "provider_not_configured",
            error_message: "Image provider is not configured.",
            payload: {},
          }),
        ],
      },
    });
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await openTab(user, "Artifacts");
    const card = await screen.findByTestId("artifact-art-failed-image");
    expect(within(card).getByText("Image provider is not configured.")).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Export" })).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });

  it("adds scoped streamed artifacts only to the matching conversation", async () => {
    const user = userEvent.setup();
    const streamChat = vi.fn(async (input: ChatStreamInput) => {
      const scope = {
        person_id: personIdForStream(),
        conversation_id: input.conversationId,
        request_id: input.requestId,
      };
      input.onEvent({ event: "ready", data: { status: "connected", ...scope } });
      input.onEvent({
        event: "artifact_chart",
        data: {
          artifact_id: "art-stream",
          artifact_type: "chart",
          title: "Scoped chart",
          chart: {
            chart_type: "bar",
            title: "Scoped chart",
            labels: ["X", "Y"],
            series: [{ name: "Count", values: [1, 2] }],
          },
          ...scope,
        },
      });
      input.onEvent({
        event: "artifact_completed",
        data: {
          conversation_id: "conv-b",
          artifact_id: "art-other",
          artifact_type: "chart",
          title: "Other session chart",
          person_id: scope.person_id,
          request_id: input.requestId,
        },
      });
      input.onEvent({
        event: "artifact_completed",
        data: {
          artifact: makeArtifact("art-stream", "conv-a", {
            artifact_type: "chart",
            title: "Scoped chart",
            payload: {
              chart_type: "bar",
              title: "Scoped chart",
              labels: ["X", "Y"],
              series: [{ name: "Count", values: [1, 2] }],
            },
          }),
          ...scope,
        },
      });
      input.onEvent({ event: "done", data: { status: "complete", terminal: true, ...scope } });
    });
    const { api } = createMockApi({
      me: makeMe(ownerPerson),
      conversations: [
        makeConversation("conv-a", "Alpha"),
        makeConversation("conv-b", "Beta"),
      ],
      streamChat,
    });
    render(<RemyApp api={api} />);
    await screen.findByText("Start a conversation.");
    await user.type(screen.getByLabelText("Message"), "make a chart");
    await user.click(screen.getByRole("button", { name: "Send" }));

    const chartCard = await screen.findByTestId("artifact-art-stream");
    expect(within(chartCard).getByRole("img", { name: "Scoped chart" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Artifacts" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.queryByText("Other session chart")).not.toBeInTheDocument();
    expect(screen.queryByTestId("artifact-art-other")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Beta" }));
    await screen.findByRole("heading", { name: "Beta" });
    expect(await screen.findByText("No artifacts for this conversation.")).toBeInTheDocument();
    expect(screen.queryByTestId("artifact-art-stream")).not.toBeInTheDocument();
    expect(screen.queryByText("Scoped chart")).not.toBeInTheDocument();
  });
});

function personIdForStream(): string {
  return ownerPerson.id;
}
