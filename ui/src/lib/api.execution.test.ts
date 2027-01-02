import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "./api";

const PROJECT = "02-clientes/loja & cia";
const FIELDS = {
  objective: "Criar o endpoint",
  scope: "- rota\n- teste",
  out_of_scope: "Autenticação",
  definition_of_done: "pytest passa",
  risks: "Nenhum",
};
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

describe("lib/api, running from the screen", () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
    respond({ run: { run_id: "run-1", status: "CREATED" } }, 202);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each([
    ["createRun", (p?: string) => api.createRun("story", undefined, p)],
    ["decideGate approving", (p?: string) => api.decideGate("run-1", "plan", true, "", p)],
    ["runNext", (p?: string) => api.runNext("run-1", p)],
  ])("%s asks for background work only with a project", async (_name, call) => {
    await call(PROJECT);
    expect(lastCall().url.searchParams.get("background")).toBe("true");
    expect(lastCall().url.searchParams.get("project")).toBe(PROJECT);

    await call();
    expect(lastCall().url.search).toBe("");
  });

  it("rejects a gate without background work", async () => {
    await api.decideGate("run-1", "patch", false, "não", PROJECT);

    expect(lastCall().url.searchParams.has("background")).toBe(false);
    expect(lastCall().url.searchParams.get("project")).toBe(PROJECT);
    expect(lastCall().body).toEqual({ gate: "patch", approved: false, note: "não" });
  });

  it("reads the activity of a run", async () => {
    const running = {
      running: true,
      node: "PLAN",
      node_started_at: "2027-01-02T12:00:00+00:00",
      started_at: "2027-01-02T11:59:00+00:00",
      error: null,
    };
    respond(running);

    await expect(api.getActivity("run-1", PROJECT)).resolves.toEqual(running);
    expect(lastCall().method).toBe("GET");
    expect(lastCall().url.pathname).toBe("/runs/run-1/activity");
    expect(lastCall().url.searchParams.get("project")).toBe(PROJECT);

    await api.getActivity("run-1");
    expect(lastCall().url.search).toBe("");
  });

  it("reads the plan fields of a run", async () => {
    respond(FIELDS);

    await expect(api.getChangeRequest("run-1", PROJECT)).resolves.toEqual(FIELDS);
    expect(lastCall().method).toBe("GET");
    expect(lastCall().url.pathname).toBe("/runs/run-1/change-request");
    expect(lastCall().url.searchParams.get("project")).toBe(PROJECT);

    await api.getChangeRequest("run-1");
    expect(lastCall().url.search).toBe("");
  });

  it("saves the plan fields of a run", async () => {
    respond(FIELDS);

    await expect(api.saveChangeRequest("run-1", FIELDS, PROJECT)).resolves.toEqual(FIELDS);
    expect(lastCall()).toMatchObject({ method: "PUT", body: FIELDS });
    expect(lastCall().url.pathname).toBe("/runs/run-1/change-request");
    expect(lastCall().url.searchParams.get("project")).toBe(PROJECT);

    await api.saveChangeRequest("run-1", FIELDS);
    expect(lastCall().url.search).toBe("");
  });

  it("keeps the code and problems of a refused plan", async () => {
    respond({ detail: "Invalid plan", code: "invalid_change_request", problems: ["Missing required section: Risks"] }, 422);

    await expect(api.saveChangeRequest("run-1", FIELDS, PROJECT)).rejects.toMatchObject({
      message: "Invalid plan",
      code: "invalid_change_request",
      problems: ["Missing required section: Risks"],
    });
  });
});
