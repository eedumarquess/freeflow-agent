// Portuguese names of the workflow steps and messages for what the API identifies by `code`.

const ETAPAS: Record<string, string> = {
  LOAD_CONTEXT: "Carregando o contexto",
  PLAN: "Planejando",
  PROPOSE_CHANGES: "Propondo as mudanças",
  AWAIT_APPROVAL: "Aguardando aprovação",
  APPLY_CHANGES: "Aplicando as mudanças",
  RUN_TESTS: "Rodando os testes",
  DIAGNOSE: "Diagnosticando a falha",
  FIX_LOOP: "Corrigindo",
  QUALITY_CHECKS: "Verificando a qualidade",
  REGRESSION_RISK: "Avaliando o risco de regressão",
  REVIEW: "Revisando",
  FINALIZE: "Finalizando",
};

export function nomeDaEtapa(node: string | null): string {
  return node ? (ETAPAS[node] ?? node) : "Começando…";
}

const POR_CODIGO: Record<string, string> = {
  not_configured: "O projeto ainda não foi preparado. Abra a configuração.",
  ai_disabled: "A IA está desligada neste projeto. Ligue-a na configuração.",
  no_commits: "O repositório ainda não tem commit. Faça o primeiro commit.",
  detached_head: "O repositório não está em nenhum branch (HEAD solto). Troque para um branch.",
  on_agent_branch: "O repositório está no branch de uma execução. Volte para o seu branch de trabalho.",
  dirty: "Há mudanças sem commit. Faça o commit ou desfaça antes de criar a execução.",
  unknown_project: "Projeto não encontrado.",
  invalid_config: "O featureflow.yaml deste projeto é inválido.",
  already_configured: "O projeto já tem um featureflow.yaml. Recarregue a página.",
  config_not_editable:
    "Não foi possível alterar a seção llm do featureflow.yaml com segurança. Edite o arquivo à mão.",
  wrong_status: "A execução não está mais nesta etapa. Recarregue a página.",
  invalid_change_request: "O plano não foi salvo. Corrija:",
};

export interface Problema {
  code?: string;
  message: string;
  fields?: string[];
  files?: string[];
  problems?: string[];
  /** Who is working, in job_running. */
  run_id?: string;
  project?: string | null;
}

/** An unknown code keeps the original message. */
export function textoDoProblema({ code, message, fields, run_id, project }: Problema): string {
  if (code === "job_running" && run_id) {
    const onde = project ? ` do projeto ${project}` : "";
    return `Há um trabalho em andamento na execução ${run_id}${onde}. Espere terminar.`;
  }
  if (code === "provider_settings_conflict" && fields) {
    return `Para trocar de provedor, apague antes estes campos da seção llm do featureflow.yaml: ${fields.join(", ")}.`;
  }
  if (code === "missing_api_key") {
    // The API names the environment variable only inside the message.
    const variavel = /set (.+) in the environment/.exec(message)?.[1];
    if (variavel) {
      return `Falta a chave de API: defina ${variavel.replace(" or ", " ou ")} no ambiente e reinicie o Freeflow.`;
    }
  }
  return (code && POR_CODIGO[code]) || message;
}
