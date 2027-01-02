// Must not import the app: it is loaded from inside the vi.mock factory of lib/api.
import { vi } from "vitest";

/** Factory for vi.mock("../lib/api"): every call is a vi.fn(), other exports stay real. */
export function mockedApi(actual: object): object {
  const names = [
    "listProjects",
    "getProjectStatus",
    "initProject",
    "saveLlmSettings",
    "listOllamaModels",
    "listRuns",
    "createRun",
    "getRun",
    "getRunGraph",
    "getRunMetrics",
    "decideGate",
    "runNext",
    "createPullRequest",
    "getArtifact",
    "getActivity",
    "getChangeRequest",
    "saveChangeRequest",
  ];
  return { ...actual, ...Object.fromEntries(names.map((name) => [name, vi.fn()])) };
}
