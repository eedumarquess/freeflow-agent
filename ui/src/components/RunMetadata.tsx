import type { RunData } from "../types";

function formatIsoDate(iso: string | null | undefined): string {
  if (!iso) return "-";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString("pt-BR", {
      day: "numeric",
      month: "long",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      timeZoneName: "short",
    });
  } catch {
    return iso;
  }
}

export function RunMetadata({ run }: { run: RunData }): JSX.Element {
  return (
    <section className="card">
      <h3>Metadata</h3>
      <table>
        <tbody>
          <tr>
            <th scope="row">Created</th>
            <td>{formatIsoDate(run.created_at)}</td>
          </tr>
          <tr>
            <th scope="row">Updated</th>
            <td>{formatIsoDate(run.updated_at)}</td>
          </tr>
          <tr>
            <th scope="row">Last node</th>
            <td>{run.status_meta?.last_node ?? "-"}</td>
          </tr>
          <tr>
            <th scope="row">Message</th>
            <td>{run.status_meta?.message ?? "-"}</td>
          </tr>
          {run.failure_reason && (
            <tr>
              <th scope="row" className="error">Failure</th>
              <td className="error">{run.failure_reason}</td>
            </tr>
          )}
        </tbody>
      </table>
    </section>
  );
}
