import { Fragment } from "react";
import { Navigate, Route, Routes, useParams, useSearchParams } from "react-router-dom";

import { ConfigPage } from "./routes/ConfigPage";
import { DashboardPage } from "./routes/DashboardPage";
import { ProjectsPage } from "./routes/ProjectsPage";
import { RunDetailPage } from "./routes/RunDetailPage";

/** Screens of one project: without it, back to the list. Changing it starts the screen over. */
function RequireProject({ children }: { children: JSX.Element }): JSX.Element {
  const [params] = useSearchParams();
  const project = params.get("projeto");
  return project ? <Fragment key={project}>{children}</Fragment> : <Navigate to="/" replace />;
}

/** Another run or project starts the screen over: nothing of the previous one, not even a late answer. */
function RunRoute(): JSX.Element {
  const { runId } = useParams();
  const [params] = useSearchParams();
  return <RunDetailPage key={`${params.get("projeto")}/${runId}`} />;
}

export function App(): JSX.Element {
  return (
    <Routes>
      <Route path="/" element={<ProjectsPage />} />
      <Route
        path="/config"
        element={
          <RequireProject>
            <ConfigPage />
          </RequireProject>
        }
      />
      <Route
        path="/runs"
        element={
          <RequireProject>
            <DashboardPage />
          </RequireProject>
        }
      />
      <Route path="/runs/:runId" element={<RunRoute />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
