import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { listProjects } from "../lib/api";
import { projectQuery } from "../lib/project";
import { textoDoProblema } from "../lib/textos";
import type { Project } from "../types";

export function ProjectsPage(): JSX.Element {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [search, setSearch] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    listProjects()
      .then((data) => {
        if (alive) {
          setProjects(data);
        }
      })
      .catch((err: Error) => {
        if (alive) {
          setError(textoDoProblema(err));
        }
      });
    return () => {
      alive = false;
    };
  }, []);

  const filtered = (projects ?? []).filter((project) => project.name.toLowerCase().includes(search.toLowerCase()));

  return (
    <main className="page">
      <header>
        <h1>Projetos</h1>
        <p>Escolha o repositório em que o Freeflow vai trabalhar.</p>
      </header>

      <section className="card">
        <label htmlFor="search-project">Buscar projeto</label>
        <input
          id="search-project"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="Nome do projeto"
        />
      </section>

      {error && <p className="error">{error}</p>}
      {!projects && !error && <p>Carregando projetos…</p>}

      {projects && (
        <section className="card">
          <ul className="project-list">
            {filtered.map((project) => (
              <li key={project.id} aria-disabled={project.has_python ? undefined : true}>
                {project.has_python ? (
                  <Link to={`${project.configured ? "/runs" : "/config"}${projectQuery(project.id)}`}>
                    {project.name}
                  </Link>
                ) : (
                  <span>{project.name}</span>
                )}
                <span className="muted">{project.id}</span>
                {!project.has_python && <span className="muted">sem código Python</span>}
              </li>
            ))}
          </ul>
          {!filtered.length && <p>Nenhum projeto encontrado.</p>}
        </section>
      )}
    </main>
  );
}
