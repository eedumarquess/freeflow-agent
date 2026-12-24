import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RunDetailPage } from "./RunDetailPage";
import * as api from "../lib/api";

vi.mock("../lib/api");

function renderDetailRoute(): void {
  render(
    <MemoryRouter initialEntries={["/runs/run-1"]}>
      <Routes>
        <Route path="/runs/:runId" element={<RunDetailPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("RunDetailPage", () => {
  beforeEach(() => {
    vi.resetAllMocks();
  });

  it("renders run detail and workflow graph", async () => {
    vi.mocked(api.getRun).mockResolvedValue({
      run_id: "run-1",
      status: "WAITING_APPROVAL_PLAN",
      created_at: "2026-02-20T10:00:00Z",
      updated_at: "2026-02-20T11:00:00Z",
      approvals_state: { pending_gate: "plan" },
      context: { current_diff: "diff --git a/x b/x" },
      edits: { patch_text: "" },
      status_meta: { last_node: "AWAIT_APPROVAL", message: "Waiting for PLAN approval." },
      approvals: [],
      commands: [],
    });
    vi.mocked(api.getRunGraph).mockResolvedValue({
      run_id: "run-1",
      status: "WAITING_APPROVAL_PLAN",
      nodes: [
        { id: "LOAD_CONTEXT", status: "done" },
        { id: "PLAN", status: "done" },
        { id: "AWAIT_APPROVAL", status: "current" },
      ],
    });
    vi.mocked(api.getRunMetrics).mockResolvedValue({
      run_id: "run-1",
      status: "WAITING_APPROVAL_PLAN",
      generated_at: "2026-02-20T11:00:00Z",
      summary: {
        total_duration_sec: 60,
        loop_iters: 0,
        test_failures: 0,
        run_failed: 0,
        total_failures: 0,
      },
      failures: {
        test_failures: 0,
        run_failed: 0,
        total_failures: 0,
      },
      has_node_telemetry: true,
      nodes: [{ node: "PLAN", count: 1, total_duration_sec: 0.2, avg_duration_sec: 0.2 }],
    });
    vi.mocked(api.getArtifact).mockResolvedValue("# Change Request");
    vi.mocked(api.decideGate).mockResolvedValue({
      decision: "approved",
      run: {
        run_id: "run-1",
        status: "APPROVED_PLAN",
      },
    });

    renderDetailRoute();

    expect(await screen.findByText("Run run-1")).toBeInTheDocument();
    expect(screen.getByText("AWAIT_APPROVAL", { selector: ".workflow-node-label" })).toBeInTheDocument();
    expect(await screen.findByText("Change Request")).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole("button", { name: "Approve" })[0]);
    await waitFor(() => {
      expect(api.decideGate).toHaveBeenCalledWith("run-1", "plan", true, "");
    });
  });

  it("can reject pending gate", async () => {
    vi.mocked(api.getRun).mockResolvedValue({
      run_id: "run-1",
      status: "WAITING_APPROVAL_PATCH",
      approvals_state: { pending_gate: "patch" },
      context: { current_diff: "" },
      edits: { patch_text: "" },
      approvals: [],
      commands: [],
    });
    vi.mocked(api.getRunGraph).mockResolvedValue({
      run_id: "run-1",
      status: "WAITING_APPROVAL_PATCH",
      nodes: [{ id: "AWAIT_APPROVAL", status: "current" }],
    });
    vi.mocked(api.getRunMetrics).mockResolvedValue({
      run_id: "run-1",
      status: "WAITING_APPROVAL_PATCH",
      generated_at: "2026-02-20T11:00:00Z",
      summary: {
        total_duration_sec: 10,
        loop_iters: 0,
        test_failures: 0,
        run_failed: 0,
        total_failures: 0,
      },
      failures: {
        test_failures: 0,
        run_failed: 0,
        total_failures: 0,
      },
      has_node_telemetry: false,
      nodes: [{ node: "PLAN", count: 0, total_duration_sec: null, avg_duration_sec: null }],
    });
    vi.mocked(api.getArtifact).mockResolvedValue("# Change Request");
    vi.mocked(api.decideGate).mockResolvedValue({
      decision: "rejected",
      run: {
        run_id: "run-1",
        status: "FAILED",
      },
    });

    renderDetailRoute();
    expect(await screen.findByText("Run run-1")).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: "Reject" })[1]);

    await waitFor(() => {
      expect(api.decideGate).toHaveBeenCalledWith("run-1", "patch", false, "");
    });
  });

  function mockFinalized(run: Partial<Awaited<ReturnType<typeof api.getRun>>>): void {
    vi.mocked(api.getRun).mockResolvedValue({
      run_id: "run-1",
      status: "FINALIZED",
      approvals_state: { pending_gate: null },
      status_meta: { last_node: "FINALIZE", message: "done" },
      approvals: [],
      commands: [],
      ...run,
    });
    vi.mocked(api.getRunGraph).mockResolvedValue({ run_id: "run-1", status: "FINALIZED", nodes: [] });
    vi.mocked(api.getRunMetrics).mockResolvedValue({
      run_id: "run-1",
      status: "FINALIZED",
      generated_at: "2026-02-20T11:00:00Z",
      summary: { total_duration_sec: 1, loop_iters: 0, test_failures: 0, run_failed: 0, total_failures: 0 },
      failures: { test_failures: 0, run_failed: 0, total_failures: 0 },
      has_node_telemetry: false,
      nodes: [],
    });
    vi.mocked(api.getArtifact).mockResolvedValue("# PR Comment");
  }

  it("opens a pull request for a finalized run and shows its link", async () => {
    mockFinalized({});
    vi.mocked(api.createPullRequest).mockResolvedValue({
      run_id: "run-1",
      status: "FINALIZED",
      pr: { url: "https://github.com/acme/repo/pull/9", branch: "agent/run-1", base: "main" },
    });

    renderDetailRoute();

    fireEvent.click(await screen.findByRole("button", { name: "Abrir PR no GitHub" }));
    await waitFor(() => expect(api.createPullRequest).toHaveBeenCalledWith("run-1"));
    const link = await screen.findByRole("link", { name: "https://github.com/acme/repo/pull/9" });
    expect(link).toHaveAttribute("href", "https://github.com/acme/repo/pull/9");
  });

  it("shows the existing PR instead of the button", async () => {
    mockFinalized({ pr: { url: "https://github.com/acme/repo/pull/3", branch: "agent/run-1", base: "main" } });
    renderDetailRoute();
    expect(await screen.findByRole("link", { name: "https://github.com/acme/repo/pull/3" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Abrir PR no GitHub" })).not.toBeInTheDocument();
  });

  it("shows the PR error returned by the API", async () => {
    mockFinalized({});
    vi.mocked(api.createPullRequest).mockRejectedValue(new Error("GitHub integration is disabled"));
    renderDetailRoute();
    fireEvent.click(await screen.findByRole("button", { name: "Abrir PR no GitHub" }));
    expect(await screen.findByText("GitHub integration is disabled")).toBeInTheDocument();
  });

  it("shows the pending LLM patch in the diff viewer instead of the working tree diff", async () => {
    mockFinalized({
      status: "WAITING_APPROVAL_PATCH",
      approvals_state: { pending_gate: "patch" },
      context: { current_diff: "+line from the working tree" },
      edits: { patch_text: "+line from the proposed patch" },
    });

    renderDetailRoute();

    expect(await screen.findByText("+line from the proposed patch")).toBeInTheDocument();
    expect(screen.queryByText("+line from the working tree")).not.toBeInTheDocument();
  });

  it("falls back to the working tree diff when there is no patch", async () => {
    mockFinalized({
      context: { current_diff: "+line from the working tree" },
      edits: { patch_text: "" },
    });

    renderDetailRoute();

    expect(await screen.findByText("+line from the working tree")).toBeInTheDocument();
  });

  it("shows the applied patches when nothing is pending", async () => {
    mockFinalized({
      context: { current_diff: "+line from the working tree" },
      edits: { patch_text: "", applied_diff: "+line from the applied patches" },
    });

    renderDetailRoute();

    expect(await screen.findByText("+line from the applied patches")).toBeInTheDocument();
    expect(screen.queryByText("+line from the working tree")).not.toBeInTheDocument();
  });

  it("shows the pending patch before the applied ones", async () => {
    mockFinalized({
      status: "WAITING_APPROVAL_PATCH",
      approvals_state: { pending_gate: "patch" },
      context: { current_diff: "+line from the working tree" },
      edits: { patch_text: "+line from the proposed patch", applied_diff: "+line from the applied patches" },
    });

    renderDetailRoute();

    expect(await screen.findByText("+line from the proposed patch")).toBeInTheDocument();
    expect(screen.queryByText("+line from the applied patches")).not.toBeInTheDocument();
  });

  it("says that approving applies nothing when the patch gate only shows applied changes", async () => {
    mockFinalized({
      status: "WAITING_APPROVAL_PATCH",
      approvals_state: { pending_gate: "patch" },
      edits: { patch_text: "", applied_diff: "+line from the applied patches" },
    });

    renderDetailRoute();

    expect(await screen.findByText("+line from the applied patches")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /approving applies nothing/ })).toBeInTheDocument();
  });

  it("keeps the plain diff heading when there is a patch to approve", async () => {
    mockFinalized({
      status: "WAITING_APPROVAL_PATCH",
      approvals_state: { pending_gate: "patch" },
      edits: { patch_text: "+line from the proposed patch", applied_diff: "+line from the applied patches" },
    });

    renderDetailRoute();

    expect(await screen.findByRole("heading", { name: "Diff" })).toBeInTheDocument();
  });
});
