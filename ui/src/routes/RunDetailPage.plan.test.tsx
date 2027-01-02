import { fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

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
import type { ChangeRequestFields, RunData } from "../types";

vi.mock("../lib/api", async (importOriginal) =>
  (await import("../test/apiMock")).mockedApi(await importOriginal<object>()),
);

const NEW_OBJECTIVE = "Objetivo reescrito na tela";

const field = (label: string) => screen.getByLabelText(label) as HTMLTextAreaElement;
const saveButton = () => screen.getByRole("button", { name: "Salvar plano" });
const approveButton = () => screen.getAllByRole("button", { name: "Approve" })[0];
const edit = (label: string, value: string) => fireEvent.change(field(label), { target: { value } });

async function open(run: RunData = runData()): Promise<void> {
  vi.mocked(api.getRun).mockResolvedValue(run);
  renderApp(RUN_PATH);
  await screen.findByText("Run run-1");
}

async function openForm(): Promise<void> {
  await open();
  await screen.findByLabelText("Objetivo");
}

describe("plan form at the plan gate", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    mockRunScreen();
    vi.mocked(api.decideGate).mockResolvedValue({ decision: "approved", run: runData({ status: "APPROVED_PLAN" }) });
  });

  it("shows the five fields of the plan", async () => {
    await openForm();

    const fields = changeRequest();
    expect(api.getChangeRequest).toHaveBeenCalledWith("run-1", PROJECT);
    expect(field("Objetivo")).toHaveValue(fields.objective);
    expect(field("Escopo")).toHaveValue(fields.scope);
    expect(field("Fora do escopo")).toHaveValue(fields.out_of_scope);
    expect(field("Critérios de pronto")).toHaveValue(fields.definition_of_done);
    expect(field("Riscos")).toHaveValue(fields.risks);
    expect(saveButton()).toBeInTheDocument();
  });

  it("takes the place of reading change-request.md", async () => {
    await openForm();

    expect(await screen.findByRole("heading", { name: "conteúdo de test-plan.md" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "conteúdo de change-request.md" })).not.toBeInTheDocument();
  });

  // The form shows only its five sections: the whole plan must stay readable before approving.
  it("keeps the whole change-request.md one click away", async () => {
    await openForm();

    fireEvent.click(screen.getByRole("button", { name: "change-request.md" }));

    expect(await screen.findByRole("heading", { name: "conteúdo de change-request.md" })).toBeInTheDocument();
  });

  it("keeps the change-request.md tab when the fields cannot be read", async () => {
    vi.mocked(api.getChangeRequest).mockRejectedValue(apiError("change-request.md not found", {}));
    await open();

    await waitFor(() => expect(api.getChangeRequest).toHaveBeenCalled());
    expect(screen.getByRole("button", { name: "change-request.md" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Salvar plano" })).not.toBeInTheDocument();
    expect(approveButton()).toBeEnabled();
  });

  it("has no form at another gate", async () => {
    await open(runData({ status: "WAITING_APPROVAL_PATCH", approvals_state: { pending_gate: "patch" } }));

    expect(await screen.findByRole("heading", { name: "conteúdo de change-request.md" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Salvar plano" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Objetivo")).not.toBeInTheDocument();
  });

  it("saves the edited fields in the project", async () => {
    await openForm();
    edit("Objetivo", NEW_OBJECTIVE);
    edit("Riscos", "Quebrar a rota antiga");

    fireEvent.click(saveButton());

    await waitFor(() =>
      expect(api.saveChangeRequest).toHaveBeenCalledWith(
        "run-1",
        changeRequest({ objective: NEW_OBJECTIVE, risks: "Quebrar a rota antiga" }),
        PROJECT,
      ),
    );
    expect(field("Objetivo")).toHaveValue(NEW_OBJECTIVE);
    expect(api.decideGate).not.toHaveBeenCalled();
  });

  it("approves without saving when nothing changed", async () => {
    await openForm();

    fireEvent.click(approveButton());

    await waitFor(() => expect(api.decideGate).toHaveBeenCalledWith("run-1", "plan", true, "", PROJECT));
    expect(api.saveChangeRequest).not.toHaveBeenCalled();
  });

  it("saves unsaved changes before approving", async () => {
    const saved = deferred<ChangeRequestFields>();
    vi.mocked(api.saveChangeRequest).mockReturnValue(saved.promise);
    await openForm();
    edit("Objetivo", NEW_OBJECTIVE);

    fireEvent.click(approveButton());

    await waitFor(() =>
      expect(api.saveChangeRequest).toHaveBeenCalledWith(
        "run-1",
        changeRequest({ objective: NEW_OBJECTIVE }),
        PROJECT,
      ),
    );
    expect(api.decideGate).not.toHaveBeenCalled();

    await saved.resolve(changeRequest({ objective: NEW_OBJECTIVE }));

    await waitFor(() => expect(api.decideGate).toHaveBeenCalledWith("run-1", "plan", true, "", PROJECT));
  });

  it("does not save again when approving after saving", async () => {
    await openForm();
    edit("Objetivo", NEW_OBJECTIVE);
    fireEvent.click(saveButton());
    await waitFor(() => expect(api.saveChangeRequest).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(approveButton()).toBeEnabled());

    fireEvent.click(approveButton());

    await waitFor(() => expect(api.decideGate).toHaveBeenCalled());
    expect(api.saveChangeRequest).toHaveBeenCalledTimes(1);
  });

  it("does not approve when saving fails, and keeps what was typed", async () => {
    const problems = ["Missing required section: Risks", "Section has empty or placeholder content: Risks"];
    vi.mocked(api.saveChangeRequest).mockRejectedValue(
      apiError("The change request is invalid", { code: "invalid_change_request", problems }),
    );
    await openForm();
    edit("Objetivo", NEW_OBJECTIVE);
    edit("Riscos", "");

    fireEvent.click(approveButton());

    expect(await screen.findByText("O plano não foi salvo. Corrija:")).toBeInTheDocument();
    for (const problem of problems) {
      expect(screen.getByText(problem).closest("li")).not.toBeNull();
    }
    expect(screen.queryByText("The change request is invalid")).not.toBeInTheDocument();
    expect(api.decideGate).not.toHaveBeenCalled();
    expect(screen.getByText("Run run-1")).toBeInTheDocument();
    expect(field("Objetivo")).toHaveValue(NEW_OBJECTIVE);
    expect(field("Riscos")).toHaveValue("");
  });

  it.each([
    [
      "wrong_status",
      { code: "wrong_status" },
      "A execução não está mais nesta etapa. Recarregue a página.",
    ],
    [
      "job_running",
      { code: "job_running", run_id: "run-9", project: "02-clientes/loja" },
      "Há um trabalho em andamento na execução run-9 do projeto 02-clientes/loja. Espere terminar.",
    ],
    [
      "job_running outside the projects folder",
      { code: "job_running", run_id: "run-9", project: null },
      "Há um trabalho em andamento na execução run-9. Espere terminar.",
    ],
    ["an unknown code", { code: "brand_new" }, "english detail"],
  ])("shows on the screen a save refused with %s", async (_name, extras, message) => {
    vi.mocked(api.saveChangeRequest).mockRejectedValue(apiError("english detail", extras));
    await openForm();
    edit("Objetivo", NEW_OBJECTIVE);

    fireEvent.click(saveButton());

    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByText("Run run-1")).toBeInTheDocument();
    expect(field("Objetivo")).toHaveValue(NEW_OBJECTIVE);
  });

  it.each(["Approve", "Reject"])("keeps the page and the typed values when %s is refused", async (decision) => {
    vi.mocked(api.decideGate).mockRejectedValue(
      apiError("english detail", { code: "job_running", run_id: "run-9", project: "02-clientes/loja" }),
    );
    await openForm();
    edit("Objetivo", NEW_OBJECTIVE);

    fireEvent.click(screen.getAllByRole("button", { name: decision })[0]);

    expect(
      await screen.findByText(
        "Há um trabalho em andamento na execução run-9 do projeto 02-clientes/loja. Espere terminar.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Run run-1")).toBeInTheDocument();
    expect(field("Objetivo")).toHaveValue(NEW_OBJECTIVE);
  });
});

describe("continuing an interrupted run", () => {
  const interrupted = () => runData({ status: "APPROVED_PLAN", approvals_state: { pending_gate: null } });
  const continueButton = () => screen.queryByRole("button", { name: "Continuar" });

  beforeEach(() => {
    vi.resetAllMocks();
    mockRunScreen();
  });

  it("offers to continue and shows the error of the last work", async () => {
    vi.mocked(api.getActivity).mockResolvedValue(activity({ error: "RuntimeError: Ollama timed out" }));
    await open(interrupted());

    expect(await screen.findByText(/RuntimeError: Ollama timed out/)).toBeInTheDocument();
    expect(continueButton()).toBeEnabled();
  });

  it.each([
    ["a pending gate", runData()],
    ["a finalized run", runData({ status: "FINALIZED", approvals_state: { pending_gate: null } })],
    ["a failed run", runData({ status: "FAILED", approvals_state: { pending_gate: null } })],
  ])("does not offer it with %s", async (_name, run) => {
    await open(run);

    expect(continueButton()).not.toBeInTheDocument();
  });

  it("keeps the page when continuing is refused", async () => {
    vi.mocked(api.runNext).mockRejectedValue(
      apiError("english detail", { code: "job_running", run_id: "run-9", project: null }),
    );
    await open(interrupted());

    fireEvent.click(screen.getByRole("button", { name: "Continuar" }));

    expect(
      await screen.findByText("Há um trabalho em andamento na execução run-9. Espere terminar."),
    ).toBeInTheDocument();
    expect(screen.getByText("Run run-1")).toBeInTheDocument();
    expect(continueButton()).toBeEnabled();
  });
});
