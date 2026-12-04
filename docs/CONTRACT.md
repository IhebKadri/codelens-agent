# Internal interface contract (stable across stages)

All modules communicate through the dataclasses in `codelens/models.py`, the JSON
schemas in `codelens/schemas.py`, and the APIs below. Do not change these
signatures without updating this file and every caller.

## Configuration (`codelens/config.py`)

`Config.from_env()` reads, among others:

* `CODELENS_LLM` — **one line** controlling providers and models, default
  `gemini/gemini-3.5-flash-lite,groq/openai/gpt-oss-120b`.
  Entry order is the failover order. `mock/mock-v1` is deterministic and
  offline, but must be requested explicitly for tests; it is not a default
  fallback.
* `CODELENS_CACHE_DIR` (default `.codelens/cache`),
  `CODELENS_RUNS_DIR` (default `runs`), `CODELENS_DATA_DIR` (default `data`),
  `CODELENS_MAX_RETRIES` (clamped to 1–5, default 3), `CODELENS_RPM` (clamped
  to 1–60, default 5), `CODELENS_COOLDOWN_WAIT` (clamped to 0–300, default
  240), `CODELENS_MAX_TOTAL_CALLS` (default 1000), `CODELENS_TIMEOUT`
  (clamped to 5–120 s, default 45),
  `CODELENS_MAX_FUNCTIONS` (16), `CODELENS_MAX_MODULES` (10),
  `CODELENS_MAX_SUBSYSTEMS` (3), `CODELENS_SEED` (13). Numeric values are
  clamped at load time so a malformed `.env` cannot create a cost or resource
  incident.

## LLM (`codelens/llm/`)

```python
client = LLMClient(config, stage="documentation")
result = client.generate(prompt, schema=SCHEMAS["write_doc"], tag="function:...")
client.stats()                       # aggregated counters from the global logger
CallLogger.dump_summary(path)        # JSON with per-stage call counts
```

`generate()` always returns a dict when a schema is supplied and a string
otherwise. Cache key = sha256 of provider/model + prompt + schema + decoding
params. Cache hits are logged with `cache_hit: true` and never contact an API.
429/5xx/timeouts and schema-invalid responses trigger exponential backoff and
failover to the next provider. All prompts follow the format documented in
`codelens/agent/prompts.py` so the offline `mock` provider can parse them.

## Graph (`codelens/graph/`)

```python
store = GraphStore.build(repo_path, config)   # tree-sitter, deterministic
store.save(path)
store = GraphStore.load(path)
store.nodes(kind="function", limit=16)        # list of node attribute dicts
store.node(node_id)                           # node attribute dict
store.read_symbol(node_id, max_lines=120)     # source with line numbers
store.callers(node_id, limit=20)              # list[node_id]
store.callees(node_id, limit=20)
store.find_references(name, limit=20)
store.search_symbols(query, limit=10)
store.trace_path(src_id, dst_id, max_depth=6) # list of paths (node_id lists)
store.dependents(node_ids)                    # reverse-edge closure, incremental
store.changed_nodes(changed_paths)            # map git paths -> graph node ids
```

Node ids: `file:<rel>`, `module:<rel>`, `class:<rel>:<Qual.Name>`,
`function:<rel>:<Qual.Name>`. Edge kinds: `CONTAINS`, `IMPORTS`, `CALLS`,
`INHERITS`. Node attributes always include `id, kind, name, file, start_line,
end_line, signature, docstring, qualname, repo`.

## Documentation / verifier / update

```python
docs = ExplorationAgent(store, llm).document_repo(max_functions=..., max_modules=...)
verified = Verifier(store, llm).verify_all(docs, batch_size=1)  # mutates Claim.supported etc.
changed = detect_changes(repo_path, since="HEAD~1")
affected = store.changed_nodes(changed)
```

A `DocUnit` contains claims; each `Claim` has 1..n `Citation` objects with
repo-relative `file` and inclusive 1-based `start_line`/`end_line`.

## Interfaces

`render_site(docs, store, out_dir)` writes Markdown pages and `mkdocs.yml`.
`render_graph(store, out_html)` writes one self-contained interactive
Pyvis/vis-network page. It includes every graph node, starts with package
clusters collapsed, opens packages and then files progressively, and supports
search, pan/zoom, expand-all and toggleable calls/imports/inheritance edges.
vis-network is inlined by Pyvis; no CDN asset is required.
`answer_question(llm, docs, store, question, qid, use_code=False)` returns a
`QAAnswer`. With `use_code=True` (interactive UI and `codelens ask --code`) the
retriever also reads live symbols from the graph and adds them as
`source_chunks`; the default prompt used by the frozen evaluation is unchanged.
`retrieve_chunks()` remains the BM25 retriever over generated documentation.

## Local workspace (`codelens/workspace.py`)

```python
result = run_workspace(
    repo, out, config.quick(), question=..., source_url=None, source_ref=None,
    progress=lambda msg, pct: ..., verify_batch_size=4, fast=False,
)
```

It produces `graph.json`, `docs.json`, `metrics.json`, optional `answer.json`
and `site/` under `out`, and returns their paths. The optional `progress`
callback receives a message and a fraction in `[0, 1]`; the CLI prints it and
the GUI renders a progress bar. `Config.quick()` reduces the run to 4 doc units
(~12 LLM calls) and is only for local smoke tests, never for the frozen
evaluation. `Config.instant()` is the fastest local preset (graph + architecture
only, ~2 calls). `fast=True` selects `FastExplorationAgent`, which keeps the same
30 units but batches planning and writing into 4 calls; with 3 batched
verification calls and one question that is ~8 calls total (~2 min at 5 RPM).
`verify_batch_size` groups claims from N docs into one verification request;
the frozen evaluation always uses 1. `assert_real_providers()`
rejects mock configurations and missing keys unless `allow_mock=True` is passed
explicitly by tests.

Source preparation is shared by the CLI and GUI:

```python
repo = prepare_source(
    source, config, from_github=False, branch=None, reclone=False,
    progress=lambda msg, pct: ...,
)
```

`from_github=True` accepts only `https://github.com/owner/repo` URLs and clones
a shallow copy under `CODELENS_DATA_DIR/github/`; existing clones are reused
unless `reclone=True`. `from_github=False` resolves a local directory.

The Streamlit client (`codelens/ui/streamlit_app.py`) and
`python -m codelens.cli local` (alias `run`) both call `run_workspace()`;
`codelens.cli ui` starts the browser client. Installing the package with
`pip install -e .` exposes `codelens` and `clagent` as interchangeable console
commands.
