import { fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../lib/api";
import {
  apiError,
  linkTarget,
  PROJECT,
  projectStatus,
  renderApp,
  unpreparedStatus,
} from "../test/projectApp";

vi.mock("../lib/api", async (importOriginal) =>
  (await import("../test/apiMock")).mockedApi(await importOriginal<object>()),
);

const URL_PATH = `/config?projeto=${encodeURIComponent(PROJECT)}`;
const OPENCODE_WARNING = "Os modelos grátis do opencode hoje recusam as chamadas do Freeflow.";

function cloudWarning(provider: string): string {
  return (
    `O pedido e trechos do código deste projeto serão enviados para ${provider}. ` +
    "Para código de trabalho ou de cliente, use só modelos que não treinam com os dados."
  );
}

const providerField = () => screen.getByLabelText("Provedor") as HTMLSelectElement;
const modelField = () => screen.getByLabelText("Modelo") as HTMLInputElement | HTMLSelectElement;
const choose = (field: HTMLElement, value: string) => fireEvent.change(field, { target: { value } });

async function openPrepared(status = projectStatus()): Promise<void> {
  vi.mocked(api.getProjectStatus).mockResolvedValue(status);
  renderApp(URL_PATH);
  await screen.findByRole("button", { name: "Salvar" });
  await screen.findByRole("option", { name: "llama3.2:3b" });
}

async function openUnprepared(): Promise<void> {
  vi.mocked(api.getProjectStatus).mockResolvedValue(unpreparedStatus());
  renderApp(URL_PATH);
  await screen.findByRole("button", { name: "Preparar projeto" });
}

describe("configuration screen (/config)", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(api.listRuns).mockResolvedValue([]);
    vi.mocked(api.listOllamaModels).mockResolvedValue({ running: true, models: ["qwen2.5:7b", "llama3.2:3b"] });
  });

  it("names the project and links back to the project list", async () => {
    await openPrepared();

    expect(api.getProjectStatus).toHaveBeenCalledWith(PROJECT);
    expect(screen.getByRole("heading", { name: "Configuração de reserva-api" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Projetos" })).toHaveAttribute("href", "/");
    const runs = linkTarget(screen.getByRole("link", { name: "Ver execuções" }));
    expect(runs.pathname).toBe("/runs");
    expect(runs.searchParams.get("projeto")).toBe(PROJECT);
  });

  it("offers every supported provider", async () => {
    await openPrepared();

    const values = Array.from(providerField().options, (option) => option.value);
    expect(values).toEqual(expect.arrayContaining(["ollama", "openai", "anthropic", "gemini", "opencode"]));
  });

  it("shows the current AI settings and lists the Ollama models", async () => {
    await openPrepared();

    expect(screen.getByRole("checkbox", { name: "IA ligada" })).toBeChecked();
    expect(providerField()).toHaveValue("ollama");
    expect(modelField().tagName).toBe("SELECT");
    expect(modelField()).toHaveValue("qwen2.5:7b");
    expect(screen.getByRole("option", { name: "llama3.2:3b" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Preparar projeto" })).not.toBeInTheDocument();
    expect(screen.queryByText(/serão enviados para/)).not.toBeInTheDocument();
  });

  it("keeps a configured model that Ollama no longer lists", async () => {
    await openPrepared(
      projectStatus({ llm: { enabled: true, provider: "ollama", model: "mistral:7b", has_api_key: false } }),
    );

    expect(modelField()).toHaveValue("mistral:7b");
  });

  it.each([
    [{ running: false, models: [] }, "O Ollama não está respondendo em localhost:11434."],
    [{ running: true, models: [] }, "Nenhum modelo instalado no Ollama."],
  ])("explains an unusable Ollama (%o)", async (ollama, message) => {
    vi.mocked(api.listOllamaModels).mockResolvedValue(ollama);
    await openUnprepared();
    choose(providerField(), "ollama");

    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Preparar projeto" })).toBeDisabled();
    expect(api.initProject).not.toHaveBeenCalled();
  });

  it.each(["openai", "anthropic", "gemini"])("uses a text field and warns where the code goes (%s)", async (name) => {
    await openPrepared();

    choose(providerField(), name);

    expect(modelField().tagName).toBe("INPUT");
    expect(modelField()).toHaveValue("");
    expect(screen.getByText(cloudWarning(name))).toBeInTheDocument();
    expect(screen.queryByText(OPENCODE_WARNING)).not.toBeInTheDocument();
  });

  it("adds the free models warning for opencode", async () => {
    await openPrepared();

    choose(providerField(), "opencode");

    expect(modelField().tagName).toBe("INPUT");
    expect(screen.getByText(cloudWarning("opencode"))).toBeInTheDocument();
    expect(screen.getByText(OPENCODE_WARNING)).toBeInTheDocument();
  });

  it("saves the chosen model", async () => {
    await openPrepared();
    vi.mocked(api.saveLlmSettings).mockResolvedValue(projectStatus());

    choose(modelField(), "llama3.2:3b");
    fireEvent.click(screen.getByRole("button", { name: "Salvar" }));

    await waitFor(() =>
      expect(api.saveLlmSettings).toHaveBeenCalledWith(PROJECT, {
        enabled: true,
        provider: "ollama",
        model: "llama3.2:3b",
      }),
    );
    expect(await screen.findByText("Configuração salva.")).toBeInTheDocument();
  });

  it("turns the AI off", async () => {
    await openPrepared();
    vi.mocked(api.saveLlmSettings).mockResolvedValue(
      projectStatus({ llm: { enabled: false, provider: "ollama", model: "qwen2.5:7b", has_api_key: false } }),
    );

    fireEvent.click(screen.getByRole("checkbox", { name: "IA ligada" }));
    fireEvent.click(screen.getByRole("button", { name: "Salvar" }));

    await waitFor(() =>
      expect(api.saveLlmSettings).toHaveBeenCalledWith(PROJECT, {
        enabled: false,
        provider: "ollama",
        model: "qwen2.5:7b",
      }),
    );
    expect(await screen.findByText("Configuração salva.")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "IA ligada" })).not.toBeChecked();
  });

  it("prepares a project with the chosen provider and model", async () => {
    await openUnprepared();
    vi.mocked(api.initProject).mockResolvedValue(projectStatus());
    expect(screen.queryByRole("checkbox", { name: "IA ligada" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Salvar" })).not.toBeInTheDocument();

    choose(providerField(), "openai");
    expect(screen.getByRole("button", { name: "Preparar projeto" })).toBeDisabled();
    choose(modelField(), "gpt-4o-mini");
    fireEvent.click(screen.getByRole("button", { name: "Preparar projeto" }));

    await waitFor(() =>
      expect(api.initProject).toHaveBeenCalledWith(PROJECT, { provider: "openai", model: "gpt-4o-mini" }),
    );
    expect(await screen.findByText("Projeto preparado.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Salvar" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Preparar projeto" })).not.toBeInTheDocument();
  });

  it.each([
    [
      apiError("Missing API key: set OPENAI_API_KEY in the environment", { code: "missing_api_key" }),
      "Falta a chave de API: defina OPENAI_API_KEY no ambiente e reinicie o Freeflow.",
    ],
    [
      apiError("Remove these llm settings before changing the provider: api_key, base_url", {
        code: "provider_settings_conflict",
        fields: ["api_key", "base_url"],
      }),
      "Para trocar de provedor, apague antes estes campos da seção llm do featureflow.yaml: api_key, base_url.",
    ],
    [
      apiError("The llm section of featureflow.yaml cannot be changed safely", { code: "config_not_editable" }),
      "Não foi possível alterar a seção llm do featureflow.yaml com segurança. Edite o arquivo à mão.",
    ],
    [apiError("featureflow.yaml is not valid", { code: "invalid_config" }), "O featureflow.yaml deste projeto é inválido."],
    [apiError("Something new happened", { code: "brand_new_code" }), "Something new happened"],
  ])("explains a refused save by its code (%s)", async (error, message) => {
    await openPrepared();
    vi.mocked(api.saveLlmSettings).mockRejectedValue(error);

    choose(providerField(), "openai");
    choose(modelField(), "gpt-4o-mini");
    fireEvent.click(screen.getByRole("button", { name: "Salvar" }));

    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.queryByText("Configuração salva.")).not.toBeInTheDocument();
  });

  it("explains that the project is already prepared", async () => {
    await openUnprepared();
    vi.mocked(api.initProject).mockRejectedValue(
      apiError("The project already has a featureflow.yaml", { code: "already_configured" }),
    );

    choose(providerField(), "openai");
    choose(modelField(), "gpt-4o-mini");
    fireEvent.click(screen.getByRole("button", { name: "Preparar projeto" }));

    expect(
      await screen.findByText("O projeto já tem um featureflow.yaml. Recarregue a página."),
    ).toBeInTheDocument();
  });

  it.each([
    ["unknown_project", "Projeto não encontrado."],
    ["invalid_config", "O featureflow.yaml deste projeto é inválido."],
  ])("explains a status that cannot be loaded (%s)", async (code, message) => {
    vi.mocked(api.getProjectStatus).mockRejectedValue(apiError("refused", { code }));
    renderApp(URL_PATH);

    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Preparar projeto" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Salvar" })).not.toBeInTheDocument();
  });
});
