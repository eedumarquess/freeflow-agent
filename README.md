# Freeflow

A local AI agent designed to help implement features with quality in a Python repository. Freeflow follows a guided workflow that emphasizes productivity and safety through controlled changes, restricted commands, full logging, and human-approval gates.

## Quick Start

```bash
# Create and activate virtual environment
python -m venv .venv
# Windows PowerShell
. .venv/Scripts/Activate.ps1
# Linux/macOS
# source .venv/bin/activate

# Install dependencies
python -m pip install -U pip
python -m pip install -e .
```

## What Freeflow Can Do

### Automated Feature Implementation

Freeflow automates the feature implementation process by:
- Loading repository context (file tree, key files, git diff)
- Generating change requests and test plans
- Proposing implementation steps with reasoning
- Writing the code with the LLM (opt-in), or applying your unified diff
- Running pytest to validate changes
- Diagnosing test failures and retrying (up to configured iterations)
- Analyzing regression risk
- Generating run reports and PR comments

### Guided Workflow with Approval Gates

Three human approval gates ensure safety and control:

| Gate | Purpose |
|------|---------|
| **PLAN** | Approve the change request and test plan before implementation |
| **PATCH** | Approve the actual code changes before applying |
| **FINAL** | Approve finalization after tests pass |

### Security Features

- **Command Allowlist**: Only predefined commands can be executed (e.g., `pytest`, `git diff`, `git status`)
- **Path Restrictions**: File changes restricted to allowed directories (`featureflow/`, `cli/`, `web/`, `tests/`, `outputs/`)
- **Diff Size Limits**: Configurable limits on max diff lines (default 800) and max files changed (default 20)
- **File Size Limits**: Max file size for read/write operations (default 512KB)

### Run Artifacts

Each run generates versioned outputs in `outputs/runs/<run_id>/`:

- `run.json` - Complete run state and metadata
- `change-request.md` - Objective, scope, done criteria
- `test-plan.md` - Testing strategy
- `run-report.md` - Command logs and execution summary
- `risk-report.md` - Regression risk analysis
- `pr-comment.md` - Summary for pull requests

## CLI Commands

```bash
# Initialize project (creates featureflow.yaml and outputs/runs/)
python -m cli.main init

# Any command on another repository (see "Which repository it changes")
python -m cli.main --repo <path> <command>

# Start a new run with a story/feature description
python -m cli.main run "your feature description here"

# Approve a pending gate
python -m cli.main approve --run-id <run_id> --gate plan|patch|final

# Advance workflow until pause point or end
python -m cli.main next --run-id <run_id>

# Run tests for a specific run
python -m cli.main test <run_id>

# Validate change request contract
python -m cli.main validate --run-id <run_id>

# Apply a unified diff patch
python -m cli.main apply <run_id> <patch_file>

# Start a run with a specific LLM mode (cheap | standard | premium)
python -m cli.main run "your feature" --mode cheap

# Publish a FINALIZED run as a branch + GitHub PR (needs github.enabled and the gh CLI)
python -m cli.main pr --run-id <run_id>
```

## API

Start the API server:

```bash
python -m uvicorn web.api:app --reload
```

### API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/runs` | GET | List all runs |
| `/runs/{run_id}` | GET | Get specific run details |
| `/runs/{run_id}/approve` | POST | Approve/reject a gate |
| `/runs/{run_id}/graph` | GET | Get workflow node statuses |
| `/runs/{run_id}/metrics` | GET | Get run metrics |
| `/runs/{run_id}/artifacts/{name}` | GET | Download artifact files |
| `/runs` | POST | Create a run (`story`, optional `mode`) |
| `/runs/{run_id}/pr` | POST | Publish a finalized run as a GitHub PR |

## Post-MVP extensions

All four are opt-in and keep the original guarantees (allowlist, write roots, human gates).

### Impact-based test selection (`tests.selection: affected`)

`featureflow/test_selection.py` builds a static import map of the repository with `ast`
(no code is executed) and selects only the test files that import the changed files,
directly or transitively. It falls back to the full suite, with the reason in
`run-report.md`, when `conftest.py`, `pyproject.toml`, `pytest.ini`, `requirements*.txt`
or `featureflow.yaml` change, when no test maps to the change, or when there is no Python
change. The selected command must match an entry of `security.allowed_command_prefixes`,
which only accepts repo-relative paths after the prefix (no flags, `..` or absolute paths).

### Quality plugins (`quality.plugins: [ruff, mypy]`)

The `QUALITY_CHECKS` node runs after tests pass. `scope: changed` checks only the changed
`.py` files; `scope: all` checks the repo. With `blocking: true`, findings send the run back
to `DIAGNOSE`/`FIX_LOOP` like a test failure; with `blocking: false` they become risk notes.
A tool that is not installed is reported as `skipped`.

### Cheap / standard / premium mode (`llm.mode`, `--mode`)

| Mode | Nodes that call the LLM | Model | Context |
|------|------------------------|-------|---------|
| `cheap` | PLAN (proposals come from "Likely Files" in the change request) | `llm.cheap_model` or `llm.model` | capped (80 files, 4k diff, 2k per key file) |
| `standard` | PLAN, PROPOSE_CHANGES | `llm.model` | as configured |
| `premium` | PLAN, PROPOSE_CHANGES, DIAGNOSE, REVIEW | `llm.premium_model` or `llm.model` | as configured |

Every call is recorded in `run.json` under `llm_usage` (node, model, ok/error).

### GitHub PR (`github.enabled`, `github.auto_pr`)

Only after the FINAL gate (status `FINALIZED`): commits exactly the run's applied files on
`agent/<run_id>` (never `git add -A`), pushes the branch and runs `gh pr create` with
`pr-comment.md` as the body (draft by default). Triggered by `python -m cli.main pr`,
`POST /runs/{run_id}/pr`, the button on the run page, or automatically at FINALIZE with
`auto_pr: true` (a failure there is logged in `run-report.md` and does not fail the run).

## LLM code generation (`llm.generate_patch`)

Off by default. With it off, the LLM writes the plan and the list of steps, and the code comes in
through `python -m cli.main apply <run_id> <patch_file>`. To have the LLM write the code:

```yaml
llm:
  enabled: true
  generate_patch: true    # only the boolean true turns it on
  provider: "ollama"      # or openai | anthropic | gemini | opencode
  model: "qwen2.5:7b"
```

1. After the PLAN gate, the model returns text replacements and new files. Freeflow builds the
   unified diff itself and simulates it before showing it.
2. The PATCH gate shows the diff (`next` prints it, the UI shows it, `patch.diff` keeps it).
   Nothing is written until you approve. `apply` at this gate replaces the proposal with your patch.
3. If tests or a blocking quality check fail, the model proposes a fix, with a new PATCH gate, up
   to `runs.max_iters` attempts. Then the run ends as `FAILED`.

In every mode (`cheap` included) the code is generated with that mode's model.

**Rejected before the gate** (the model gets the error and one retry): paths outside
`security.allowed_write_roots` or under `outputs/`, credential files (`.env`, `featureflow.yaml`,
`*.pem`, `*.key`), text to replace that is missing or ambiguous, edits that change nothing, Python
that does not compile, a stray backspace character, and patches above the `security.fs_ops` limits.
If the retry fails too, the gate opens with the reason and no patch; approving it applies nothing
and runs the tests.

**Review the diff.** These checks do not know whether the code does what the story asks. A patch can
compile, pass the existing tests and still be wrong, or "fix" a failure by weakening a test.

**What is sent to the provider:** the story, the plan, the content of the files to change and, in a
fix attempt, the test output and the `.py` files it names (never git-ignored or credential files).
A test that prints a secret sends it too. With `ollama` on `localhost`, nothing leaves the machine.

| Option | Description | Default |
|--------|-------------|---------|
| `llm.generate_patch` | The LLM writes the code | false |
| `llm.codegen_timeout_seconds` | Timeout of a code generation call | 180 |
| `llm.max_output_tokens` | Size cap of the generated answer | 8192 |
| `llm.max_codegen_input_chars` | Total size of the files sent | 60000 |
| `llm.ollama_num_ctx` | Ollama context window, used by every call | 32768 |

### Local models with Ollama

```bash
ollama pull qwen2.5:7b
ollama serve            # if it is not already running
```

Small local models are enough to try the flow, not to trust it. In a trial on an 8 GB GPU,
`qwen2.5:7b` and `qwen2.5-coder:7b` handled a one-function change, but often forgot an import,
failed to fix their own mistake, or could not implement accent stripping. Expect to read every
diff, and to fall back to `apply` or a larger model.

### Which repository it changes

By default Freeflow works on the folder that holds its own code (the parent of `featureflow/`).
To work on another repository, pass `--repo` before the command:

```bash
python -m cli.main --repo ../my-project init     # creates ../my-project/featureflow.yaml
python -m cli.main --repo ../my-project run "your feature"
```

`FEATUREFLOW_REPO` does the same when `--repo` is absent (use it for the API). Config, run outputs,
write roots, git and tests then belong to that repository. `init` allows writes in the top-level
folders that contain `.py` files (plus `tests`), and keeps `outputs/` and `featureflow.yaml` out of
git through `.git/info/exclude`. Those defaults make no root-level `.py` file writable: only files
inside the listed folders can be changed.

**Use `--repo` only on repositories you trust.** Running their tests runs their code, and their
`featureflow.yaml` sets the allowed commands. Review `security` before the first run.

Tests use the `python` of freeflow's environment; freeflow does not look for one in the target.
Activate the target's virtualenv and start freeflow with the full path of its own interpreter (the one
with freeflow's dependencies). On Windows that is not enough: a bare `python` runs the installation
behind the interpreter running freeflow, ignoring virtualenvs, so put the full path of the target's
`python.exe` in `tests.command` and in `security.allowed_commands`, for example
`["C:/my-project/.venv/Scripts/python.exe", "-m", "pytest", "-q"]`.

## OpenCode provider (`llm.provider: opencode`)

Runs the LLM through the [OpenCode](https://opencode.ai) client (`npm install -g opencode-ai`),
with the credentials from `opencode auth login`. The example config selects it but leaves the LLM
off (`llm.enabled: false`).

> **Free Zen models currently refuse these calls.** In a trial on 2026-12-23 (opencode 1.19.6),
> `deepseek-v4.1-flash-free` answered a plain `opencode run` but rejected freeflow's request
> (own system prompt, no tools) with "Free usage limit reached. Free models work in OpenCode".
> A paid model should be needed; that has not been tested.

```yaml
llm:
  enabled: true
  provider: "opencode"
  model: "opencode/deepseek-v4.1-flash-free"   # default; a name without "/" gets "opencode/"
  timeout_seconds: 180                         # default
```

Each call runs in an empty temporary folder with every tool denied and without your project or
global rules. If `opencode` is not on PATH, set the env var `FEATUREFLOW_OPENCODE_PATH` to the
absolute path of the executable (it is deliberately not a `featureflow.yaml` setting). `temperature`
and `max_output_tokens` are not applied. A timeout usually means the model refused the request and
opencode kept retrying; the reason is in `~/.local/share/opencode/log/opencode.log`.

**Privacy:** the story, the plan and the code in the context are sent to the model's host. Some free
models (`big-pickle`, `flint`, `iceman`, `tidepool`) train on what they receive; the default does
not train on or retain it. OpenCode also keeps its sessions, prompts included, in its local database.

## Configuration

Configuration is managed in `featureflow.yaml`:

```yaml
project:
  base_branch: "master"

runs:
  outputs_dir: "outputs/runs"
  max_iters: 3              # Max fix loop iterations
  timeout_seconds: 600     # Command timeout

security:
  allowed_commands:
    - ["pytest", "-q"]
    - ["python", "-m", "pytest", "-q"]
    - ["git", "diff"]
    - ["git", "status", "--porcelain"]
  allowed_write_roots:
    - "featureflow"
    - "tests"
    - "web"
    - "cli"

tests:
  selection: "all"          # all | affected
  command: ["python", "-m", "pytest", "-q"]

quality:
  plugins: []               # ruff | mypy
  scope: "changed"          # changed | all
  blocking: false

github:
  enabled: false
  auto_pr: false
  remote: "origin"
  draft: true

# Optional LLM integration (nodes depend on llm.mode)
llm:
  enabled: true
  mode: "standard"          # cheap | standard | premium
  provider: "openai"   # openai | anthropic | gemini | ollama | opencode
  model: "gpt-4.1-mini"
  api_key: "<your-key>"
  base_url: ""         # Ollama only; default http://localhost:11434
  timeout_seconds: 30
  temperature: 0
  max_repo_tree_entries: 250
  max_diff_chars: 12000
  max_key_file_chars: 6000
```

### Configuration Options

| Option | Description | Default |
|--------|-------------|---------|
| `project.base_branch` | Base branch for git operations | "master" |
| `runs.outputs_dir` | Directory for run outputs | "outputs/runs" |
| `runs.max_iters` | Max fix loop iterations | 3 |
| `runs.timeout_seconds` | Command timeout | 600 |
| `security.allowed_commands` | Whitelist of executable commands | pytest, git |
| `security.allowed_write_roots` | Directories allowed for writes | featureflow, tests, web, cli |
| `llm.enabled` | Enable LLM integration | true |
| `llm.provider` | LLM provider: openai, anthropic, gemini, ollama, opencode | openai |
| `llm.model` | Model to use | gpt-4.1-mini |
| `llm.base_url` | Ollama base URL (ignored by other providers) | "" (Ollama: http://localhost:11434) |
| `llm.mode` | cheap, standard or premium | standard |
| `llm.cheap_model` / `llm.premium_model` | Model override per mode | `llm.model` |
| `tests.selection` | all or affected | all |
| `security.allowed_command_prefixes` | Prefixes extendable with repo-relative paths only | [] |
| `quality.plugins` | ruff and/or mypy | [] |
| `quality.blocking` | Findings send the run back to the fix loop | false |
| `github.enabled` / `github.auto_pr` | PR publishing / publish automatically at FINALIZE | false / false |

**LLM auth / env (per provider):** `openai` → `OPENAI_API_KEY`; `anthropic` → `ANTHROPIC_API_KEY`; `gemini` → `GOOGLE_API_KEY` or `GEMINI_API_KEY`; `ollama` and `opencode` → no key in `featureflow.yaml`.

## Tech Stack

### Backend (Python)

- **Language**: Python 3.10+
- **Web Framework**: FastAPI 0.110+
- **CLI**: Typer 0.12+
- **Workflow Engine**: LangGraph 0.2+
- **LLM Integration**: LangChain 0.3+, OpenAI / Anthropic / Gemini / Ollama (LangChain providers)
- **Validation**: Pydantic 2.7+
- **Testing**: Pytest 8.0+

### Frontend (React)

- **Framework**: React 18.3+
- **Build Tool**: Vite 5.4+
- **Language**: TypeScript 5.6+

## Project Structure

```
free-flow-agent/
├── cli/                 # CLI commands (Typer)
├── featureflow/        # Core agent logic
│   ├── workflow/        # LangGraph workflow (nodes, graph, engine, state)
│   ├── llm/            # LLM integration (OpenAI, Anthropic, Gemini, Ollama)
│   ├── prompts/        # LLM prompt templates
│   ├── config.py       # Configuration management
│   ├── storage.py      # Run state persistence
│   ├── shell.py        # Command allowlist executor (exact + prefix)
│   ├── test_selection.py # Impact-based test selection (import map)
│   ├── quality.py      # ruff / mypy quality plugins
│   ├── github_pr.py    # Branch + PR publishing with gh
│   ├── fs_ops.py       # File operations with security
│   └── artifacts.py    # Run artifact generation
├── web/                # FastAPI backend
│   └── api.py          # REST API endpoints
├── ui/                 # React frontend (Vite)
├── tests/              # pytest test suite
├── outputs/            # Run outputs directory
├── featureflow.yaml    # Main configuration
└── package.json        # NPM scripts for testing/development
```
