import { textoDoProblema, type Problema } from "../lib/textos";

/** What the API refused or blocks, in Portuguese, with the problems and files involved. */
export function ProblemNotice({ problem }: { problem: Problema }): JSX.Element {
  return (
    <div className="error">
      <p>{textoDoProblema(problem)}</p>
      {!!problem.problems?.length && (
        <ul>
          {problem.problems.map((text) => (
            <li key={text}>{text}</li>
          ))}
        </ul>
      )}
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
