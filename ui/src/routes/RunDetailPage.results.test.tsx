import { screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../lib/api";
import { mockRunScreen, renderApp, RUN_PATH, runData } from "../test/projectApp";
import type { RunData } from "../types";

vi.mock("../lib/api", async (importOriginal) =>
  (await import("../test/apiMock")).mockedApi(await importOriginal<object>()),
);

const NO_PATCH = /aprovar não aplica nada e só roda os testes/i;

async function open(overrides: Partial<RunData>): Promise<void> {
  vi.mocked(api.getRun).mockResolvedValue(runData(overrides));
  renderApp(RUN_PATH);
  await screen.findByText("Run run-1");
}

const patchGate: Partial<RunData> = {
  status: "WAITING_APPROVAL_PATCH",
  approvals_state: { pending_gate: "patch" },
};

const isBefore = (first: Element, second: Element) =>
  !!(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING);

describe("patch gate", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    mockRunScreen();
  });

  it("shows the diff above the decision buttons", async () => {
    await open({ ...patchGate, edits: { patch_text: "+linha proposta" } });

    const diff = screen.getByText("+linha proposta");
    for (const button of screen.getAllByRole("button", { name: /^(Approve|Reject)$/ })) {
      expect(isBefore(diff, button)).toBe(true);
    }
    expect(screen.queryByText(NO_PATCH)).not.toBeInTheDocument();
  });

  it.each([
    ["with applied changes", "+linha já aplicada"],
    ["with no diff at all", ""],
  ])("warns that approving applies nothing, %s", async (_name, applied) => {
    await open({
      ...patchGate,
      edits: {
        patch_text: "",
        applied_diff: applied,
        patch_note: "No patch was generated: no target files were identified.",
      },
    });

    expect(screen.getByText(NO_PATCH)).toBeInTheDocument();
    expect(screen.getByText(/No patch was generated: no target files were identified\./)).toBeInTheDocument();
  });

  it("does not warn outside the patch gate", async () => {
    await open({ edits: { patch_text: "" } });

    expect(screen.queryByText(NO_PATCH)).not.toBeInTheDocument();
  });
});

describe("test results", () => {
  const testsBox = () =>
    within(screen.getByRole("heading", { name: "Testes" }).closest("section") as HTMLElement);

  beforeEach(() => {
    vi.resetAllMocks();
    mockRunScreen();
  });

  it("says the tests passed and shows their output", async () => {
    await open({ test_results: { exit_code: 0, stdout: "3 passed in 0.10s", stderr: "" } });

    expect(testsBox().getByText("Passou")).toBeInTheDocument();
    expect(testsBox().queryByText("Falhou")).not.toBeInTheDocument();
    expect(testsBox().getByText(/3 passed in 0\.10s/)).toBeInTheDocument();
  });

  it.each([1, 127])("says the tests failed with exit code %i and shows the output", async (exit_code) => {
    await open({ test_results: { exit_code, stdout: "1 failed, 2 passed", stderr: "command not found: pytest" } });

    expect(testsBox().getByText("Falhou")).toBeInTheDocument();
    expect(testsBox().queryByText("Passou")).not.toBeInTheDocument();
    expect(testsBox().getByText(/1 failed, 2 passed/)).toBeInTheDocument();
    expect(testsBox().getByText(/command not found: pytest/)).toBeInTheDocument();
  });

  it.each([null, undefined])("has no tests box when the results are %s", async (test_results) => {
    await open({ test_results });

    expect(screen.queryByRole("heading", { name: "Testes" })).not.toBeInTheDocument();
  });
});
