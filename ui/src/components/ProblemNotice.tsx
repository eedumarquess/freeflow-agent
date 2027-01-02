import { textoDoProblema, type Problema } from "../lib/textos";

/** What the API refused or blocks, in Portuguese, with the files involved. */
export function ProblemNotice({ problem }: { problem: Problema }): JSX.Element {
  return (
    <div className="error">
      <p>{textoDoProblema(problem)}</p>
      {!!problem.files?.length && (
        <ul>
          {problem.files.map((file) => (
            <li key={file}>
              <code>{file}</code>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
