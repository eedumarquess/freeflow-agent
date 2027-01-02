// The run moved without this screen knowing (another tab, a lost answer): the screen catches up.
import { act, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../lib/api";
import {
  activity,
  apiError,
  changeRequest,
  deferred,
  mockRunScreen,
  PROJECT,
  renderApp,
  RUN_PATH,
  runData,
} from "../test/projectApp";
import type { RunData } from "../types";

vi.mock("../lib/api", async (importOriginal) =>
  (await import("../test/apiMock")).mockedApi(await importOriginal<object>()),
);

const NEW_OBJECTIVE = "Objetivo reescrito na tela";
const BUSY_HERE = `Há um trabalho em andamento na execução run-1 do projeto ${PROJECT}. Espere terminar.`;

const busyHere = () => apiError("busy", { code: "job_running", run_id: "run-1", project: PROJECT });
const running = () => activity({ running: true, node: "PROPOSE_CHANGES" });

const atPlanGate = () => runData();
const atPatchGate = () =>
  runData({
    status: "WAITING_APPROVAL_PATCH",
    approvals_state: { pending_gate: "patch" },
    edits: { patch_text: "+linha proposta" },
  });
const working = () => runData({ status: "APPROVED_PLAN", approvals_state: { pending_gate: null } });
const finalized = () => runData({ status: "FINALIZED", approvals_state: { pending_gate: null } });

async function advance(ms = 0): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function settle(): Promise<void> {
  await advance();
  await advance();
}

async function open(run: RunData): Promise<void> {
  vi.mocked(api.getRun).mockResolvedValue(run);
  renderApp(RUN_PATH);
  await settle();
  screen.getByText("Run run-1");
}

async function click(name: string): Promise<void> {
  fireEvent.click(screen.getAllByRole("button", { name })[0]);
  await settle();
}

const queryBox = () => screen.queryByRole("region", { name: "Em andamento" });
const objective = () => screen.getByLabelText("Objetivo") as HTMLTextAreaElement;

function expectDecisionsDisabled(): void {
  for (const button of screen.getAllByRole("button", { name: /^(Approve|Reject)$/ })) {
    expect(button).toBeDisabled();
  }
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.resetAllMocks();
  mockRunScreen();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("an action refused because this run is being worked on", () => {
  it.each(["Approve", "Reject", "Salvar plano"])(
    "follows the work after %s, keeping what was typed",
    async (button) => {
      vi.mocked(api.decideGate).mockRejectedValue(busyHere());
      vi.mocked(api.saveChangeRequest).mockRejectedValue(busyHere());
      await open(atPlanGate());
      fireEvent.change(objective(), { target: { value: NEW_OBJECTIVE } });
      vi.mocked(api.getActivity).mockResolvedValue(running());

      await click(button);

      screen.getByRole("region", { name: "Em andamento" });
      screen.getByText(BUSY_HERE);
      expectDecisionsDisabled();
      expect(objective()).toHaveValue(NEW_OBJECTIVE);
      expect(objective()).toBeDisabled();

      // The work ends leaving the run where it was.
      vi.mocked(api.getActivity).mockResolvedValue(activity());
      await advance(1500);
      await settle();

      expect(queryBox()).not.toBeInTheDocument();
      expect(screen.queryByText(BUSY_HERE)).not.toBeInTheDocument();
      expect(objective()).toHaveValue(NEW_OBJECTIVE);
      expect(objective()).toBeEnabled();
    },
  );

  it("follows the work after Continuar, and shows where it ended", async () => {
    vi.mocked(api.runNext).mockRejectedValue(busyHere());
    await open(working());
    vi.mocked(api.getActivity).mockResolvedValue(running());

    await click("Continuar");

    screen.getByRole("region", { name: "Em andamento" });
    expect(screen.queryByRole("button", { name: "Continuar" })).not.toBeInTheDocument();

    vi.mocked(api.getRun).mockResolvedValue(atPatchGate());
    vi.mocked(api.getActivity).mockResolvedValue(activity());
    await advance(1500);
    await settle();

    screen.getByText("+linha proposta");
    expect(screen.queryByText(BUSY_HERE)).not.toBeInTheDocument();
  });

  it("follows the work after asking for the pull request", async () => {
    vi.mocked(api.createPullRequest).mockRejectedValue(busyHere());
    await open(finalized());
    vi.mocked(api.getActivity).mockResolvedValue(running());

    await click("Abrir PR no GitHub");

    screen.getByRole("region", { name: "Em andamento" });
    screen.getByText(BUSY_HERE);

    vi.mocked(api.getActivity).mockResolvedValue(activity());
    await advance(1500);
    await settle();

    expect(queryBox()).not.toBeInTheDocument();
    expect(screen.queryByText(BUSY_HERE)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Abrir PR no GitHub" })).toBeEnabled();
  });
});

describe("a screen that fell behind", () => {
  it("shows the gate the run is really at after a decision is refused", async () => {
    vi.mocked(api.decideGate).mockRejectedValue(apiError("Cannot approve gate 'plan' from status X", {}));
    await open(atPlanGate());
    vi.mocked(api.getRun).mockResolvedValue(atPatchGate());

    await click("Approve");

    screen.getByText("Cannot approve gate 'plan' from status X");
    screen.getByText("+linha proposta");
    expect(screen.queryByRole("button", { name: "Salvar plano" })).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Approve" })[0]).toBeDisabled();
  });

  it("keeps trying to read the run when the read at the end of the work fails", async () => {
    vi.mocked(api.getActivity).mockResolvedValue(running());
    await open(working());
    vi.mocked(api.getRun).mockRejectedValueOnce(new Error("Failed to fetch")).mockResolvedValue(atPatchGate());
    vi.mocked(api.getActivity).mockResolvedValue(activity());

    await advance(1500);
    await settle();
    screen.getByText("Failed to fetch");
    expect(screen.queryByRole("button", { name: "Continuar" })).not.toBeInTheDocument();

    await advance(1500);
    await settle();

    screen.getByText("+linha proposta");
    expect(queryBox()).not.toBeInTheDocument();
    expect(screen.queryByText("Failed to fetch")).not.toBeInTheDocument();
  });

  it("does not offer the gate just approved when the run cannot be read again", async () => {
    vi.mocked(api.decideGate).mockResolvedValue({ decision: "approved", run: working() });
    await open(atPlanGate());
    vi.mocked(api.getRun).mockRejectedValue(new Error("Failed to fetch"));

    await click("Approve");

    screen.getByText("Failed to fetch");
    for (const button of screen.queryAllByRole("button", { name: /^(Approve|Reject)$/ })) {
      expect(button).toBeDisabled();
    }
  });

  it("ignores an older read of the run that answers after a newer one", async () => {
    vi.mocked(api.decideGate).mockResolvedValue({ decision: "approved", run: working() });
    await open(atPlanGate());
    const slow = deferred<RunData>();
    vi.mocked(api.getRun).mockReturnValueOnce(slow.promise).mockResolvedValue(atPatchGate());
    // The activity cannot be asked right after approving: the run is read while the work goes on.
    vi.mocked(api.getActivity).mockRejectedValueOnce(new Error("Failed to fetch")).mockResolvedValue(activity());

    await click("Approve");
    await advance(1500);
    await settle();
    screen.getByText("+linha proposta");

    await slow.resolve(working());
    await settle();

    screen.getByText("+linha proposta");
    expect(screen.queryByRole("button", { name: "Continuar" })).not.toBeInTheDocument();
  });

  it("shows the error of the last work even when there is nothing to continue", async () => {
    vi.mocked(api.getActivity).mockResolvedValue(activity({ error: "OSError: disk full" }));

    await open(finalized());

    screen.getByText("A última etapa falhou: OSError: disk full");
  });

  it("does not lose typed values when the plan is read again", async () => {
    vi.mocked(api.decideGate).mockRejectedValue(busyHere());
    await open(atPlanGate());
    fireEvent.change(objective(), { target: { value: NEW_OBJECTIVE } });
    vi.mocked(api.saveChangeRequest).mockRejectedValue(busyHere());
    vi.mocked(api.getActivity).mockResolvedValue(running());
    await click("Approve");
    vi.mocked(api.getChangeRequest).mockResolvedValue(changeRequest({ risks: "Outro risco" }));
    vi.mocked(api.getActivity).mockResolvedValue(activity());

    await advance(1500);
    await settle();

    expect(objective()).toHaveValue(NEW_OBJECTIVE);
    expect(screen.getByText("Há mudanças não salvas.")).toBeInTheDocument();
  });
});
