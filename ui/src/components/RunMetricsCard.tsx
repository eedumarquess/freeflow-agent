import type { RunMetrics } from "../types";

function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) {
    return "-";
  }
  return `${seconds.toFixed(2)}s`;
}

export function RunMetricsCard({ metrics }: { metrics: RunMetrics | null }): JSX.Element {
  return (
    <section className="card">
      <h3>Metrics</h3>
      <p>Total duration: {formatDuration(metrics?.summary.total_duration_sec)}</p>
      <p>Loop iterations: {metrics?.summary.loop_iters ?? "-"}</p>
      <p>Test failures: {metrics?.summary.test_failures ?? "-"}</p>
      <p>Run failed: {metrics?.summary.run_failed ?? "-"}</p>
      <p>Total failures: {metrics?.summary.total_failures ?? "-"}</p>
      <table>
        <thead>
          <tr>
            <th>Node</th>
            <th>Count</th>
            <th>Total duration</th>
            <th>Avg duration</th>
          </tr>
        </thead>
        <tbody>
          {(metrics?.nodes ?? []).map((node) => (
            <tr key={node.node}>
              <td>{node.node}</td>
              <td>{node.count}</td>
              <td>{formatDuration(node.total_duration_sec)}</td>
              <td>{formatDuration(node.avg_duration_sec)}</td>
            </tr>
          ))}
          {!metrics?.nodes?.length && (
            <tr>
              <td colSpan={4}>No telemetry records.</td>
            </tr>
          )}
        </tbody>
      </table>
    </section>
  );
}
