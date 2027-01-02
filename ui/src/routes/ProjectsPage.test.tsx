import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../lib/api";
import { currentLocation, linkTarget, projectStatus, renderApp, unpreparedStatus } from "../test/projectApp";

vi.mock("../lib/api", async (importOriginal) =>
  (await import("../test/apiMock")).mockedApi(await importOriginal<object>()),
);

const READY = { id: "01-projetos-pessoais/reserva-api", name: "reserva-api", has_python: true, configured: true };
// "&" and a space: the id must be encoded in the URL.
const NEW = { id: "02-clientes/loja & cia", name: "loja & cia", has_python: true, configured: false };
const NO_PYTHON = { id: "03-sites/portfolio", name: "portfolio", has_python: false, configured: false };

describe("project list (/)", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(api.listRuns).mockResolvedValue([]);
    vi.mocked(api.listProjects).mockResolvedValue([READY, NEW, NO_PYTHON]);
    vi.mocked(api.listOllamaModels).mockResolvedValue({ running: true, models: ["qwen2.5:7b"] });
  });

  it("lists the discovered projects under a Portuguese heading", async () => {
    renderApp("/");

    expect(await screen.findByRole("heading", { name: "Projetos" })).toBeInTheDocument();
    expect(await screen.findByText("reserva-api")).toBeInTheDocument();
    expect(screen.getByText("loja & cia")).toBeInTheDocument();
    expect(screen.getByText("portfolio")).toBeInTheDocument();
  });

  it("links a prepared project to its runs and an unprepared one to its configuration", async () => {
    renderApp("/");

    const ready = linkTarget(await screen.findByRole("link", { name: "reserva-api" }));
    expect(ready.pathname).toBe("/runs");
    expect(ready.searchParams.get("projeto")).toBe(READY.id);
    const fresh = linkTarget(screen.getByRole("link", { name: "loja & cia" }));
    expect(fresh.pathname).toBe("/config");
    expect(fresh.searchParams.get("projeto")).toBe(NEW.id);
  });

  it("disables a project without Python code and says why", async () => {
    renderApp("/");

    const item = (await screen.findByText("portfolio")).closest("li") as HTMLElement;
    expect(item).toHaveAttribute("aria-disabled", "true");
    expect(within(item).getByText("sem código Python")).toBeInTheDocument();
    expect(within(item).queryByRole("link")).not.toBeInTheDocument();
    fireEvent.click(within(item).getByText("portfolio"));
    expect(currentLocation().pathname).toBe("/");
    expect(screen.getAllByText("sem código Python")).toHaveLength(1);
  });

  it("searches projects by name, ignoring case", async () => {
    renderApp("/");
    await screen.findByText("reserva-api");

    fireEvent.change(screen.getByLabelText("Buscar projeto"), { target: { value: "LOJA" } });
    expect(screen.getByText("loja & cia")).toBeInTheDocument();
    expect(screen.queryByText("reserva-api")).not.toBeInTheDocument();
    expect(screen.queryByText("portfolio")).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Buscar projeto"), { target: { value: "nada disso" } });
    expect(screen.getByText("Nenhum projeto encontrado.")).toBeInTheDocument();
  });

  it("opens the runs of a prepared project when clicked", async () => {
    vi.mocked(api.getProjectStatus).mockResolvedValue(projectStatus());
    renderApp("/");

    fireEvent.click(await screen.findByRole("link", { name: "reserva-api" }));

    expect(await screen.findByRole("heading", { name: "Execuções de reserva-api" })).toBeInTheDocument();
    expect(currentLocation().pathname).toBe("/runs");
    expect(currentLocation().searchParams.get("projeto")).toBe(READY.id);
  });

  it("opens the configuration with the prepare button for an unprepared project", async () => {
    vi.mocked(api.getProjectStatus).mockResolvedValue({ ...unpreparedStatus(), id: NEW.id });
    renderApp("/");

    fireEvent.click(await screen.findByRole("link", { name: "loja & cia" }));

    expect(await screen.findByRole("button", { name: "Preparar projeto" })).toBeInTheDocument();
    expect(currentLocation().pathname).toBe("/config");
    await waitFor(() => expect(api.getProjectStatus).toHaveBeenCalledWith(NEW.id));
  });

  it("shows the error when the projects cannot be listed", async () => {
    vi.mocked(api.listProjects).mockRejectedValue(new Error("Failed to fetch"));
    renderApp("/");

    expect(await screen.findByText("Failed to fetch")).toBeInTheDocument();
  });
});

describe("routes without a project", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(api.listRuns).mockResolvedValue([]);
    vi.mocked(api.listProjects).mockResolvedValue([READY]);
  });

  it.each(["/runs", "/config", "/runs?projeto=", "/config?projeto="])("%s goes back to /", async (path) => {
    renderApp(path);

    expect(await screen.findByRole("heading", { name: "Projetos" })).toBeInTheDocument();
    expect(currentLocation().pathname).toBe("/");
    expect(api.listRuns).not.toHaveBeenCalled();
    expect(api.getProjectStatus).not.toHaveBeenCalled();
  });
});
