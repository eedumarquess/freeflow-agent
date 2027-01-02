import type { RunData } from "../types";

export function TestsBox({ results }: { results: NonNullable<RunData["test_results"]> }): JSX.Element {
  const passed = results.exit_code === 0;
  const output = [results.stdout, results.stderr].filter(Boolean).join("\n");

  return (
    <section className="card">
      <h3>Testes</h3>
      <p className={passed ? "success" : "error"}>{passed ? "Passou" : "Falhou"}</p>
      {output && <pre className="output">{output}</pre>}
    </section>
  );
}
