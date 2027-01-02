// Shared support for the project screens: the real <App /> routes (lib/api mocked by ./apiMock).
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter, type NavigateFunction, useLocation, useNavigate } from "react-router-dom";
import { vi } from "vitest";

import { App } from "../App";
import * as api from "../lib/api";
import type { Activity, ChangeRequestFields, ProjectStatus, RunData } from "../types";

export const PROJECT = "01-projetos-pessoais/reserva-api";
export const PROJECT_NAME = "reserva-api";

export function projectStatus(overrides: Partial<ProjectStatus> = {}): ProjectStatus {
  return {
    id: PROJECT,
    branch: "main",
    write_roots: ["app", "tests"],
    test_command: ["python", "-m", "pytest", "-q"],
    llm: { enabled: true, provider: "ollama", model: "qwen2.5:7b", has_api_key: false },
    github_enabled: false,
    blockers: [],
    ...overrides,
  };
}

export function unpreparedStatus(): ProjectStatus {
  return projectStatus({
    write_roots: [],
    test_command: null,
    llm: null,
    blockers: [{ code: "not_configured", message: "The project has no featureflow.yaml" }],
  });
}

export function runData(overrides: Partial<RunData> = {}): RunData {
  return {
    run_id: "run-1",
    status: "WAITING_APPROVAL_PLAN",
    approvals_state: { pending_gate: "plan" },
    approvals: [],
    commands: [],
    ...overrides,
  };
}

export const RUN_PATH = `/runs/run-1?projeto=${encodeURIComponent(PROJECT)}`;

/** What GET /runs/{id}/activity answers when nothing is running. */
export function activity(overrides: Partial<Activity> = {}): Activity {
  return { running: false, node: null, node_started_at: null, started_at: null, error: null, ...overrides };
}

export function changeRequest(overrides: Partial<ChangeRequestFields> = {}): ChangeRequestFields {
  return {
    objective: "Criar o endpoint de saúde",
    scope: "- rota GET /health\n- teste da rota",
    out_of_scope: "Autenticação",
    definition_of_done: "pytest passa",
    risks: "Nenhum relevante",
    ...overrides,
  };
}

/** Everything the run screen reads besides the run itself. Only for tests that mock lib/api with ./apiMock. */
export function mockRunScreen(): void {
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
  vi.mocked(api.getArtifact).mockImplementation(async (_runId, name) => `# conteúdo de ${name}`);
  vi.mocked(api.getActivity).mockResolvedValue(activity());
  vi.mocked(api.getChangeRequest).mockResolvedValue(changeRequest());
  vi.mocked(api.saveChangeRequest).mockImplementation(async (_runId, fields) => fields);
}

/** Errors of lib/api are Errors carrying the body's `code` and extras. */
export function apiError(detail: string, extras: Record<string, unknown>): Error {
  return Object.assign(new Error(detail), extras);
}

let navigateApp: NavigateFunction;

/** Moves the rendered app to another URL, like the browser's back and forward. */
export function goTo(path: string): void {
  act(() => navigateApp(path));
}

/** A promise answered by the test, when it wants a late response. */
export function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => Promise<void> } {
  let settle!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    settle = done;
  });
  return { promise, resolve: (value) => act(async () => settle(value)) };
}

function LocationProbe(): JSX.Element {
  const location = useLocation();
  navigateApp = useNavigate();
  return <output data-testid="location">{location.pathname + location.search}</output>;
}

export function renderApp(path: string): void {
  render(
    <MemoryRouter initialEntries={[path]}>
      <App />
      <LocationProbe />
    </MemoryRouter>,
  );
}

export function currentLocation(): URL {
  return new URL(screen.getByTestId("location").textContent ?? "", "http://app.test");
}

export function linkTarget(link: HTMLElement): URL {
  return new URL(link.getAttribute("href") ?? "", "http://app.test");
}

/** The innermost element whose whole text is `text`, even when split across child tags. */
export function byFullText(text: string): (content: string, element: Element | null) => boolean {
  const matches = (element: Element) => element.textContent?.replace(/\s+/g, " ").trim() === text;
  return (_content, element) => !!element && matches(element) && !Array.from(element.children).some(matches);
}
