import type {
  Activity,
  AiChoice,
  ChangeRequestFields,
  Gate,
  LlmSettings,
  OllamaModels,
  Project,
  ProjectStatus,
  RunData,
  RunGraph,
  RunMetrics,
} from "../types";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8000";

/** `background` only applies with a project: without one the calls stay synchronous. */
function endpoint(path: string, project?: string, background = false): string {
  const extra = background ? "&background=true" : "";
  const query = project ? `?project=${encodeURIComponent(project)}${extra}` : "";
  return `${API_BASE}${path}${query}`;
}

function jsonBody(method: "POST" | "PUT", body: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

/** A refused request throws an Error that also carries the body's `code`, `fields` and `files`. */
async function parseResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    let extras = {};
    try {
      const { detail, ...rest } = (await response.json()) as { detail?: string };
      if (detail) {
        message = detail;
      }
      extras = rest;
    } catch {
      // fallback to default message
    }
    throw Object.assign(new Error(message), extras);
  }
  return (await response.json()) as T;
}

export async function listProjects(): Promise<Project[]> {
  const response = await fetch(endpoint("/projects"));
  return parseResponse<Project[]>(response);
}

export async function getProjectStatus(project: string): Promise<ProjectStatus> {
  const response = await fetch(endpoint("/projects/status", project));
  return parseResponse<ProjectStatus>(response);
}

export async function initProject(project: string, choice: AiChoice): Promise<ProjectStatus> {
  const response = await fetch(endpoint("/projects/init", project), jsonBody("POST", choice));
  return parseResponse<ProjectStatus>(response);
}

export async function saveLlmSettings(project: string, settings: LlmSettings): Promise<ProjectStatus> {
  const response = await fetch(endpoint("/projects/llm", project), jsonBody("PUT", settings));
  return parseResponse<ProjectStatus>(response);
}

export async function listOllamaModels(): Promise<OllamaModels> {
  const response = await fetch(endpoint("/ollama/models"));
  return parseResponse<OllamaModels>(response);
}

export async function listRuns(project?: string): Promise<RunData[]> {
  const response = await fetch(endpoint("/runs", project));
  return parseResponse<RunData[]>(response);
}

export type LlmMode = "cheap" | "standard" | "premium";

export async function createRun(story: string, mode?: LlmMode, project?: string): Promise<RunData> {
  const payload = mode ? { story: story.trim(), mode } : { story: story.trim() };
  const response = await fetch(endpoint("/runs", project, true), jsonBody("POST", payload));
  const body = await parseResponse<{ run: RunData }>(response);
  return body.run;
}

export async function getRun(runId: string, project?: string): Promise<RunData> {
  const response = await fetch(endpoint(`/runs/${runId}`, project));
  return parseResponse<RunData>(response);
}

export async function getRunGraph(runId: string, project?: string): Promise<RunGraph> {
  const response = await fetch(endpoint(`/runs/${runId}/graph`, project));
  return parseResponse<RunGraph>(response);
}

export async function getRunMetrics(runId: string, project?: string): Promise<RunMetrics> {
  const response = await fetch(endpoint(`/runs/${runId}/metrics`, project));
  return parseResponse<RunMetrics>(response);
}

export async function decideGate(
  runId: string,
  gate: Gate,
  approved: boolean,
  note: string,
  project?: string,
): Promise<{ run: RunData; decision: "approved" | "rejected"; note?: string }> {
  const url = endpoint(`/runs/${runId}/approve`, project, approved);
  const response = await fetch(url, jsonBody("POST", { gate, approved, note }));
  return parseResponse<{ run: RunData; decision: "approved" | "rejected"; note?: string }>(response);
}

export async function runNext(runId: string, project?: string): Promise<RunData> {
  const response = await fetch(endpoint(`/runs/${runId}/next`, project, true), { method: "POST" });
  const body = await parseResponse<{ run: RunData }>(response);
  return body.run;
}

export async function getActivity(runId: string, project?: string): Promise<Activity> {
  const response = await fetch(endpoint(`/runs/${runId}/activity`, project));
  return parseResponse<Activity>(response);
}

export async function getChangeRequest(runId: string, project?: string): Promise<ChangeRequestFields> {
  const response = await fetch(endpoint(`/runs/${runId}/change-request`, project));
  return parseResponse<ChangeRequestFields>(response);
}

export async function saveChangeRequest(
  runId: string,
  fields: ChangeRequestFields,
  project?: string,
): Promise<ChangeRequestFields> {
  const response = await fetch(endpoint(`/runs/${runId}/change-request`, project), jsonBody("PUT", fields));
  return parseResponse<ChangeRequestFields>(response);
}

export async function createPullRequest(runId: string, project?: string): Promise<RunData> {
  const response = await fetch(endpoint(`/runs/${runId}/pr`, project), { method: "POST" });
  const body = await parseResponse<{ run: RunData }>(response);
  return body.run;
}

export async function getArtifact(runId: string, name: string, project?: string): Promise<string> {
  const response = await fetch(endpoint(`/runs/${runId}/artifacts/${name}`, project));
  if (!response.ok) {
    throw new Error(`Artifact ${name} not found`);
  }
  return response.text();
}
