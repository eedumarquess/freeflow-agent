import { useEffect, useState } from "react";

import { getChangeRequest, saveChangeRequest } from "../lib/api";
import { projectArgs } from "../lib/project";
import type { ChangeRequestFields } from "../types";

interface Form {
  fields: ChangeRequestFields;
  /** What the server has. */
  saved: ChangeRequestFields;
}

function differs({ fields, saved }: Form): boolean {
  return (Object.keys(fields) as (keyof ChangeRequestFields)[]).some((name) => fields[name] !== saved[name]);
}

const untouched = (fields: ChangeRequestFields): Form => ({ fields, saved: fields });

/**
 * The editable plan of a run, there while the plan gate is. `fields` is null when there is no form to
 * show. While work goes on nothing is read (the file may be half written) and the form stays.
 */
export function usePlanForm(runId: string, project: string | null, atPlanGate: boolean, running: boolean) {
  const [form, setForm] = useState<Form | null>(null);

  useEffect(() => {
    if (!atPlanGate) {
      setForm(null);
      return;
    }
    if (running) {
      return;
    }
    let alive = true;
    const load = async () => {
      try {
        const loaded = await getChangeRequest(runId, ...projectArgs(project));
        if (alive && loaded) {
          // Unsaved typing is never overwritten.
          setForm((current) =>
            current && differs(current) ? { fields: current.fields, saved: loaded } : untouched(loaded),
          );
        }
      } catch {
        // Without the fields, the plan is still read in the change-request.md tab.
      }
    };
    void load();
    return () => {
      alive = false;
    };
  }, [runId, project, atPlanGate, running]);

  const setFields = (fields: ChangeRequestFields) => setForm((current) => current && { ...current, fields });

  const save = async (): Promise<void> => {
    if (form) {
      setForm(untouched(await saveChangeRequest(runId, form.fields, ...projectArgs(project))));
    }
  };

  return { fields: form?.fields ?? null, setFields, dirty: !!form && differs(form), save };
}
