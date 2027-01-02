import { act, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../lib/api";
import {
  activity,
  deferred,
  goTo,
  mockRunScreen,
  PROJECT,
  renderApp,
  RUN_PATH,
  runData,
} from "../test/projectApp";
import type { Activity, RunData } from "../types";

vi.mock("../lib/api", async (importOriginal) =>
  (await import("../test/apiMock")).mockedApi(await importOriginal<object>()),
);

const NOW = "2027-01-02T12:00:00Z";

/** Moves the fake clock, letting the mocked calls answer and React render in between. */
async function advance(ms = 0): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function settle(): Promise<void> {
  await advance();
  await advance();
}

function running(overrides: Partial<Activity> = {}): Activity {
  return activity({ running: true, node: "PLAN", node_started_at: NOW, started_at: NOW, ...overrides });
}

/** A run whose work is going on: approved plan, nothing pending yet. */
function working(overrides: Partial<RunData> = {}): RunData {
  return runData({ status: "APPROVED_PLAN", approvals_state: { pending_gate: null }, ...overrides });
}

async function open(run: RunData, path = RUN_PATH): Promise<void> {
  vi.mocked(api.getRun).mockResolvedValue(run);
  renderApp(path);
  await settle();
  screen.getByText("Run run-1");
}

const box = () => screen.getByRole("region", { name: "Em andamento" });
const queryBox = () => screen.queryByRole("region", { name: "Em andamento" });
const continueButton = () => screen.queryByRole("button", { name: "Continuar" });
const activityCalls = () => vi.mocked(api.getActivity).mock.calls.length;
const runCalls = () => vi.mocked(api.getRun).mock.calls.length;

describe("run screen while work is going on", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(NOW));
    vi.resetAllMocks();
    mockRunScreen();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("asks for the activity before reading the run", async () => {
    const first = deferred<Activity>();
    vi.mocked(api.getActivity).mockReturnValue(first.promise);
    vi.mocked(api.getRun).mockResolvedValue(runData());
    renderApp(RUN_PATH);
    await settle();

    expect(api.getActivity).toHaveBeenCalledWith("run-1", PROJECT);
    expect(api.getRun).not.toHaveBeenCalled();

    await first.resolve(activity());
    await settle();

    expect(api.getRun).toHaveBeenCalledWith("run-1", PROJECT);
    screen.getByText("Run run-1");
  });

  it.each([
    ["LOAD_CONTEXT", "Carregando o contexto"],
    ["PLAN", "Planejando"],
    ["PROPOSE_CHANGES", "Propondo as mudanças"],
    ["AWAIT_APPROVAL", "Aguardando aprovação"],
    ["APPLY_CHANGES", "Aplicando as mudanças"],
    ["RUN_TESTS", "Rodando os testes"],
    ["DIAGNOSE", "Diagnosticando a falha"],
    ["FIX_LOOP", "Corrigindo"],
    ["QUALITY_CHECKS", "Verificando a qualidade"],
    ["REGRESSION_RISK", "Avaliando o risco de regressão"],
    ["REVIEW", "Revisando"],
    ["FINALIZE", "Finalizando"],
  ])("names the %s step in Portuguese", async (node, name) => {
    vi.mocked(api.getActivity).mockResolvedValue(running({ node }));
    await open(working());

    expect(box()).toHaveTextContent(name);
    expect(box()).not.toHaveTextContent(node);
  });

  it("says it is starting while there is no step yet", async () => {
    vi.mocked(api.getActivity).mockResolvedValue(running({ node: null, node_started_at: null }));
    await open(working());

    expect(box()).toHaveTextContent("Começando…");
  });

  it("shows the elapsed time, and keeps counting", async () => {
    const since = "2027-01-02T11:58:55Z"; // 1 min 5 s before NOW
    vi.mocked(api.getActivity).mockResolvedValue(running({ node_started_at: since, started_at: since }));
    await open(working());

    expect(box()).toHaveTextContent(/(?<!\d)0?1\s?(:|min|m)\s?0?5(?!\d)/);

    await advance(60_000);

    expect(box()).toHaveTextContent(/(?<!\d)0?2\s?(:|min|m)\s?0?[3-5](?!\d)/);
  });

  it("shows no activity box when nothing is running", async () => {
    await open(runData());

    expect(api.getActivity).toHaveBeenCalled();
    expect(queryBox()).not.toBeInTheDocument();
    const calls = activityCalls();
    await advance(6000);
    expect(activityCalls()).toBe(calls);
  });

  it("disables the decision buttons", async () => {
    vi.mocked(api.getActivity).mockResolvedValue(running());
    await open(runData());

    box();
    for (const button of screen.getAllByRole("button", { name: /^(Approve|Reject)$/ })) {
      expect(button).toBeDisabled();
    }
  });

  it("does not offer to continue", async () => {
    vi.mocked(api.getActivity).mockResolvedValue(running());
    await open(working());

    box();
    expect(continueButton()).not.toBeInTheDocument();
  });

  it("asks only for the activity every 1.5 s", async () => {
    vi.mocked(api.getActivity).mockResolvedValue(running());
    await open(working());
    const first = activityCalls();
    const reads = {
      run: runCalls(),
      graph: vi.mocked(api.getRunGraph).mock.calls.length,
      metrics: vi.mocked(api.getRunMetrics).mock.calls.length,
    };

    await advance(1400);
    expect(activityCalls()).toBe(first);
    await advance(100);
    expect(activityCalls()).toBe(first + 1);
    await advance(1500);
    expect(activityCalls()).toBe(first + 2);
    expect(api.getActivity).toHaveBeenLastCalledWith("run-1", PROJECT);

    expect(runCalls()).toBe(reads.run);
    expect(api.getRunGraph).toHaveBeenCalledTimes(reads.graph);
    expect(api.getRunMetrics).toHaveBeenCalledTimes(reads.metrics);
  });

  it("updates the step from each answer", async () => {
    vi.mocked(api.getActivity).mockResolvedValue(running({ node: "APPLY_CHANGES" }));
    await open(working());

    vi.mocked(api.getActivity).mockResolvedValue(running({ node: "RUN_TESTS" }));
    await advance(1500);

    expect(box()).toHaveTextContent("Rodando os testes");
  });

  it("reloads the run once when the work ends, and stops asking", async () => {
    vi.mocked(api.getActivity).mockResolvedValue(running({ node: "PROPOSE_CHANGES" }));
    await open(working());
    const reads = runCalls();

    vi.mocked(api.getRun).mockResolvedValue(
      runData({
        status: "WAITING_APPROVAL_PATCH",
        approvals_state: { pending_gate: "patch" },
        edits: { patch_text: "+linha proposta" },
      }),
    );
    vi.mocked(api.getActivity).mockResolvedValue(activity());
    await advance(1500);
    await settle();

    expect(queryBox()).not.toBeInTheDocument();
    screen.getByText("+linha proposta");
    expect(runCalls()).toBe(reads + 1);
    expect(screen.getAllByRole("button", { name: "Approve" })[1]).toBeEnabled();

    const calls = activityCalls();
    await advance(6000);
    expect(activityCalls()).toBe(calls);
    expect(runCalls()).toBe(reads + 1);
    expect(api.decideGate).not.toHaveBeenCalled();
  });

  it("offers to continue, with the error, when the work ends in failure", async () => {
    vi.mocked(api.getActivity).mockResolvedValue(running());
    await open(working());

    vi.mocked(api.getActivity).mockResolvedValue(activity({ error: "RuntimeError: Ollama timed out" }));
    await advance(1500);
    await settle();

    expect(continueButton()).toBeEnabled();
    screen.getByText(/RuntimeError: Ollama timed out/);
  });

  it("follows the work started by approving a gate, without approving the next one", async () => {
    await open(runData());
    vi.mocked(api.decideGate).mockResolvedValue({ decision: "approved", run: working() });
    vi.mocked(api.getActivity).mockResolvedValue(running({ node: "PROPOSE_CHANGES" }));
    vi.mocked(api.getRun).mockResolvedValue(working());

    fireEvent.click(screen.getAllByRole("button", { name: "Approve" })[0]);
    await settle();

    expect(box()).toHaveTextContent("Propondo as mudanças");
    expect(continueButton()).not.toBeInTheDocument();
    const calls = activityCalls();

    vi.mocked(api.getRun).mockResolvedValue(
      runData({ status: "WAITING_APPROVAL_PATCH", approvals_state: { pending_gate: "patch" } }),
    );
    vi.mocked(api.getActivity).mockResolvedValue(activity());
    await advance(1500);
    await settle();

    expect(activityCalls()).toBeGreaterThan(calls);
    expect(queryBox()).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Approve" })[1]).toBeEnabled();
    expect(api.decideGate).toHaveBeenCalledTimes(1);
  });

  it("follows the work started by continuing", async () => {
    await open(working());
    vi.mocked(api.runNext).mockResolvedValue(working());
    vi.mocked(api.getActivity).mockResolvedValue(running({ node: "APPLY_CHANGES" }));

    fireEvent.click(screen.getByRole("button", { name: "Continuar" }));
    await settle();

    expect(box()).toHaveTextContent("Aplicando as mudanças");
    expect(continueButton()).not.toBeInTheDocument();
    const calls = activityCalls();
    await advance(1500);
    expect(activityCalls()).toBe(calls + 1);
  });

  it.each([
    ["leaving the screen", "/"],
    ["another run", `/runs/run-2?projeto=${encodeURIComponent(PROJECT)}`],
    ["another project", "/runs/run-1?projeto=outro"],
  ])("stops asking about the run after %s", async (_name, path) => {
    vi.mocked(api.listProjects).mockResolvedValue([]);
    vi.mocked(api.getActivity).mockImplementation(async (runId, project) =>
      runId === "run-1" && project === PROJECT ? running() : activity(),
    );
    await open(working());
    await advance(1500);
    expect(activityCalls()).toBeGreaterThan(1);

    goTo(path);
    await settle();
    vi.mocked(api.getActivity).mockClear();
    await advance(6000);

    expect(api.getActivity).not.toHaveBeenCalledWith("run-1", PROJECT);
    expect(queryBox()).not.toBeInTheDocument();
  });

  it("does not start asking again when an answer arrives after leaving", async () => {
    vi.mocked(api.listProjects).mockResolvedValue([]);
    vi.mocked(api.getActivity).mockResolvedValue(running());
    await open(working());
    const late = deferred<Activity>();
    vi.mocked(api.getActivity).mockReturnValue(late.promise);
    await advance(1500);
    expect(activityCalls()).toBeGreaterThan(1);

    goTo("/");
    vi.mocked(api.getActivity).mockClear();
    await late.resolve(running());
    await advance(6000);

    expect(api.getActivity).not.toHaveBeenCalled();
  });
});
