import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { getProjectStatus, initProject, listOllamaModels, saveLlmSettings } from "../lib/api";
import { projectName, projectQuery } from "../lib/project";
import { textoDoProblema } from "../lib/textos";
import type { OllamaModels, ProjectStatus } from "../types";

const PROVIDERS = ["ollama", "openai", "anthropic", "gemini", "opencode"];

export function ConfigPage(): JSX.Element {
  const [searchParams] = useSearchParams();
  const project = searchParams.get("projeto") ?? "";
  const [status, setStatus] = useState<ProjectStatus | null>(null);
  const [loadError, setLoadError] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [provider, setProvider] = useState("ollama");
  const [model, setModel] = useState("");
  const [ollama, setOllama] = useState<OllamaModels | null>(null);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  const apply = useCallback((data: ProjectStatus) => {
    setStatus(data);
    if (data.llm) {
      setEnabled(data.llm.enabled);
      setProvider(data.llm.provider);
      setModel(data.llm.model);
    }
  }, []);

  useEffect(() => {
    let alive = true;
    getProjectStatus(project)
      .then((data) => {
        if (alive) {
          apply(data);
        }
      })
      .catch((err: Error) => {
        if (alive) {
          setLoadError(textoDoProblema(err));
        }
      });
    return () => {
      alive = false;
    };
  }, [apply, project]);

  useEffect(() => {
    if (provider !== "ollama") {
      return;
    }
    let alive = true;
    listOllamaModels()
      .then((data) => {
        if (alive) {
          setOllama(data);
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
  }, [provider]);

  const clearFeedback = () => {
    setMessage("");
    setError("");
  };

  const chooseProvider = (next: string) => {
    clearFeedback();
    setProvider(next);
    // A model belongs to its provider.
    setModel(status?.llm?.provider === next ? status.llm.model : "");
  };

  const chooseModel = (next: string) => {
    clearFeedback();
    setModel(next);
  };

  const prepared = !!status?.llm;

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    clearFeedback();
    setSaving(true);
    const choice = { provider, model: model.trim() };
    const request = prepared ? saveLlmSettings(project, { enabled, ...choice }) : initProject(project, choice);
    request
      .then((data) => {
        apply(data);
        setMessage(prepared ? "Configuração salva." : "Projeto preparado.");
      })
      .catch((err: Error) => setError(textoDoProblema(err)))
      .finally(() => setSaving(false));
  };

  const installed = ollama?.models ?? [];
  // The configured model stays selectable even when Ollama no longer lists it.
  const options = model && !installed.includes(model) ? [model, ...installed] : installed;

  return (
    <main className="page">
      <header>
        <nav className="links">
          <Link to="/">Projetos</Link>
          <Link to={`/runs${projectQuery(project)}`}>Ver execuções</Link>
        </nav>
        <h1>Configuração de {projectName(project)}</h1>
      </header>

      {loadError && <p className="error">{loadError}</p>}
      {!status && !loadError && <p>Carregando projeto…</p>}

      {status && (
        <form className="card form" onSubmit={handleSubmit}>
          <h2>{prepared ? "IA do projeto" : "Preparar o projeto"}</h2>
          {!prepared && <p>Escolha o provedor e o modelo de IA antes de continuar.</p>}

          {prepared && (
            <label className="checkbox">
              <input
                type="checkbox"
                checked={enabled}
                disabled={saving}
                onChange={(event) => {
                  clearFeedback();
                  setEnabled(event.target.checked);
                }}
              />
              IA ligada
            </label>
          )}

          <div>
            <label htmlFor="llm-provider">Provedor</label>
            <select
              id="llm-provider"
              value={provider}
              disabled={saving}
              onChange={(event) => chooseProvider(event.target.value)}
            >
              {PROVIDERS.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="llm-model">Modelo</label>
            {provider === "ollama" ? (
              <select id="llm-model" value={model} disabled={saving} onChange={(event) => chooseModel(event.target.value)}>
                <option value="">Escolha um modelo</option>
                {options.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            ) : (
              <input id="llm-model" value={model} disabled={saving} onChange={(event) => chooseModel(event.target.value)} />
            )}
          </div>

          {provider === "ollama" && ollama && !ollama.running && (
            <p className="error">O Ollama não está respondendo em localhost:11434.</p>
          )}
          {provider === "ollama" && ollama?.running && !ollama.models.length && (
            <p className="error">Nenhum modelo instalado no Ollama.</p>
          )}
          {provider !== "ollama" && (
            <p className="warning">
              {`O pedido e trechos do código deste projeto serão enviados para ${provider}. Para código de trabalho ou de cliente, use só modelos que não treinam com os dados.`}
            </p>
          )}
          {provider === "opencode" && (
            <p className="warning">Os modelos grátis do opencode hoje recusam as chamadas do Freeflow.</p>
          )}

          {error && <p className="error">{error}</p>}
          {message && <p className="success">{message}</p>}

          <div>
            <button type="submit" className="btn-primary" disabled={saving || !model.trim()}>
              {prepared ? "Salvar" : "Preparar projeto"}
            </button>
          </div>
        </form>
      )}
    </main>
  );
}
