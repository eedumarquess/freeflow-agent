import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";

import { getArtifact } from "../lib/api";
import { projectArgs } from "../lib/project";

const ARTIFACTS = [
  "change-request.md",
  "test-plan.md",
  "run-report.md",
  "risk-report.md",
  "pr-comment.md",
];

interface ArtifactsPanelProps {
  runId: string;
  project: string | null;
  /** Changes when the run is read again, so the artifact is read again too. */
  revision: number;
  /** An artifact already shown elsewhere on the screen: it stays listed, but is not opened first. */
  shownElsewhere?: string;
}

export function ArtifactsPanel({ runId, project, revision, shownElsewhere }: ArtifactsPanelProps): JSX.Element {
  const [choice, setSelected] = useState<string | null>(null);
  const selected = choice ?? ARTIFACTS.find((name) => name !== shownElsewhere) ?? ARTIFACTS[0];
  const [content, setContent] = useState<string>("");
  const [error, setError] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(false);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError("");
    getArtifact(runId, selected, ...projectArgs(project))
      .then((text) => {
        if (alive) {
          setContent(text);
        }
      })
      .catch((err: Error) => {
        if (alive) {
          setContent("");
          setError(err.message);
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
  }, [runId, project, selected, revision]);

  return (
    <section className="card">
      <h3>Artifacts</h3>
      <div className="artifact-tabs">
        {ARTIFACTS.map((name) => (
          <button
            key={name}
            type="button"
            className={selected === name ? "active" : ""}
            onClick={() => setSelected(name)}
          >
            {name}
          </button>
        ))}
      </div>
      {loading && <p>Loading artifact...</p>}
      {error && <p className="error">{error}</p>}
      {!loading && !error && (
        <div className="markdown">
          <ReactMarkdown>{content}</ReactMarkdown>
        </div>
      )}
    </section>
  );
}
