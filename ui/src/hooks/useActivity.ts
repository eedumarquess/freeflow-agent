import { useCallback, useEffect, useState } from "react";

import { getActivity } from "../lib/api";
import { projectArgs } from "../lib/project";
import type { Activity } from "../types";

const POLL_MS = 1500;

/**
 * The background work of a run. `check` asks once; while there is work, and once `ready`, only the
 * activity is asked again, every 1.5 s, and `onFinished` is called when it ends, until it answers true.
 */
export function useActivity(runId: string, project: string | null, ready: boolean, onFinished: () => Promise<boolean>) {
  const [activity, setActivity] = useState<Activity | null>(null);
  const [following, setFollowing] = useState(false);

  const ask = useCallback(async (): Promise<Activity | null | "failed"> => {
    try {
      return (await getActivity(runId, ...projectArgs(project))) ?? null;
    } catch {
      return "failed";
    }
  }, [runId, project]);

  const check = useCallback(async (): Promise<Activity | null> => {
    const answer = await ask();
    if (answer === "failed") {
      // There may be work going on: keep asking until an answer comes.
      setFollowing(true);
      return null;
    }
    setActivity(answer);
    setFollowing(!!answer?.running);
    return answer;
  }, [ask]);

  useEffect(() => {
    if (!following || !ready) {
      return;
    }
    let alive = true;
    // The next request is only scheduled after the answer, so they never overlap.
    const poll = async () => {
      const answer = await ask();
      if (!alive) {
        return;
      }
      if (answer !== "failed" && !answer?.running) {
        // Still running on screen until the run is read again, so the old run offers no action.
        const read = await onFinished();
        if (!alive) {
          return;
        }
        if (read) {
          setActivity(answer);
          setFollowing(false);
          return;
        }
      } else if (answer !== "failed") {
        setActivity(answer);
      }
      timer = window.setTimeout(poll, POLL_MS);
    };
    let timer = window.setTimeout(poll, POLL_MS);
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [following, ready, ask, onFinished]);

  return { activity, check };
}
