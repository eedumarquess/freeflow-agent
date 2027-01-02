import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { ActivityBox } from "../components/ActivityBox";
import { ArtifactsPanel } from "../components/ArtifactsPanel";
import { DiffViewer } from "../components/DiffViewer";
import { GateActions } from "../components/GateActions";
import { GraphView } from "../components/GraphView";
import { PlanForm } from "../components/PlanForm";
import { ProblemNotice } from "../components/ProblemNotice";
import { PullRequestCard } from "../components/PullRequestCard";
import { RunMetadata } from "../components/RunMetadata";
import { RunMetricsCard } from "../components/RunMetricsCard";
import { RunRecords } from "../components/RunRecords";
import { StatusBadge } from "../components/StatusBadge";
import { TestsBox } from "../components/TestsBox";
import { useActivity } from "../hooks/useActivity";
import { usePlanForm } from "../hooks/usePlanForm";
import { useRefusal } from "../hooks/useRefusal";
import { createPullRequest, decideGate, getRun, getRunGraph, getRunMetrics, runNext } from "../lib/api";
import { projectArgs, projectQuery } from "../lib/project";
import type { Problema } from "../lib/textos";
import type { Gate, RunData, RunGraph, RunMetrics } from "../types";

/** The status that shows a gate was already approved, even if it is still listed as pending. */
const APPROVED_STATUS: Record<Gate, string> = {
  plan: "APPROVED_PLAN",
  patch: "APPROVED_PATCH",
  final: "FINALIZED",
};

export function RunDetailPage(): JSX.Element {
  const { runId = "" } = useParams();
  const [searchParams] = useSearchParams();
  const project = searchParams.get("projeto");
  const backTo = project ? `/runs${projectQuery(project)}` : "/";
  const [run, setRun] = useState<RunData | null>(null);
  const [graph, setGraph] = useState<RunGraph | null>(null);
  const [metrics, setMetrics] = useState<RunMetrics | null>(null);
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const [loadError, setLoadError] = useState("");
  const [busy, setBusy] = useState<"decision" | "next" | "save" | null>(null);
  const [decisionMessage, setDecisionMessage] = useState("");
  const latestRead = useRef(0);

  // Only the first read shows "Loading": reading again keeps the page and what was typed on it.
  // Answers false when the screen was not brought up to date.
  const loadData = useCallback(async (): Promise<boolean> => {
    const read = ++latestRead.current;
    try {
      const [runData, graphData, metricsData] = await Promise.all([
        getRun(runId, ...projectArgs(project)),
        getRunGraph(runId, ...projectArgs(project)),
        getRunMetrics(runId, ...projectArgs(project)),
      ]);
      // A read that answers after a newer one was asked is out of date.
      if (read !== latestRead.current) {
        return false;
      }
      setRun(runData);
      setGraph(graphData);
      setMetrics(metricsData);
      setRevision((n) => n + 1);
      setLoadError("");
      setLoading(false);
      return true;
    } catch (err) {
      if (read === latestRead.current) {
        setLoadError((err as Error).message);
        setLoading(false);
      }
      return false;
    }
  }, [runId, project]);

  const { activity, check } = useActivity(runId, project, !loading, loadData);
  const running = !!activity?.running;
  const [problem, setProblem] = useRefusal(running);

  // The activity first: work that ends in between is then seen by the read of the run.
  useEffect(() => {
    void check().then(loadData);
  }, [check, loadData]);

  // If status already passed this gate, don't show it as pending (avoids double-approve)
  const rawPending = run?.approvals_state?.pending_gate ?? null;
  const pendingGate = rawPending && run?.status === APPROVED_STATUS[rawPending] ? null : rawPending;

  const plan = usePlanForm(runId, project, pendingGate === "plan", running);

  /** Runs one action of the screen; a refusal is shown on it. */
  const perform = async (kind: NonNullable<typeof busy>, action: () => Promise<void>) => {
    setBusy(kind);
    setProblem(null);
    setDecisionMessage("");
    try {
      await action();
    } catch (err) {
      setProblem(err as Error);
    } finally {
      setBusy(null);
    }
  };

  /** With work started, shows the run the API answered: it is only read again when the work ends. */
  const follow = async (answered?: RunData) => {
    const work = await check();
    if (answered) {
      setRun(answered);
    }
    if (!work?.running) {
      await loadData();
    }
  };

  const isBusyWithThisRun = (error: Problema) => error.code === "job_running" && error.run_id === runId;

  /**
   * A refusal may mean the screen fell behind (another tab, a lost answer), so it catches up before
   * the refusal is shown. `behind` tells which refusals mean that.
   */
  async function catchingUp<T>(request: () => Promise<T>, behind: (error: Problema) => boolean = () => true) {
    try {
      return await request();
    } catch (err) {
      if (behind(err as Error)) {
        await follow();
      }
      throw err;
    }
  }

  // A refused save keeps the screen as it is, with what was typed, unless the run is being worked on.
  const savePlan = () => catchingUp(plan.save, isBusyWithThisRun);

  const onDecision = (gate: Gate, approved: boolean, note: string) =>
    perform("decision", async () => {
      if (approved && gate === "plan" && plan.dirty) {
        await savePlan();
      }
      const result = await catchingUp(() => decideGate(runId, gate, approved, note, ...projectArgs(project)));
      setDecisionMessage(`Gate ${gate} ${result.decision}.`);
      await follow(result.run);
    });

  const onNext = () =>
    perform("next", async () => follow(await catchingUp(() => runNext(runId, ...projectArgs(project)))));

  const onCreatePr = () =>
    catchingUp(async () => setRun(await createPullRequest(runId, ...projectArgs(project))), isBusyWithThisRun);

  if (loading) {
    return <p className="page">Loading run details...</p>;
  }

  if (!run && loadError) {
    return (
      <main className="page">
        <p className="error">{loadError}</p>
        <Link to={backTo}>Back</Link>
      </main>
    );
  }

  if (!run) {
    return (
      <main className="page">
        <p className="error">Run not found.</p>
        <Link to={backTo}>Back</Link>
      </main>
    );
  }

  const diffText = run.edits?.patch_text || run.edits?.applied_diff || run.context?.current_diff || "";
  // At the patch gate only patch_text gets applied; anything else shown is context.
  const diffTitle =
    pendingGate === "patch" && !run.edits?.patch_text && diffText
      ? "Diff — no pending patch (approving applies nothing)"
      : undefined;

  // Interrupted: nothing to decide, nothing running and not over.
  const canContinue = !pendingGate && !running && run.status !== "FINALIZED" && run.status !== "FAILED";
  const diffViewer = <DiffViewer diffText={diffText} title={diffTitle} />;

  return (
    <main className="page">
      <header className="detail-header">
        <div>
          <Link to={backTo}>Back</Link>
          <h1>Run {run.run_id}</h1>
        </div>
        <StatusBadge status={run.status} />
      </header>

      {loadError && <p className="error">{loadError}</p>}
      {activity?.running && <ActivityBox activity={activity} />}
      {!running && activity?.error && <p className="error">A última etapa falhou: {activity.error}</p>}

      <RunMetadata run={run} />

      {decisionMessage && <p className="success">{decisionMessage}</p>}

      {plan.fields && (
        <PlanForm
          fields={plan.fields}
          dirty={plan.dirty}
          disabled={!!busy || running}
          onChange={plan.setFields}
          onSave={() => void perform("save", savePlan)}
        />
      )}

      {/* At the patch gate, what is being approved comes above the buttons. */}
      {pendingGate === "patch" && (
        <>
          {!run.edits?.patch_text && (
            <div className="warning">
              <p>Não há patch pendente: aprovar não aplica nada e só roda os testes.</p>
              {run.edits?.patch_note && <p>Motivo: {run.edits.patch_note}</p>}
            </div>
          )}
          {diffViewer}
        </>
      )}

      {problem && <ProblemNotice problem={problem} />}

      {/* Keyed by gate, so the note of one decision is not sent with the next. */}
      <GateActions
        key={pendingGate ?? "none"}
        pendingGate={pendingGate}
        loading={!!busy || running}
        onDecision={onDecision}
      />

      {run.test_results && <TestsBox results={run.test_results} />}

      {run.status === "FINALIZED" && <PullRequestCard run={run} running={running} onCreate={onCreatePr} />}

      {canContinue && (
        <section className="card">
          <h3>Continuar processo</h3>
          <p>Avance o workflow até a próxima pausa ou fim. Pode demorar vários minutos.</p>
          <button type="button" disabled={!!busy} onClick={() => void onNext()}>
            {busy === "next" ? "Executando…" : "Continuar"}
          </button>
        </section>
      )}

      <RunMetricsCard metrics={metrics} />
      <RunRecords run={run} />

      <ArtifactsPanel
        runId={run.run_id}
        project={project}
        revision={revision}
        shownElsewhere={plan.fields ? "change-request.md" : undefined}
      />
      {pendingGate !== "patch" && diffViewer}
      {graph && <GraphView nodes={graph.nodes} />}
    </main>
  );
}
