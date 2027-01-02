import { useEffect, useState } from "react";

import { nomeDaEtapa } from "../lib/textos";
import type { Activity } from "../types";

/** Minutes and seconds since `iso`, counting while on screen. */
function useElapsed(iso: string | null): string | null {
  const [now, setNow] = useState(Date.now);

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  if (!iso) {
    return null;
  }
  const seconds = Math.max(0, Math.floor((now - Date.parse(iso)) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export function ActivityBox({ activity }: { activity: Activity }): JSX.Element {
  const elapsed = useElapsed(activity.started_at ?? activity.node_started_at);

  return (
    <section className="card" aria-label="Em andamento">
      <h3>Em andamento</h3>
      <p>
        <strong>{nomeDaEtapa(activity.node)}</strong>
      </p>
      {elapsed && <p className="muted">Tempo decorrido: {elapsed}</p>}
    </section>
  );
}
