import { fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../lib/api";
import {
  apiError,
  byFullText,
  currentLocation,
  deferred,
  goTo,
  linkTarget,
  PROJECT,
  projectStatus,
  renderApp,
  runData,
  unpreparedStatus,
} from "../test/projectApp";
import type { RunData } from "../types";

vi.mock("../lib/api", async (importOriginal) =>
  (await import("../test/apiMock")).mockedApi(await importOriginal<object>()),
);

const URL_PATH = `/runs?projeto=${encodeURIComponent(PROJECT)}`;
const PYTEST_WARNING = "O ambiente deste projeto não tem o pytest instalado: os testes vão falhar.";
const DIRTY = "Há mudanças sem commit. Faça o commit ou desfaça antes de criar a execução.";

const createButton = () => screen.getByRole("button", { name: "Criar execução" });

async function openRuns(status = projectStatus()): Promise<void> {
  vi.mocked(api.getProjectStatus).mockResolvedValue(status);
  renderApp(URL_PATH);
  await screen.findByRole("heading", { name: "Execuções de reserva-api" });
  await screen.findByText(byFullText(status.branch ? `Branch: ${status.branch}` : "Branch: nenhum (HEAD solto)"));
}

function typeStory(): void {
  fireEvent.change(screen.getByLabelText("Story / descrição"), { target: { value: "Nova feature" } });
}

describe("runs of a project (/runs?projeto=)", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(api.listRuns).mockResolvedValue([]);
  });

  it("asks for the project's runs and status", async () => {
    await openRuns();

    expect(api.listRuns).toHaveBeenCalledWith(PROJECT);
    expect(api.getProjectStatus).toHaveBeenCalledWith(PROJECT);
    expect(screen.queryByRole("button", { name: "Criar run" })).not.toBeInTheDocument();
  });

  it("shows branch, tests Python and links to configuration and projects", async () => {
    const python = "C:\\dev\\reserva-api\\.venv\\Scripts\\python.exe";
    await openRuns(projectStatus({ branch: "feat/reservas", test_command: [python, "-m", "pytest", "-q"] }));

    expect(screen.getByText(byFullText(`Python dos testes: ${python}`))).toBeInTheDocument();
    const config = linkTarget(screen.getByRole("link", { name: "Configuração" }));
    expect(config.pathname).toBe("/config");
    expect(config.searchParams.get("projeto")).toBe(PROJECT);
    expect(screen.getByRole("link", { name: "Projetos" })).toHaveAttribute("href", "/");
    expect(screen.queryByText(PYTEST_WARNING)).not.toBeInTheDocument();
    expect(createButton()).toBeEnabled();
  });

  it("warns when the project's environment has no pytest, without blocking", async () => {
    await openRuns(projectStatus({ test_env_warning: "pytest_missing" }));

    expect(screen.getByText(PYTEST_WARNING)).toBeInTheDocument();
    expect(createButton()).toBeEnabled();
  });

  it("links each run keeping the project", async () => {
    vi.mocked(api.listRuns).mockResolvedValue([runData()]);
    await openRuns();

    const link = linkTarget(await screen.findByRole("link", { name: "run-1" }));
    expect(link.pathname).toBe("/runs/run-1");
    expect(link.searchParams.get("projeto")).toBe(PROJECT);
  });

  it("creates a run in the project and opens it", async () => {
    await openRuns();
    vi.mocked(api.createRun).mockResolvedValue(runData({ run_id: "run-new" }));

    typeStory();
    fireEvent.click(createButton());

    await waitFor(() => expect(api.createRun).toHaveBeenCalledWith("Nova feature", undefined, PROJECT));
    await waitFor(() => expect(currentLocation().pathname).toBe("/runs/run-new"));
    expect(currentLocation().searchParams.get("projeto")).toBe(PROJECT);
  });

  it("does not pull the user back when a creation ends after they left the project", async () => {
    await openRuns();
    const late = deferred<RunData>();
    vi.mocked(api.createRun).mockReturnValue(late.promise);
    typeStory();
    fireEvent.click(createButton());

    goTo("/runs?projeto=outro");
    await late.resolve(runData({ run_id: "run-new" }));

    expect(currentLocation().pathname).toBe("/runs");
    expect(currentLocation().searchParams.get("projeto")).toBe("outro");
  });

  it("sends the selected LLM mode with the project", async () => {
    await openRuns();
    vi.mocked(api.createRun).mockResolvedValue(runData({ run_id: "run-new" }));

    typeStory();
    fireEvent.change(screen.getByLabelText("Modo de LLM"), { target: { value: "cheap" } });
    fireEvent.click(createButton());

    await waitFor(() => expect(api.createRun).toHaveBeenCalledWith("Nova feature", "cheap", PROJECT));
  });

  it("keeps the button disabled until the blockers are known", async () => {
    vi.mocked(api.getProjectStatus).mockReturnValue(new Promise(() => {}));
    renderApp(URL_PATH);

    expect(await screen.findByRole("button", { name: "Criar execução" })).toBeDisabled();
  });

  it.each([
    ["not_configured", "O projeto ainda não foi preparado. Abra a configuração."],
    ["ai_disabled", "A IA está desligada neste projeto. Ligue-a na configuração."],
    ["no_commits", "O repositório ainda não tem commit. Faça o primeiro commit."],
    ["on_agent_branch", "O repositório está no branch de uma execução. Volte para o seu branch de trabalho."],
  ])("explains the %s blocker and disables creation", async (code, reason) => {
    await openRuns(projectStatus({ blockers: [{ code, message: "english message" }] }));

    expect(screen.getByText(reason)).toBeInTheDocument();
    expect(createButton()).toBeDisabled();
    typeStory();
    fireEvent.click(createButton());
    expect(api.createRun).not.toHaveBeenCalled();
  });

  it("explains a detached HEAD", async () => {
    await openRuns(
      projectStatus({ branch: null, blockers: [{ code: "detached_head", message: "english message" }] }),
    );

    expect(
      screen.getByText("O repositório não está em nenhum branch (HEAD solto). Troque para um branch."),
    ).toBeInTheDocument();
    expect(createButton()).toBeDisabled();
  });

  it("lists the uncommitted files of a dirty repository", async () => {
    const files = ["app/main.py", "notas soltas.txt"];
    await openRuns(projectStatus({ blockers: [{ code: "dirty", message: "english message", files }] }));

    expect(screen.getByText(DIRTY)).toBeInTheDocument();
    for (const file of files) {
      expect(screen.getByText(file).closest("li")).not.toBeNull();
    }
    expect(createButton()).toBeDisabled();
  });

  it("shows every blocker, and the original message of an unknown one", async () => {
    await openRuns({
      ...unpreparedStatus(),
      blockers: [
        { code: "not_configured", message: "english message" },
        { code: "brand_new_blocker", message: "Something new blocks this" },
      ],
    });

    expect(screen.getByText("O projeto ainda não foi preparado. Abra a configuração.")).toBeInTheDocument();
    expect(screen.getByText("Something new blocks this")).toBeInTheDocument();
    expect(screen.queryByText(/Python dos testes/)).not.toBeInTheDocument();
  });

  it("explains in Portuguese a creation refused by the server", async () => {
    await openRuns();
    vi.mocked(api.createRun).mockRejectedValue(
      apiError("The repository has uncommitted changes", { code: "dirty", files: ["novo.py"] }),
    );

    typeStory();
    fireEvent.click(createButton());

    expect(await screen.findByText(DIRTY)).toBeInTheDocument();
    expect(screen.getByText("novo.py")).toBeInTheDocument();
    expect(screen.queryByText("The repository has uncommitted changes")).not.toBeInTheDocument();
  });

  it("explains an unknown project and does not allow creating", async () => {
    vi.mocked(api.getProjectStatus).mockRejectedValue(apiError("Unknown project: x", { code: "unknown_project" }));
    renderApp(URL_PATH);

    expect(await screen.findByText("Projeto não encontrado.")).toBeInTheDocument();
    expect(createButton()).toBeDisabled();
  });
});
