# CodeLens

An agentic code-comprehension system for Python repositories. It builds a
deterministic AST knowledge graph, writes layered documentation with an
LLM-driven exploration agent, verifies every claim against cited code, supports
git-diff incremental updates, and exposes a MkDocs site, a node-link code graph
and a grounded question-answering interface.

This is a university project on agentic and generative AI. It is **not** a
single LLM call and **not** a chunk-and-summarize pipeline: every stage below is
implemented and ablated separately. All tools are free/open-source; all LLM
traffic goes through one router with disk caching, failover, retries and a
global rate limiter. No local model is downloaded or run.

## Install

```bash
python -m venv .venv
# Windows
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\pip install -e .
# Linux / macOS
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -e .
```

`pip install -e .` installs the dependencies from `requirements.txt` and creates
two interchangeable commands: **`codelens`** and **`clagent`**.

**Supported Python:** 3.10–3.13 (3.11 recommended). Use a fresh virtual environment to avoid version conflicts. You can also use `python -m codelens.cli` without installing the commands.

## Run with Docker (recommended for cross-machine setup)

If Python/package versions differ on another machine, Docker gives a consistent environment (no local Python setup needed):

```bash
# Build and start the UI
docker compose up --build
```

Then open `http://localhost:8501`.

Run CLI commands with the same image:

```bash
docker compose run --rm cli --help
docker compose run --rm cli reproduce
```

To pass API keys, set them in your shell or a local `.env` file:

```bash
GEMINI_API_KEY=...
# or
GROQ_API_KEY=...
```

## Installable commands

After `pip install -e .`, `codelens` and `clagent` run the same CLI:

```bash
codelens --help
clagent --help
codelens ui                         # open the guided browser workspace
clagent ui                          # identical alias
codelens run --instant --repo path/to/repo       # fastest: ~2 LLM calls
codelens run --quick --repo path/to/repo          # layered docs: ~12 LLM calls
codelens run --quick --github https://github.com/owner/repo
```

`local` and `run` are aliases for the same one-shot pipeline command. `ui`
starts a loopback-only Streamlit server at `http://127.0.0.1:8501`.

## One-command reproduction

```bash
python -m codelens.cli reproduce
# or, after installation:
codelens reproduce
```

This fetches the two pinned repositories, runs the frozen evaluation (full
system, naive baseline and three ablations), builds the MkDocs site and
node-link graph, and regenerates the four-page French report in `report/report.pdf` and
`report/report.md`. Everything is written under `results/`.

Real providers are the default. With no API keys configured the command fails
with a clear `All LLM providers failed` error instead of silently producing
static mock output. Configure keys before reproducing real results:

```powershell
Copy-Item .env.example .env
notepad .env
# Fill GEMINI_API_KEY and/or GROQ_API_KEY, then:
python -m codelens.cli reproduce
```

`CODELENS_LLM` is the single configuration line: it sets the provider, the
model, and the failover order. A provider is skipped when its key is missing or
it is rate-limited. The offline `mock/mock-v1` provider exists only for the
test suite and must be selected explicitly; it is never part of the default
chain.

`CODELENS_RPM` defaults to 5 to stay inside the free-tier per-minute token
budgets (Groq's free tier allows fewer calls than its raw request limit). If
both providers are rate-limited, the client waits up to
`CODELENS_COOLDOWN_WAIT` seconds (default 240) and retries automatically before
failing.

## Before building: call budget

```bash
codelens estimate                   # no network, no API call
codelens probe                      # one real call per configured provider
```

The frozen budget is ~570 calls (627 with 10 % retry headroom) for all five
runs and 40 questions. It was computed before implementation from the formula
in `scripts/estimate_calls.py` and is recorded in `codelens/eval/protocol.yaml`.
`probe` prints observed rate-limit headers without printing any key.

## Architecture

| Stage | Implementation | Deterministic? |
|---|---|---|
| 1. Analysis | `tree-sitter` AST -> NetworkX graph of files, modules, classes, functions, imports, calls, inheritance | yes, no LLM |
| 2. Exploration | Tools (`read_function`, `find_references`, `get_callers`, `get_callees`, `search_symbols`, `trace_call_path`) + bottom-up docs: function -> module -> subsystem -> architecture | LLM chooses tools |
| 3. Verification | Independent call per document; each claim checked against its own cited source; unsupported claims are rewritten or rejected | LLM judges evidence |
| 4. Incremental | `git diff` -> changed nodes -> reverse-dependency closure -> regenerate only affected docs | deterministic selection |

Cross-cutting: `codelens/llm/` (single router, SHA-256 prompt-keyed JSON disk
cache, exponential backoff, sliding-window rate limiter, per-stage JSONL call
log, JSON schema validation and repair). Process one function/module at a time,
short structured prompts, low memory: no source text is stored in graph nodes.

## Other commands

```bash
python -m codelens.cli analyze  --repo data/repos/itsdangerous --out runs/analysis
python -m codelens.cli document --repo data/repos/itsdangerous --out runs/manual
python -m codelens.cli site     --run results/full --out site
python -m codelens.cli ask      --run results/full "What is the default key derivation?"
codelens ask --run results/full --code "Where is the signature verified?"
python -m codelens.cli update   --run runs/manual --repo data/repos/itsdangerous --since HEAD~1
python -m codelens.cli eval     --out results --runs full no_graph
python scripts/merge_results.py --results results   # after quota-limited partial runs
python -m pytest -q
```

## Local workspace and GUI

Run the whole pipeline on a local Python repository or a public GitHub URL into
one output directory:

```bash
codelens run --repo path/to/repo --out workspace \
    --question "What does Signer.unsign do?"

codelens run --github https://github.com/owner/repo --out workspace \
    --question "What does this package do?"
```

An optional `--branch main` selects a branch, and `--reclone` replaces an
existing local clone under `data/github/`. The GitHub picker accepts ordinary
HTTPS `https://github.com/owner/repo` URLs only.

This writes `workspace/graph.json`, `workspace/docs.json`,
`workspace/metrics.json`, `workspace/answer.json` (when a question is supplied),
and `workspace/site/` with the MkDocs source and `graph.html`. Live progress is
printed to stderr during the slow LLM stages.

The default local run is **fast Full**: it still documents 16 functions, 10
modules, 3 subsystems and the architecture page, uses the same graph tools and
the same claim-level verifier, but batches the LLM work into about **8 calls**
instead of 90. At the default 5 RPM that is roughly **2 minutes**.

```bash
codelens run --fast --repo path/to/repo --out workspace_fast \
    --question "What does Signer.unsign do?"
```

The batches are: 1 plan call for all 30 units, 3 documentation calls (10 units
each), 3 verification calls (10 units each), and 1 question. Every claim is
still judged independently against the exact lines it cites. `--instant` builds
only the graph and one architecture page (~2 calls), `--quick` covers 2 functions
and 1 module (~12 calls), and plain `codelens run` keeps the thorough
one-unit-per-call pipeline (~90 calls). None of these change the frozen
evaluation, which always uses one call per unit and per document.

The UI exposes a requests-per-minute control (default 5). Cached prompts cost no
network call or quota, so rerunning the same repository is effectively free.

For the browser workspace:

```bash
codelens ui
# or: clagent ui / python -m codelens.cli ui
```

Then open `http://127.0.0.1:8501`. Everything happens on one guided page:

1. **Choose the code** — paste a local folder or a GitHub URL, optionally add a
   question and choose where results are saved
2. **Choose the depth** — Fast Full (~8 calls, ~2 min) is selected by default;
   Instant, Quick, thorough Full and the pipeline flags (including requests per
   minute) are available in an expander
3. **Run CodeLens** — watch cloning and each LLM stage in the progress area
4. **Results** — read documentation, the interactive graph and answers inline,
   then download a single ZIP containing the whole run

An "Open an earlier run" expander at the bottom reopens previous runs on the
same page, so no manual file browsing is needed. The **Ask / answers** tab
accepts any question: it searches both the generated documentation and the live
code graph, so symbols that were outside the documentation subset can still be
found. Each new question is one LLM call; repeated prompts are served from the
disk cache. When the source was a GitHub URL, citation labels link to that
repository and branch; local runs show plain `file:lines` labels. Earlier graphs
are offered as downloads; only graphs generated in the current browser session
are embedded as live HTML. API keys can be entered in the sidebar and are
applied only while a call is running, then removed from the process environment.

The **Graph** tab uses a deterministic, in-place expandable package -> file ->
symbol tree instead of a force layout. Package cards stay on top; expanding a
package grows its files underneath it, expanding a file grows its classes,
module and functions beneath that file, and expanding a class or module wraps
its members into columns. Nothing is replaced: ancestors and siblings stay in
view, children are grouped next to their parent with explicit spacing, and
positions are fixed, so the canvas cannot drift or become a hairball. Calls,
imports and inheritance are off by default and filterable per kind from the
**Relations** menu, which also offers edge labels and a one-click reset.
Aggregated links switch from package to file granularity as you expand, so the
same relation is never drawn twice. Search expands ancestors in place and jumps
to and highlights any symbol.

Both `run`/`local` and `ui` require real provider keys and reject
`mock/mock-v1`.

## Security and cost controls

The platform treats repository content and cached artifacts as untrusted:

* every LLM- or artifact-supplied path is resolved inside the repository root
  before it is read; `../`, absolute paths and non-Python file reads are refused
* source reads are capped at 2 MB and graph builds at 2,000 files / 2 MB per file
* cached LLM responses are schema-validated again on every hit; poisoned entries
  are deleted instead of being trusted
* a process-wide `CODELENS_MAX_TOTAL_CALLS` ceiling (default 1000) stops retry or
  runaway cost; `CODELENS_MAX_RETRIES` is clamped to 1–5 and `CODELENS_RPM` to
  1–60
* API keys are redacted from logs and error messages, and `.env` parsing only
  publishes known CodeLens/provider keys to the environment
* `local`, `ui`, `document`, `ask`, `eval` and `reproduce` all reject mock
  configuration; the offline mock provider is only reachable from tests
* the UI binds to `127.0.0.1` by default and refuses network exposure unless
  `--allow-network` is passed explicitly; only graphs generated in the current
  session are embedded as live HTML

The frozen evaluation protocol (`protocol.yaml`, `questions.json`, schemas and
scoring rules) was not changed by these controls.

## Evaluation protocol (frozen on day one)

* Repositories: `pallets/itsdangerous` 2.2.0 (15 Python files) and
  `pytest-dev/pluggy` 1.5.0 (29 Python files), pinned by commit.
* 40 RepoQA-style questions (32 primary, 8 secondary) with short gold answers
  and `file:lines` evidence in `codelens/eval/questions.json`.
* Metrics without an LLM judge: answer accuracy (gold-term match), evidence hit
  (line overlap), faithfulness (verifier-supported claims / all claims),
  initial faithfulness, citation precision, and per-stage call counts.
* Baselines/ablations: naive chunk summarize; no graph; no exploration; no
  verifier. See `codelens/eval/protocol.yaml` and its `protocol_hash`.

## Report

`report/report.pdf` (four pages, French) and `report/report.md` are generated
from `results/summary.json`. Sections: problem and users, related work
(including DeepWiki), architecture diagram, datasets, baselines, results,
ablations, failure analysis, limitations. When real keys are used the report
states that the offline mock provider was not used; an explicit caveat is added
only for offline mock runs.

## Layout

```
codelens/       agent, graph, llm, verify, update, docs, qa, ui, reporting, cli
codelens/eval/  frozen protocol, questions, metrics, fetcher, evaluation runner
scripts/        call estimator and free-tier quota probe
report/         generated French report (PDF + Markdown)
tests/          unit and smoke tests
docs/           contract, call-budget notes and French teacher explanation
pyproject.toml  installable codelens / clagent console commands
```
