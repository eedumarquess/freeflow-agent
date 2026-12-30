import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "./api";

const PROJECT = "02-clientes/loja & cia";
const fetchMock = vi.fn();

function respond(body: unknown, status = 200): void {
  fetchMock.mockImplementation(async () => new Response(JSON.stringify(body), { status }));
}

function lastCall(): { url: URL; method: string; body: unknown } {
  const [input, init] = fetchMock.mock.lastCall as [string, RequestInit?];
  return {
    url: new URL(input),
    method: init?.method ?? "GET",
    body: init?.body ? JSON.parse(init.body as string) : undefined,
  };
}

describe("lib/api with a project", () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
    respond({ run: { run_id: "run-1", status: "CREATED" } });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each([
    ["listRuns", (p: string) => api.listRuns(p), "/runs"],
    ["createRun", (p: string) => api.createRun("story", undefined, p), "/runs"],
    ["getRun", (p: string) => api.getRun("run-1", p), "/runs/run-1"],
    ["getRunGraph", (p: string) => api.getRunGraph("run-1", p), "/runs/run-1/graph"],
    ["getRunMetrics", (p: string) => api.getRunMetrics("run-1", p), "/runs/run-1/metrics"],
    ["decideGate", (p: string) => api.decideGate("run-1", "plan", true, "", p), "/runs/run-1/approve"],
    ["runNext", (p: string) => api.runNext("run-1", p), "/runs/run-1/next"],
    ["createPullRequest", (p: string) => api.createPullRequest("run-1", p), "/runs/run-1/pr"],
    ["getArtifact", (p: string) => api.getArtifact("run-1", "run-report.md", p), "/runs/run-1/artifacts/run-report.md"],
  ])("%s sends the project in the query", async (_name, call, path) => {
    await call(PROJECT);

    expect(lastCall().url.pathname).toBe(path);
    expect(lastCall().url.searchParams.get("project")).toBe(PROJECT);
  });

  it("sends no query without a project", async () => {
    await api.listRuns();
    expect(lastCall().url.search).toBe("");
    await api.getRun("run-1");
    expect(lastCall().url.search).toBe("");
    await api.createRun("story");
    expect(lastCall().url.search).toBe("");
    expect(lastCall().body).toEqual({ story: "story" });
  });

  it("lists projects and Ollama models", async () => {
    const projects = [{ id: PROJECT, name: "loja & cia", has_python: true, configured: false }];
    respond(projects);
    await expect(api.listProjects()).resolves.toEqual(projects);
    expect(lastCall().url.pathname).toBe("/projects");

    respond({ running: true, models: ["qwen2.5:7b"] });
    await expect(api.listOllamaModels()).resolves.toEqual({ running: true, models: ["qwen2.5:7b"] });
    expect(lastCall().url.pathname).toBe("/ollama/models");
  });

  it("reads, prepares and configures a project", async () => {
    respond({ id: PROJECT, blockers: [] });

    await expect(api.getProjectStatus(PROJECT)).resolves.toEqual({ id: PROJECT, blockers: [] });
    expect(lastCall().url.pathname).toBe("/projects/status");
    expect(lastCall().url.searchParams.get("project")).toBe(PROJECT);

    await api.initProject(PROJECT, { provider: "ollama", model: "qwen2.5:7b" });
    expect(lastCall()).toMatchObject({ method: "POST", body: { provider: "ollama", model: "qwen2.5:7b" } });
    expect(lastCall().url.pathname).toBe("/projects/init");
    expect(lastCall().url.searchParams.get("project")).toBe(PROJECT);

    await api.saveLlmSettings(PROJECT, { enabled: false, provider: "openai", model: "gpt-4o-mini" });
    expect(lastCall()).toMatchObject({
      method: "PUT",
      body: { enabled: false, provider: "openai", model: "gpt-4o-mini" },
    });
    expect(lastCall().url.pathname).toBe("/projects/llm");
    expect(lastCall().url.searchParams.get("project")).toBe(PROJECT);
  });

  it("keeps code, fields and files of an error", async () => {
    respond({ detail: "conflict", code: "provider_settings_conflict", fields: ["api_key"] }, 409);
    await expect(api.saveLlmSettings(PROJECT, { enabled: true, provider: "openai", model: "m" })).rejects.toMatchObject({
      message: "conflict",
      code: "provider_settings_conflict",
      fields: ["api_key"],
    });

    respond({ detail: "dirty tree", code: "dirty", files: ["a.py"] }, 409);
    await expect(api.createRun("story", undefined, PROJECT)).rejects.toMatchObject({
      message: "dirty tree",
      code: "dirty",
      files: ["a.py"],
    });
  });

  it("keeps the code when an artifact request is refused", async () => {
    respond({ detail: "Unknown project: x", code: "unknown_project" }, 404);

    await expect(api.getProjectStatus("x")).rejects.toMatchObject({ code: "unknown_project" });
  });
});
