import { useState } from "react";

import { useRefusal } from "../hooks/useRefusal";
import { textoDoProblema } from "../lib/textos";
import type { RunData } from "../types";

interface PullRequestCardProps {
  run: RunData;
  running: boolean;
  onCreate: () => Promise<void>;
}

export function PullRequestCard({ run, running, onCreate }: PullRequestCardProps): JSX.Element {
  const [creating, setCreating] = useState(false);
  const [problem, setProblem] = useRefusal(running);

  const create = async (): Promise<void> => {
    setCreating(true);
    setProblem(null);
    try {
      await onCreate();
    } catch (err) {
      setProblem(err as Error);
    } finally {
      setCreating(false);
    }
  };

  const error = problem ? textoDoProblema(problem) : !run.pr?.url && run.pr_error;

  return (
    <section className="card">
      <h3>Pull request</h3>
      {run.pr?.url ? (
        <p>
          PR aberto:{" "}
          <a href={run.pr.url} target="_blank" rel="noreferrer">
            {run.pr.url}
          </a>
          {run.pr.branch && (
            <>
              {" "}
              (<code>{run.pr.branch}</code> → <code>{run.pr.base}</code>)
            </>
          )}
        </p>
      ) : (
        <>
          <p>Faz commit dos arquivos da run, envia a branch e abre o PR com o pr-comment.md.</p>
          <button type="button" disabled={creating || running} onClick={() => void create()}>
            {creating ? "Abrindo PR…" : "Abrir PR no GitHub"}
          </button>
        </>
      )}
      {error && <p className="error">{error}</p>}
    </section>
  );
}
