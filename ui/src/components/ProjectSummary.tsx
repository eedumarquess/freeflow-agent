import { ProblemNotice } from "./ProblemNotice";
import type { ProjectStatus } from "../types";

/** Where the runs of a project start from, and what keeps a new one from being created. */
export function ProjectSummary({ status }: { status: ProjectStatus }): JSX.Element {
  return (
    <section className="card">
      <p>
        Branch: <code>{status.branch ?? "nenhum (HEAD solto)"}</code>
      </p>
      {status.test_command && (
        <p>
          Python dos testes: <code className="path">{status.test_command[0]}</code>
        </p>
      )}
      {status.test_env_warning === "pytest_missing" && (
        <p className="warning">O ambiente deste projeto não tem o pytest instalado: os testes vão falhar.</p>
      )}
      {status.blockers.map((blocker) => (
        <ProblemNotice key={blocker.code} problem={blocker} />
      ))}
    </section>
  );
}
