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
- Applying changes via unified diff patches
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
  provider: "openai"   # openai | anthropic | gemini | ollama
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
| `llm.provider` | LLM provider: openai, anthropic, gemini, ollama | openai |
| `llm.model` | Model to use | gpt-4.1-mini |
| `llm.base_url` | Ollama base URL (ignored by other providers) | "" (Ollama: http://localhost:11434) |
| `llm.mode` | cheap, standard or premium | standard |
| `llm.cheap_model` / `llm.premium_model` | Model override per mode | `llm.model` |
| `tests.selection` | all or affected | all |
| `security.allowed_command_prefixes` | Prefixes extendable with repo-relative paths only | [] |
| `quality.plugins` | ruff and/or mypy | [] |
| `quality.blocking` | Findings send the run back to the fix loop | false |
| `github.enabled` / `github.auto_pr` | PR publishing / publish automatically at FINALIZE | false / false |

**LLM auth / env (per provider):** `openai` → `OPENAI_API_KEY`; `anthropic` → `ANTHROPIC_API_KEY`; `gemini` → `GOOGLE_API_KEY` or `GEMINI_API_KEY`; `ollama` → no key required.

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
