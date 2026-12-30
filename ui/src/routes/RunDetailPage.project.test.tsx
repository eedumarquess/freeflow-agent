import { fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../lib/api";
import { deferred, goTo, linkTarget, PROJECT, projectStatus, renderApp, runData } from "../test/projectApp";
import type { RunData } from "../types";

vi.mock("../lib/api", async (importOriginal) =>
  (await import("../test/apiMock")).mockedApi(await importOriginal<object>()),
);

async function openRun(overrides: Partial<RunData> = {}): Promise<void> {
  vi.mocked(api.getRun).mockResolvedValue(runData(overrides));
  renderApp(`/runs/run-1?projeto=${encodeURIComponent(PROJECT)}`);
  await screen.findByText("Run run-1");
}

function expectRunsLink(): void {
  const back = linkTarget(screen.getByRole("link", { name: "Back" }));
  expect(back.pathname).toBe("/runs");
  expect(back.searchParams.get("projeto")).toBe(PROJECT);
}

describe("run of a project (/runs/:runId?projeto=)", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(api.getProjectStatus).mockResolvedValue(projectStatus());
    vi.mocked(api.getRunGraph).mockResolvedValue({ run_id: "run-1", status: "CREATED", nodes: [] });
    vi.mocked(api.getRunMetrics).mockResolvedValue({
      run_id: "run-1",
      status: "CREATED",
      generated_at: "2026-02-20T11:00:00Z",
      summary: { total_duration_sec: 1, loop_iters: 0, test_failures: 0, run_failed: 0, total_failures: 0 },
      failures: { test_failures: 0, run_failed: 0, total_failures: 0 },
      has_node_telemetry: false,
      nodes: [],
    });
    vi.mocked(api.getArtifact).mockResolvedValue("# Change Request");
  });

  it("loads the run, graph, metrics and artifacts from the project", async () => {
    await openRun();

    expect(api.getRun).toHaveBeenCalledWith("run-1", PROJECT);
    expect(api.getRunGraph).toHaveBeenCalledWith("run-1", PROJECT);
    expect(api.getRunMetrics).toHaveBeenCalledWith("run-1", PROJECT);
    await waitFor(() => expect(api.getArtifact).toHaveBeenCalledWith("run-1", "change-request.md", PROJECT));

    fireEvent.click(screen.getByRole("button", { name: "pr-comment.md" }));
    await waitFor(() => expect(api.getArtifact).toHaveBeenCalledWith("run-1", "pr-comment.md", PROJECT));
  });

  it("links back to the project's runs", async () => {
    await openRun();

    expectRunsLink();
  });

  it("keeps the project in the back link when the run cannot be loaded", async () => {
    vi.mocked(api.getRun).mockRejectedValue(new Error("Run not found"));
    renderApp(`/runs/run-1?projeto=${encodeURIComponent(PROJECT)}`);

    expect(await screen.findByText("Run not found")).toBeInTheDocument();
    expectRunsLink();
  });

  it("ignores a late answer from the project left behind", async () => {
    const late = deferred<RunData>();
    vi.mocked(api.getRun).mockImplementation((_runId, project) =>
      project === PROJECT ? late.promise : Promise.resolve(runData({ failure_reason: "of the other project" })),
    );
    renderApp(`/runs/run-1?projeto=${encodeURIComponent(PROJECT)}`);

    goTo("/runs/run-1?projeto=outro");
    expect(await screen.findByText("of the other project")).toBeInTheDocument();
    await late.resolve(runData({ failure_reason: "of the first project" }));

    expect(screen.queryByText("of the first project")).not.toBeInTheDocument();
    expect(screen.getByText("of the other project")).toBeInTheDocument();
  });

  it("does not carry a decision message to another project's run", async () => {
    await openRun();
    vi.mocked(api.decideGate).mockResolvedValue({ decision: "approved", run: runData() });
    fireEvent.click(screen.getAllByRole("button", { name: "Approve" })[0]);
    expect(await screen.findByText("Gate plan approved.")).toBeInTheDocument();

    goTo("/runs/run-1?projeto=outro");

    expect(await screen.findByText("Run run-1")).toBeInTheDocument();
    expect(screen.queryByText("Gate plan approved.")).not.toBeInTheDocument();
  });

  it("decides a gate in the project", async () => {
    await openRun();
    vi.mocked(api.decideGate).mockResolvedValue({ decision: "approved", run: runData({ status: "APPROVED_PLAN" }) });

    fireEvent.click(screen.getAllByRole("button", { name: "Approve" })[0]);

    await waitFor(() => expect(api.decideGate).toHaveBeenCalledWith("run-1", "plan", true, "", PROJECT));
  });

  it("continues an interrupted run in the project", async () => {
    await openRun({ status: "APPROVED_PLAN", approvals_state: { pending_gate: null } });
    vi.mocked(api.runNext).mockResolvedValue(runData());

    fireEvent.click(screen.getByRole("button", { name: "Continuar" }));

    await waitFor(() => expect(api.runNext).toHaveBeenCalledWith("run-1", PROJECT));
  });

  it("opens the pull request of the project's run", async () => {
    vi.mocked(api.getProjectStatus).mockResolvedValue(projectStatus({ github_enabled: true }));
    await openRun({ status: "FINALIZED", approvals_state: { pending_gate: null } });
    vi.mocked(api.createPullRequest).mockResolvedValue(runData({ status: "FINALIZED" }));

    fireEvent.click(screen.getByRole("button", { name: "Abrir PR no GitHub" }));

    await waitFor(() => expect(api.createPullRequest).toHaveBeenCalledWith("run-1", PROJECT));
  });
});
