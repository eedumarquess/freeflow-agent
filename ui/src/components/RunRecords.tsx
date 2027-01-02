import type { RunData } from "../types";

/** What was decided and what was executed, side by side. */
export function RunRecords({ run }: { run: RunData }): JSX.Element {
  return (
    <div className="card-row">
      <section className="card">
        <h3>Approvals</h3>
        <table>
          <thead>
            <tr>
              <th>Gate</th>
              <th>Status</th>
              <th>Approver</th>
            </tr>
          </thead>
          <tbody>
            {(run.approvals ?? []).map((approval, idx) => (
              <tr key={`${approval.approved_at}-${idx}`}>
                <td>{approval.gate}</td>
                <td>{approval.approved === false ? "rejected" : "approved"}</td>
                <td>{approval.approver}</td>
              </tr>
            ))}
            {!run.approvals?.length && (
              <tr>
                <td colSpan={3}>No approval records.</td>
              </tr>
            )}
          </tbody>
        </table>
      </section>

      <section className="card">
        <h3>Commands</h3>
        <ul className="command-list">
          {(run.commands ?? []).map((cmd, idx) => {
            const cmdStr = Array.isArray(cmd.command) ? cmd.command.join(" ") : (cmd.command ?? "(unknown)");
            return (
              <li key={idx}>
                <code className="command-block">
                  exit={cmd.exit_code ?? "-"} — {cmdStr}
                </code>
              </li>
            );
          })}
          {!run.commands?.length && <li>No command execution records.</li>}
        </ul>
      </section>
    </div>
  );
}
