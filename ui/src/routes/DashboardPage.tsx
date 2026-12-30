import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { createRun, getProjectStatus, listRuns, type LlmMode } from "../lib/api";
import { projectArgs, projectName, projectQuery } from "../lib/project";
import { textoDoProblema, type Problema } from "../lib/textos";
import { ProblemNotice } from "../components/ProblemNotice";
import { ProjectSummary } from "../components/ProjectSummary";
import { StatusBadge } from "../components/StatusBadge";
import type { ProjectStatus, RunData } from "../types";

function sortByUpdatedAt(items: RunData[]): RunData[] {
  return [...items].sort((a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? ""));
}

function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) {
    return "-";
  }
  return `${seconds.toFixed(2)}s`;
}

export function DashboardPage(): JSX.Element {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const project = searchParams.get("projeto");
  const [status, setStatus] = useState<ProjectStatus | null>(null);
  const [statusError, setStatusError] = useState("");
  const [runs, setRuns] = useState<RunData[]>([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [newRunStory, setNewRunStory] = useState("");
  const [newRunMode, setNewRunMode] = useState<LlmMode | "">("");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<Problema | null>(null);

  const refreshRuns = useCallback(() => {
    listRuns(...projectArgs(project))
      .then((data) => setRuns(sortByUpdatedAt(data)))
      .catch((err: Error) => setError(textoDoProblema(err)));
  }, [project]);

  useEffect(() => {
    if (!project) {
      return;
    }
    let alive = true;
    getProjectStatus(project)
      .then((data) => {
        if (alive) {
          setStatus(data);
        }
      })
      .catch((err: Error) => {
        if (alive) {
          setStatusError(textoDoProblema(err));
        }
      });
    return () => {
      alive = false;
    };
  }, [project]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError("");
    listRuns(...projectArgs(project))
      .then((data) => {
        if (alive) {
          setRuns(sortByUpdatedAt(data));
        }
      })
      .catch((err: Error) => {
        if (alive) {
          setError(textoDoProblema(err));
        }
      })
      .finally(() => {
        if (alive) {
          setLoading(false);
        }
      });
    return () => {
      alive = false;
    };
  }, [project]);

  // With a project, creating waits for its blockers to be known.
  const blocked = !!project && (!status || status.blockers.length > 0);

  // A run takes a while to create: whoever left this screen meanwhile is not pulled back.
  const onScreen = useRef(true);
  useEffect(() => {
    onScreen.current = true;
    return () => {
      onScreen.current = false;
    };
  }, []);

  const handleCreateRun = () => {
    const story = newRunStory.trim();
    if (!story) {
      setCreateError({ message: "Digite a descrição da story." });
      return;
    }
    setCreating(true);
    setCreateError(null);
    createRun(story, newRunMode || undefined, ...projectArgs(project))
      .then((run) => {
        if (!onScreen.current) {
          return;
        }
        setNewRunStory("");
        refreshRuns();
        navigate(`/runs/${run.run_id}${projectQuery(project)}`);
      })
      .catch((err: Error) => {
        setCreateError(err);
      })
      .finally(() => {
        setCreating(false);
      });
  };

  const filtered = useMemo(
    () => runs.filter((run) => run.run_id.toLowerCase().includes(search.toLowerCase())),
    [runs, search],
  );

  return (
    <main className="page">
      {project ? (
        <header>
          <nav className="links">
            <Link to="/">Projetos</Link>
            <Link to={`/config${projectQuery(project)}`}>Configuração</Link>
          </nav>
          <h1>Execuções de {projectName(project)}</h1>
        </header>
      ) : (
        <header>
          <h1>Freeflow Runs</h1>
          <p>Dashboard of workflow runs and approval gates.</p>
        </header>
      )}

      {statusError && <p className="error">{statusError}</p>}
      {status && <ProjectSummary status={status} />}

      <section className="card">
        <h2>Iniciar nova run</h2>
        <p>Informe a story ou descrição da feature (como na CLI: <code>python -m cli.main run &quot;...&quot;</code>).</p>
        <label htmlFor="new-run-story">Story / descrição</label>
        <textarea
          id="new-run-story"
          value={newRunStory}
          onChange={(e) => setNewRunStory(e.target.value)}
          placeholder="Ex: Adicionar endpoint GET /health e testes"
          rows={3}
          disabled={creating}
        />
        <label htmlFor="new-run-mode">Modo de LLM</label>
        <select
          id="new-run-mode"
          value={newRunMode}
          onChange={(e) => setNewRunMode(e.target.value as LlmMode | "")}
          disabled={creating}
        >
          <option value="">Padrão do featureflow.yaml</option>
          <option value="cheap">Barato: só o plano usa LLM</option>
          <option value="standard">Padrão: plano + proposta</option>
          <option value="premium">Caro: + diagnóstico e revisão</option>
        </select>
        {createError && <ProblemNotice problem={createError} />}
        <div style={{ display: "flex", gap: "0.5rem", marginTop: "0.5rem" }}>
          <button
            type="button"
            className="btn-primary"
            onClick={handleCreateRun}
            disabled={creating || blocked}
          >
            {creating ? "Criando…" : project ? "Criar execução" : "Criar run"}
          </button>
        </div>
      </section>

      <section className="card">
        <label htmlFor="search-run">Search run ID</label>
        <input
          id="search-run"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="Type run ID..."
        />
      </section>

      {loading && <p>Loading runs...</p>}
      {error && !statusError && <p className="error">{error}</p>}

      {!loading && !error && (
        <section className="card">
          <table>
            <thead>
              <tr>
                <th>Run</th>
                <th>Status</th>
                <th>Pending Gate</th>
                <th>Duration</th>
                <th>Loops</th>
                <th>Failures</th>
                <th>Updated</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((run) => (
                <tr key={run.run_id}>
                  <td>
                    <Link to={`/runs/${run.run_id}${projectQuery(project)}`}>{run.run_id}</Link>
                  </td>
                  <td>
                    <StatusBadge status={run.status} />
                  </td>
                  <td>{run.approvals_state?.pending_gate ?? "-"}</td>
                  <td>{formatDuration(run.metrics_summary?.total_duration_sec)}</td>
                  <td>{run.metrics_summary?.loop_iters ?? "-"}</td>
                  <td>{run.metrics_summary?.total_failures ?? "-"}</td>
                  <td>{run.updated_at ?? "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!filtered.length && <p>No runs found.</p>}
        </section>
      )}
    </main>
  );
}
