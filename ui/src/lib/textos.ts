// Portuguese messages for what the API identifies by `code`.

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
};

export interface Problema {
  code?: string;
  message: string;
  fields?: string[];
  files?: string[];
}

/** An unknown code keeps the original message. */
export function textoDoProblema({ code, message, fields }: Problema): string {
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
