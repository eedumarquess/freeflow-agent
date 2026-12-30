# Plano: usar o Freeflow pela tela, sem copiar comandos

Para o agente que vai executar. Escrito em 2026-12-25 sobre a `main` em `ceafadb`; os números de
linha são desse commit. Tudo na seção 1 foi respondido pelo Eduardo. As escolhas técnicas da
seção 4 são de quem planejou.

**Resultado esperado:** o Eduardo roda `npm run dev`, abre `http://localhost:5173` e faz tudo pela
tela: escolhe o projeto, configura a IA, cria a execução, edita o plano, aprova, acompanha e guarda
ou descarta o resultado.

## 0. Regras de trabalho

1. Leia `AGENTS.md` (repo), `C:\Users\eduar\Programacao\docs\agents\coordenacao.md` e registre-se em
   `C:\Users\eduar\Programacao\QUADRO.md` antes da primeira edição.
2. TDD é obrigatório: siga `.agents/skills/tdd-feature-guard/SKILL.md` (RED, GREEN, REFACTOR) e
   registre a evidência em `outputs/runs/<id-da-fase>/` (pasta ignorada pelo git).
3. O `AGENTS.md` limita as mudanças a `featureflow/`, `cli/`, `web/`, `tests/` e `outputs/`. Este
   trabalho também precisa de `ui/`, `scripts/` (nova), `package.json`, `.github/workflows/ci.yml`,
   `README.md` e `docs/`.
4. **Uma fase = um branch = um PR para a `main`, sem merge.** Pare ao abrir o PR. Só comece a fase
   seguinte depois que o Eduardo fizer o merge, a partir da `main` atualizada.
5. Há mudanças pendentes que não são deste trabalho: `AGENTS.md` (modificado) e `CLAUDE.md` (novo).
   Não commite nem reverta. Use `git add <arquivos>`, nunca `git add -A`.
6. `docs/manual_de_usuario.md` está sem commit de propósito: só entra na fase 5. Este plano entra no
   commit da fase 1.
7. Os testes de API e de git usam repositórios temporários (`tmp_path`). Nunca rode uma execução em
   um projeto real do Eduardo. Para teste manual, crie o projeto de exemplo da parte 1 do manual.
8. Código, nomes e mensagens do backend em inglês, como hoje. Textos da tela em português.
9. Se algo daqui não bater com o código, ou aparecer uma decisão de produto não coberta, **pare e
   pergunte ao Eduardo**. Não acrescente funcionalidades.

## 1. Decisões do Eduardo

| Assunto | Decisão |
|---|---|
| Como abrir | Um comando: `npm run dev`. Sem `iniciar.cmd`, sem janela própria |
| O que o comando liga | API, interface e Ollama. **Não** abre o navegador |
| Ollama | Se já estiver rodando, aproveita e não o encerra no fim |
| Escolha do projeto | Lista dos repositórios git dentro de `C:\Users\eduar\Programacao`. Sem campo de caminho |
| Projeto com mudanças sem commit | Bloqueia a criação da execução e mostra os arquivos |
| IA ao preparar um projeto | O Eduardo escolhe provedor e modelo na tela, antes de continuar |
| Configuração da IA | Ligar/desligar, provedor e modelo, por projeto. Chaves de API ficam fora da tela |
| Sem IA | A tela não oferece envio de patch. Isso continua só no terminal |
| Ambiente do projeto | Se houver `.venv` ou `venv` na **raiz**, os testes usam o Python dela, e a tela mostra qual |
| Edição do plano | Formulário: Objetivo, Escopo, Fora do escopo, Critérios de pronto, Riscos |
| Aprovar | Aprovar já continua até a próxima aprovação. As três aprovações continuam obrigatórias |
| Botão "Continuar" | Só aparece se a execução foi interrompida |
| Progresso | Mostra a etapa atual e sobrevive a recarregar a página |
| Guardar | Dois botões: "Guardar no branch" e "Guardar e juntar na `<branch de origem>`" |
| Idioma | Tela toda em português, e o plano escrito pela IA também |
| Bug do `cli.main test` | Corrigir |
| Entrega | Um PR por fase, sem merge |
| Manual | Reescrever para a tela na última fase; o uso pelo terminal fica no README |

**Fora do escopo:** abrir o navegador, aplicativo de desktop, enviar ou capturar patch pela tela,
cancelar uma etapa em andamento, várias execuções ao mesmo tempo, ambiente em subpasta (caso do
`ai-content-engine`), editar comandos permitidos ou chaves pela tela, configurar o GitHub pela tela.

## 2. O que foi verificado no código

Confirmado lendo ou executando. Não precisa ser redescoberto.

1. **A API aceita qualquer site.** `web/api.py:39` usa `allow_origins=["*"]`. Um `POST` com
   `Origin: https://evil.example` em `/approve` e em `/next` devolveu 200. Restringir só o CORS não
   basta: `/next` e `/pr` não têm corpo, então o navegador os envia sem consulta prévia (preflight).
2. **Ler `run.json` durante a escrita quebra a escrita no Windows.** `_atomic_write_json`
   (`featureflow/storage.py`) usa `Path.replace`. Com um leitor em laço contínuo, 955 de 978 escritas
   deram `PermissionError`, e a leitura também falhou 37 vezes. Consultar `run.json` durante uma
   execução pode derrubá-la.
3. **Pela API, o nó `FINALIZE` nunca roda.** Aprovar `final` grava `FINALIZED`, e `/next` recusa esse
   status com 409. O `pr-comment.md` fica com o modelo vazio, e ele é o corpo do PR. No terminal o
   `next` roda o nó.
4. **Editar `change-request.md` no disco não chega à IA.** Quem gera o código lê
   `plan.change_request_md` do `run.json`. É preciso atualizar os dois.
5. **`ContextVar` serve para escolher o projeto por requisição, com um cuidado.** Definida numa
   dependência `async def`, chega ao endpoint síncrono; definida numa dependência `def`, **não**
   chega (veio `None`). Vinte requisições e vinte threads simultâneas com LangGraph ficaram isoladas.
6. `_repo_override` (`featureflow/config.py`) e `_RUN_LOGGING` (`featureflow/fs_ops.py`) são globais
   do processo: hoje dois projetos ao mesmo tempo se misturariam.
7. `APPLY_CHANGES` cria e ativa `agent/<run_id>` mesmo sem patch, a partir do branch atual.
8. O Freeflow não faz commit. Só `publish_pull_request` faz, e ele exige que o repositório esteja no
   branch da execução.
9. `python -m cli.main test` chama `pytest` pelo PATH. Sem ele, dá `FileNotFoundError`, e a execução
   fica em `TESTS_RUNNING`. `npm run dev:api` tem o mesmo problema com `uvicorn`.
10. `web/api.py` é testado com `TestClient(app)`, cujo `Host` é `testserver`.
11. Chamadas ao `qwen2.5:7b` levaram de 20 segundos a alguns minutos nesta máquina.
12. Os modelos grátis do OpenCode recusam as chamadas do Freeflow (ver README).
13. A suíte Python leva cerca de 5 minutos (643 passando, 2 pulados). A da interface passa (16).
14. **`npm run build` já falha na `main`**, no `tsc -b`, por causa de `ui/tsconfig.node.json` e
    `ui/vite.config.ts`. O CI não roda o build, por isso não apareceu. A correção da fase 1 foi testada
    numa cópia e funcionou.

## 3. Contrato da API

As chamadas de hoje, **sem** `project` e **sem** `background`, continuam com o mesmo comportamento.
Os testes atuais de API têm de passar sem alteração.

- `project` (query, opcional em todas as rotas): id do projeto, que é o caminho relativo à pasta de
  projetos com `/`, por exemplo `01-projetos-pessoais/reserva-api`. O servidor **procura o id na
  lista descoberta**; nunca monta um caminho com ele. Id desconhecido: 404 `unknown_project`.
- `background=true` (query): a rota faz a parte rápida, inicia o trabalho e responde 202.

Erros novos: `{"detail": "<mensagem em inglês>", "code": "<código>", ...extras}`. `detail` continua
sendo texto, porque a interface atual depende disso.

| Rota | Fase | O que faz |
|---|---|---|
| `GET /projects` | 2 | `[{id, name, has_python, configured}]`, ordenado por id |
| `GET /projects/status?project=` | 2 | `{id, branch, write_roots, test_command, llm, github_enabled, blockers}` |
| `POST /projects/init?project=` | 2 | Corpo `{provider, model}`. Prepara o projeto e devolve o status |
| `PUT /projects/llm?project=` | 2 | Corpo `{enabled, provider, model}`. Devolve o status |
| `GET /ollama/models` | 2 | `{running, models: [nome]}` |
| `POST /runs?project=&background=true` | 2 e 3 | Cria a execução, com os bloqueios da tabela abaixo |
| `GET /runs/{id}/activity` | 3 | `{running, node, node_started_at, started_at, error}`, só da memória |
| `POST /runs/{id}/approve?background=true` | 3 | Aprova e já continua. Recusar continua síncrono |
| `POST /runs/{id}/next?background=true` | 3 | Retoma uma execução interrompida |
| `GET` e `PUT /runs/{id}/change-request` | 3 | Campos do formulário |
| `POST /runs/{id}/save?project=` | 4 | Corpo `{merge: bool}` |
| `POST /runs/{id}/discard?project=` | 4 | Descarta |

Bloqueios ao criar (`blockers`: lista de `{code, message, files?}`; no `POST /runs`, 409 com o
primeiro deles). Valem **só** quando `project` é enviado:

| `code` | Quando |
|---|---|
| `not_configured` | Não há `featureflow.yaml` |
| `ai_disabled` | `llm.enabled` ou `llm.generate_patch` não é verdadeiro |
| `no_commits` | O repositório não tem commit |
| `detached_head` | Não há branch ativo |
| `on_agent_branch` | O branch ativo começa com `agent/` |
| `dirty` | `git status --porcelain --untracked-files=all` não está vazio (`files` lista os caminhos) |
| `open_run` (fase 4) | Há uma execução em aberto (seção 4.6) |

Outros 409: `job_running`, `wrong_status`, `wrong_branch`, `already_configured`, `not_saveable`, `files_changed_since`,
`provider_settings_conflict`, `missing_api_key`. Origem não permitida: 403 `forbidden_origin`.

## 4. Desenho técnico

### 4.1 Projeto por requisição

Em `featureflow/config.py`, troque a global `_repo_override` por
`ContextVar[str | None]("repo_override", default=None)`. `set_repo_override` mantém a assinatura
(define e devolve o anterior), então `cli/main.py:85-86` não muda. `get_target_repo` lê a variável.

Em `web/api.py`, uma dependência global **`async def`** (fato 5) chama `set_repo_override` quando
`project` vem na query. Não restaure com `token` no fim: cada requisição já tem o próprio contexto.

### 4.2 Trabalho em segundo plano

Novo `web/jobs.py`, com uma classe `JobRunner` e **um trabalho por vez no servidor inteiro**. Isso
evita disputa pela GPU e por `_RUN_LOGGING`.

```python
def start(self, root: Path, run_id: str, prepare: Callable[[], T],
          work: Callable[[Callable[[str], None]], None]) -> T
```

1. Sob um lock, reserva a vaga. Ocupada: levanta `JobRunning` (409, com `project` e `run_id` de quem
   está rodando).
2. Executa `prepare()` na própria requisição (criar a execução ou aprovar o gate). Se falhar, libera a
   vaga e propaga o erro. **A reserva vem antes da aprovação**, para nunca aprovar sem continuar.
3. Roda `work(on_node)` em `Thread(daemon=True)` dentro de `contextvars.copy_context().run`, para a
   thread enxergar o projeto certo.
4. No fim, libera a vaga. Se houve exceção, guarda a mensagem para `/activity`. A vaga é liberada
   sempre (`finally`).

Para saber a etapa: `NodeContext` ganha `on_node: Callable[[str], None] | None = None`;
`advance_until_pause_or_end` ganha o parâmetro `on_node=None` e o repassa; `_wrapped`, em
`_instrument_node_handler` (`nodes.py:1068`), o chama antes do `handler`. Erro em `on_node` não pode
derrubar a execução.

A tela consulta **`/activity`** a cada 1,5 s, nunca `/runs/{id}`, e recarrega a execução uma vez
quando `running` vira falso (fato 2).

Se o servidor cair no meio, a atividade some, mas o status fica no `run.json`. A tela trata
"sem gate pendente, sem atividade e status diferente de `FINALIZED`/`FAILED`" como **interrompida** e
mostra "Continuar". O roteador já retoma pelo status.

Mudar arquivos do projeto (`init`, `llm`, `change-request`, `save`, `discard`, `pr`, recusar) devolve
409 `job_running` se o trabalho em andamento for do mesmo projeto.

### 4.3 Escrita de `run.json`

Em `featureflow/storage.py`, `_atomic_write_json` e `read_run` repetem em caso de `PermissionError`:
até 20 tentativas, 25 ms entre elas; depois disso, o erro original sobe. Nenhuma outra exceção é
repetida.

### 4.4 Configuração da IA

Novo `featureflow/llm_settings.py`. Altera **só** a seção `llm` do `featureflow.yaml`:

1. Lê o texto e localiza de `^llm:` até a próxima linha que não esteja vazia nem comece com espaço.
   Sem seção, acrescenta no fim.
2. Parte do dicionário atual, muda `enabled`, `provider` e `model`, e regrava só esse trecho com
   `yaml.safe_dump`. Ao ligar, grava também `generate_patch: true`. Com `ollama` e sem
   `timeout_seconds`, grava `180` (o padrão de 30 s é curto para carregar o modelo).
3. Antes de gravar, relê o resultado e confere que todas as outras seções ficaram iguais. Se não,
   erro, sem gravar. Grava por arquivo temporário e `replace`.

Regras:

- Provedores: os de `SUPPORTED_LLM_PROVIDERS`. Modelo obrigatório.
- A resposta nunca contém a chave: só `has_api_key` (arquivo ou variável de ambiente).
- Ligar `openai`, `anthropic` ou `gemini` sem chave: 409 `missing_api_key`, com o nome da variável.
- Trocar de provedor com `api_key`, `base_url`, `cheap_model` ou `premium_model` preenchidos: 409
  `provider_settings_conflict`, com os nomes dos campos (nunca os valores). Sem isso, a chave de um
  provedor seria enviada a outro.

Na tela: para `ollama`, uma lista com os modelos de `GET /ollama/models` (o servidor consulta
`http://localhost:11434/api/tags`, endereço fixo, limite de 2 s); para os demais, campo de texto. Com
provedor diferente de `ollama`, mostre: "O pedido e trechos do código deste projeto serão enviados
para <provedor>. Para código de trabalho ou de cliente, use só modelos que não treinam com os dados."
Com `opencode`, avise também que os modelos grátis hoje recusam as chamadas.

### 4.5 Lista e preparação de projetos

Novo `featureflow/projects.py`:

- Pasta de projetos: `FEATUREFLOW_PROJECTS_DIR` ou, por padrão, `get_tool_root().parents[1]`, que é
  `C:\Users\eduar\Programacao`.
- Busca com `os.walk`, sem seguir links, até 5 níveis. Ignora pastas ocultas e as de `IGNORED_DIRS`
  (`featureflow/test_selection.py`). Projeto é a pasta com `.git` (pasta ou arquivo); não entra nele.
- `has_python`: `git ls-files "*.py"` devolve algo. Sem Python, o projeto aparece desabilitado, com
  "sem código Python". Hoje são 16 repositórios, 9 com Python.

Preparar (`POST /projects/init`): valida provedor e modelo, chama `init_target_repo` e grava a IA
(4.4). Um `featureflow.yaml` existente nunca é sobrescrito (409 `already_configured`).

Ambiente: em `featureflow/repo_init.py`, procure na raiz `.venv` e depois `venv`, com
`pyvenv.cfg` e `Scripts/python.exe` (Windows) ou `bin/python`. Achando, `tests.command` vira
`[<caminho completo>, "-m", "pytest", "-q"]`, e o mesmo comando entra em `security.allowed_commands`
e em `security.allowed_command_prefixes`. Se não houver `pytest` no `site-packages` desse ambiente, o
status traz `test_env_warning: "pytest_missing"`. Isso também vale para `cli.main --repo ... init`.

### 4.6 Guardar e descartar

Novo `featureflow/delivery.py`. Comandos git em argv fixo, sem shell, registrados no `run.json` como
em `featureflow/github_pr.py` (reutilize `_Session`).

Ao criar com `project`, grave no `run.json` `start_point: {branch, commit}`. Execução sem esse campo
(criada no terminal) não pode ser guardada nem descartada pela tela, e não conta como aberta.

**Em aberto:** tem `start_point`, não tem `delivery`, e (status diferente de `FINALIZED`/`FAILED`
**ou** `edits.branch_name` preenchido).

Para não apagar trabalho do Eduardo, `EditsState` ganha `applied_hashes: dict[str, str]`: o SHA-256 de
cada arquivo aplicado (`""` se foi apagado), atualizado em `apply_changes_node` logo após
`apply_patch`. Arquivo aplicado sem hash registrado conta como diferente.

**Guardar** exige `FINALIZED`, `applied_files` não vazio, sem `delivery`, e o repositório em
`agent/<run_id>`. Senão, 409 `not_saveable`.

1. Commit só de `applied_files`, com a mensagem de hoje. Extraia de `publish_pull_request` as linhas
   de `git add`, `git diff --cached` e `git commit` para uma função usada pelos dois. Nada a commitar
   não é erro (o `auto_pr` pode já ter commitado).
2. `git switch <start_point.branch>`.
3. Com `merge: true`: `git merge --no-edit agent/<run_id>`. Se falhar, `git merge --abort`; o commit
   continua no branch, e a resposta traz `merge_error`.
4. Grava `delivery: {action: "saved" | "merged", branch, commit, base, at, merge_error?}`.

Se o passo 1 falhar (por exemplo, um hook do projeto), nada é gravado e o erro aparece na tela. Se o
passo 2 falhar, grava `saved` com `switch_error`: o trabalho já está no commit.

**Descartar** aceita qualquer execução com `start_point`, sem `delivery` e sem trabalho em andamento.
Se `edits.branch_name` está vazio, nada foi aplicado: pule para o passo 4, sem tocar no git. Se está
preenchido, o repositório precisa estar nesse branch; senão, 409 `wrong_branch`, sem mudar nada.

1. Compara `applied_hashes` com os arquivos. Diferente: 409 `files_changed_since` com a lista, e nada é
   tocado.
2. Para cada arquivo de `applied_files`, com o caminho validado contra as pastas permitidas: se existia
   em `start_point.commit`, `git restore --source=<commit> --staged --worktree -- <arquivo>`; se não,
   tira do índice e apaga.
3. `git switch <start_point.branch>` e `git branch -d agent/<run_id>`. Use `-d`, nunca `-D`: se houver
   commit no branch, ele fica.
4. Status ativo vira `FAILED`, com `failure_reason: "Discarded by user"`. Grava
   `delivery: {action: "discarded", at}`. Se `git status` não ficar limpo (por exemplo, um patch que
   falhou no meio), inclua `leftover_files`, e a tela mostra a lista. Não apague esses arquivos.

Nunca use `reset --hard`, `clean` ou `stash`.

**PR** com `project`: se ainda não foi guardada, guarda no branch; muda para `agent/<run_id>`, chama
`publish_pull_request` e volta ao branch de origem mesmo em caso de erro. O botão só aparece com
`github_enabled` e se a execução não foi juntada nem descartada.

### 4.7 Formulário do plano

Novo `featureflow/change_request.py`:

- `read_fields(text) -> dict`: `objective`, `scope`, `out_of_scope`, `definition_of_done`, `risks`.
  Reutilize o reconhecimento de seções de `featureflow/contracts.py`. Aqui, uma seção termina em
  **qualquer** título, para `## Likely Files` e `## Business Rules` não entrarem no campo anterior.
- `replace_fields(text, fields) -> str`: troca só essas seções e preserva as outras e a ordem. O modo
  `cheap` usa `## Likely Files`. Seção ausente vai para o fim, com o título em inglês.

`PUT` só em `WAITING_APPROVAL_PLAN` (senão, 409 `wrong_status`). Antes de gravar, confere que o contrato
é válido e que `read_fields` devolve o que foi enviado; se um campo contiver algo como `## Risks` ou
`Scope: x`, a segunda conferência falha. Nos dois casos, 422 `invalid_change_request` com os problemas,
sem gravar. Para isso, extraia de `validate_change_request` uma versão que recebe o texto. Ao gravar,
atualize o arquivo **e** `plan.change_request_md` no `run.json` (fato 4).

### 4.8 Rotas da tela

| Rota | Tela |
|---|---|
| `/` | Lista de projetos |
| `/config?projeto=<id>` | Preparar o projeto ou configurar a IA |
| `/runs?projeto=<id>` | Execuções do projeto e criação |
| `/runs/:runId?projeto=<id>` | Execução |

Sem `projeto` em `/runs` ou `/config`, volta para `/`. O projeto fica na URL para sobreviver a
recarregar. Todas as funções de `ui/src/lib/api.ts` que falam de execuções recebem o id do projeto.

## 5. Fases

Cada fase termina com: `python -m pytest -q`, `npm run test:frontend` e `npm run build` passando, a
conferência manual feita e o PR aberto com o que foi testado e o que não foi.

### Fase 1: base segura e `npm run dev`

Branch `feat/tela-1-base`.

1. **Origem.** Novo `web/security.py`, com um middleware que devolve 403 `forbidden_origin` para
   métodos diferentes de `GET`, `HEAD` e `OPTIONS` cujo `Origin` exista e não seja
   `http://localhost:5173` nem `http://127.0.0.1:5173`. Sem `Origin`, passa (terminal, `curl`).
   Acrescente `TrustedHostMiddleware` com `localhost`, `127.0.0.1` e `testserver` (fato 10). O CORS
   passa a aceitar só as duas origens, com `allow_credentials=False`, e é adicionado por último, para
   ficar por fora dos outros.
   - Testes: origem estranha recebe 403 em `/approve`, `/next`, `/pr` e `/runs`, **e o `run.json` não
     muda**; `Origin: null` recebe 403; as duas origens e a ausência passam; `Host: evil.example`
     recebe 400; preflight da interface funciona.
2. **Escrita de `run.json`** (4.3).
   - Testes: `replace` que falha duas vezes e depois funciona; falha permanente propaga; outra exceção
     não é repetida.
3. **`FINALIZE` pela API.** Em `approve_run_gate`, depois de aprovar `final`, chame
   `advance_until_pause_or_end(run_id)` e devolva a execução relida. `/next` continua recusando
   `FINALIZED`.
   - Testes: `pr-comment.md` traz a story e os arquivos; `run-report.md` tem `Final Summary`; recusar
     `final` não roda o nó; `auto_pr` publica uma vez só.
4. **Bug do `test`.** Em `cli/main.py`, `_run_tests_for_run` passa a usar o comando de
   `_full_suite_command` (`nodes.py:672`; torne-a pública) com `get_allowed_commands` e
   `get_tests_config`. Em `featureflow/shell.py`, `FileNotFoundError` vira registro com `exit_code: 127`
   e a mensagem em `stderr`.
   - Testes: usa `tests.command`; comando inexistente termina em `TESTS_FAILED`, sem traceback.
5. **`npm run dev`.** Novo `scripts/dev.mjs`, só com módulos do Node:
   1. Se faltar `ui/node_modules/vite`, avisa para rodar `npm install --prefix ui` e sai com 1.
   2. Se a porta 8000 ou 5173 estiver ocupada, diz qual e sai com 1. Não encerra o processo dos outros.
   3. Consulta `http://127.0.0.1:11434/api/version`. Se não responder, inicia `ollama serve` e espera
      até 15 s. Sem Ollama instalado, avisa e segue.
   4. Inicia `python -m uvicorn web.api:app --host 127.0.0.1 --port 8000` **sem `--reload`** (com ele,
      mudar o próprio Freeflow mataria uma execução). Espera `/openapi.json` responder, até 30 s.
   5. Inicia o Vite com `process.execPath ui/node_modules/vite/bin/vite.js --port 5173 --strictPort`,
      em `ui/`. Não chame `npm.cmd` por `spawn`: o Node o recusa sem shell.
   6. Escreve `Freeflow pronto: http://localhost:5173 (Ctrl+C encerra)`. Não abre o navegador.
   7. No `Ctrl+C`, ou se a API ou o Vite cair, encerra os processos que iniciou (no Windows,
      `taskkill /PID <pid> /T /F`). O Ollama só é encerrado se foi este comando que o iniciou.
   - Em `package.json`: `dev`; `dev:api` com `python -m uvicorn web.api:app --reload`; `test:dev` com
     `node --test scripts/dev.test.mjs`, incluído em `test`. No CI, um passo para `test:dev`.
   - Testes: porta ocupada; Ollama já ativo não é iniciado nem encerrado; Ollama ausente não impede;
     queda de um processo encerra os outros. Separe a lógica em funções que recebem `spawn` e `fetch`.

6. **Build da interface** (fato 14). Em `ui/tsconfig.node.json`, acrescente `"target": "ES2022"`,
   `"lib": ["ES2022"]`, `"skipLibCheck": true` e `"outDir": ".tsbuild"`. Em `ui/vite.config.ts`, importe
   `defineConfig` de `vitest/config`. No `.gitignore`, `*.tsbuildinfo` e `ui/.tsbuild/`. No CI, um passo
   com `npm run build` no job da interface.

**Conferência manual:** com `npm run dev` rodando, `http://localhost:5173` mostra a tela atual; `Ctrl+C` libera as portas 8000 e 5173; com o
Ollama já ligado, ele continua ligado depois; com a 8000 ocupada, a mensagem diz isso.

### Fase 2: projetos e configuração da IA

Branch `feat/tela-2-projetos`.

1. **Projeto por requisição** (4.1). Testes: `--repo` e `FEATUREFLOW_REPO` seguem iguais; duas
   requisições simultâneas com projetos diferentes não se misturam; id com `..`, caminho absoluto ou
   desconhecido recebe 404.
2. **Descoberta** (4.5). Testes: `.git` como arquivo; pasta oculta e `node_modules` ignoradas; não entra
   em repositório achado; limite de níveis; projeto sem Python.
3. **Ambiente** (4.5). Testes: `.venv` antes de `venv`; sem ambiente, o comando de hoje; ambiente em
   subpasta é ignorado; o comando gravado passa em `is_command_allowed`; aviso sem `pytest`.
4. **Configuração da IA** (4.4). Testes: comentários e outras seções intactos; seção ausente; chave
   nunca aparece na resposta; conflito ao trocar de provedor; chave ausente; `timeout_seconds` do
   Ollama.
5. **Rotas** `/projects*` e `/ollama/models`, os bloqueios (menos `open_run`) e `start_point`. Testes: um
   por bloqueio, conferindo que nenhuma pasta de execução foi criada; sem `project`, nada muda.
6. **Telas:** lista de projetos com busca por nome; configuração; `/runs` com nome do projeto, branch,
   Python dos testes e link para a configuração. Com bloqueio, o botão "Criar execução" fica
   desabilitado e a tela explica o motivo (com a lista de arquivos, no caso de `dirty`). Clicar em
   projeto não preparado abre a configuração, com o botão "Preparar projeto".

**Conferência manual** no projeto de exemplo (aponte `FEATUREFLOW_PROJECTS_DIR` para a pasta dele):
preparar com Ollama, trocar de modelo, desligar e religar a IA, criar um arquivo solto e ver o bloqueio.

### Fase 3: executar pela tela

Branch `feat/tela-3-execucao`.

1. **`JobRunner`, `on_node` e `/activity`** (4.2). Testes: vaga ocupada recusa e **não** aprova o gate;
   falha em `prepare` libera a vaga; exceção em `work` aparece em `/activity` e libera a vaga; a thread
   usa o projeto certo; `on_node` recebe as etapas na ordem; os dois grafos (LangGraph e o alternativo)
   avisam.
2. **`background=true`** em criar, aprovar e continuar. Aprovar já continua; aprovar `final` roda o
   `FINALIZE`. `/next` com gate pendente continua 409. Testes: cada gate para no gate seguinte, e
   **nenhum gate é aprovado sozinho**.
3. **Formulário do plano** (4.7). Testes: ida e volta com o modelo vazio e com um plano gerado; seções
   extras preservadas; campo com título embutido recebe 422; fora do gate `plan` recebe 409; o texto
   editado chega a `generate_patch`.
4. **Plano em português.** Em `featureflow/prompts/planner.md`: conteúdo em português do Brasil, com os
   títulos das seções exatamente como estão, em inglês. Só esse prompt muda.
5. **Tela da execução:**
   - Com atividade: nome da etapa em português e tempo decorrido; botões de decisão desabilitados.
   - No gate `plan`: o formulário no lugar da leitura. "Aprovar" com mudanças não salvas salva antes; se
     o salvamento falhar, não aprova.
   - No gate `patch`: o diff **acima** dos botões. Sem patch, mostre o aviso de que aprovar não aplica
     nada e só roda os testes (hoje ele fica no título do diff), com o motivo de `edits.patch_note`.
   - Um quadro "Testes" com o resultado de `test_results` (passou ou falhou) e a saída.
   - "Continuar" só para execução interrompida, com o erro de `/activity`, se houver.

**Conferência manual** com Ollama: criar, editar o plano, aprovar, recarregar a página durante a
geração e ver o progresso continuar; encerrar o `npm run dev` no meio, abrir de novo e usar
"Continuar". Confira o idioma do plano e registre no PR se o modelo local não obedecer.

### Fase 4: guardar e descartar

Branch `feat/tela-4-guardar`.

1. **`applied_hashes`** e **`delivery.py`** (4.6). Testes com git real: guarda só os arquivos da
   execução; volta ao branch de origem, inclusive quando não é a `main`; juntar sem conflito; conflito
   aborta e mantém o commit; hook que falha; descartar restaura arquivo alterado e apaga arquivo novo;
   arquivo mexido depois é recusado e **fica intacto**; arquivo do Eduardo fora da execução fica
   intacto; execução sem `start_point` é recusada; execução só com plano não toca no git; repositório em
   outro branch é recusado.
2. **Bloqueio `open_run`**, com o id da execução aberta. Teste: guardar ou descartar libera.
3. **PR pelo projeto** (4.6). `test_refuses_when_not_on_agent_branch` continua valendo para
   `publish_pull_request`. Testes: guarda antes de publicar; volta ao branch mesmo com falha.
4. **Tela:** em `FINALIZED`, os dois botões de guardar, o segundo com o nome do branch de origem.
   "Descartar" em qualquer execução aberta, com confirmação que lista os arquivos. Depois, a tela mostra
   o que foi feito, e os botões somem. O bloqueio `open_run` leva à execução.

**Conferência manual:** guardar no branch, guardar e juntar, descartar no meio e depois de
finalizada. Em cada caso, `git status` limpo e no branch de origem.

### Fase 5: português e manual

Branch `feat/tela-5-portugues`.

1. Traduza o que resta em inglês em `ui/src` e use `lang="pt-BR"` em `ui/index.html`. Reúna em
   `ui/src/lib/textos.ts` os nomes de status, gates e etapas e as mensagens por `code`. Código
   desconhecido mostra a mensagem original.
2. Mensagens livres do backend (`status_meta.message`, saída dos testes, erros do modelo) não são
   traduzidas: a tela mostra a frase em português do status, e o texto original vai em "Detalhes
   técnicos". Os arquivos `.md` da execução continuam com títulos em inglês.
   - Testes: atualize os que buscam textos em inglês; um teste percorre todos os status, etapas e
     códigos e falha se faltar tradução.
3. Reescreva `docs/manual_de_usuario.md` para a tela: preparar, primeira execução, revisar o diff,
   guardar e descartar, o que fazer em cada bloqueio, limitações da seção 6. Mantenha o projeto de
   exemplo. Siga o manual do começo ao fim antes de commitar.
4. No README: `npm run dev`, as rotas novas, `FEATUREFLOW_PROJECTS_DIR` e o ambiente detectado. Corrija a
   linha que diz que o Freeflow não procura ambiente no projeto. Confira que o uso pelo terminal que sai
   do manual está no README.

**Conferência final:** uma execução inteira pela tela, do `npm run dev` a "Guardar e juntar", sem usar
o terminal para mais nada.

## 6. Limitações que ficam

- `ai-content-engine`: o ambiente está em `orchestrator/.venv`, então os testes usam o Python do
  Freeflow e devem falhar.
- Projeto sem `.venv` na raiz usa o Python do Freeflow; se depender de outros pacotes, os testes falham.
- Arquivo `.py` na raiz do projeto não pode ser alterado (`security.allowed_write_roots`).
- Uma etapa em andamento não pode ser cancelada pela tela.
- Guardar e descartar trocam o branch do projeto. Se outro agente estiver no mesmo repositório, um
  atrapalha o outro. O manual deve avisar para olhar o `QUADRO.md`.
- Preparar um projeto e rodar os testes executa código dele: só use com repositórios de confiança.

## 7. Pare e pergunte ao Eduardo se

- um teste atual precisar mudar por outro motivo que não a tradução da tela;
- alguma etapa exigir uma dependência nova;
- for preciso pular ou juntar um gate de aprovação;
- a detecção de ambiente falhar em algum dos projetos dele;
- outro agente estiver trabalhando no `freeflow-agent`, segundo o `QUADRO.md`.
