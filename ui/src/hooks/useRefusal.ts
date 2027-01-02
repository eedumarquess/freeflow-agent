import { useEffect, useState } from "react";

import type { Problema } from "../lib/textos";

/** The refusal shown on the screen. "Wait for the work to end" goes away when the work does. */
export function useRefusal(running: boolean) {
  const [problem, setProblem] = useState<Problema | null>(null);

  useEffect(() => {
    if (!running) {
      setProblem((current) => (current?.code === "job_running" ? null : current));
    }
  }, [running]);

  return [problem, setProblem] as const;
}
