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
verified = Verifier(store, llm).verify_all(docs)   # mutates Claim.supported etc.
changed = detect_changes(repo_path, since="HEAD~1")
affected = store.changed_nodes(changed)
```

A `DocUnit` contains claims; each `Claim` has 1..n `Citation` objects with
repo-relative `file` and inclusive 1-based `start_line`/`end_line`.

## Interfaces

`render_site(docs, store, out_dir)` writes Markdown pages and `mkdocs.yml`.
`render_graph(store, out_html)` writes a pyvis page.
`answer_question(llm, docs, store, question, qid)` returns a `QAAnswer`.

## Local workspace (`codelens/workspace.py`)

```python
result = run_workspace(
    repo, out, config.quick(), question=..., progress=lambda msg, pct: ...
)
```

It produces `graph.json`, `docs.json`, `metrics.json`, optional `answer.json`
and `site/` under `out`, and returns their paths. The optional `progress`
callback receives a message and a fraction in `[0, 1]`; the CLI prints it and
the GUI renders a progress bar. `Config.quick()` reduces the run to 4 doc units
(~12 LLM calls) and is only for local smoke tests, never for the frozen
evaluation. `assert_real_providers()` rejects mock configurations and missing
keys unless `allow_mock=True` is passed explicitly by tests. The Streamlit
client (`codelens/ui/streamlit_app.py`) and `python -m codelens.cli local` both
call this function; `codelens.cli ui` starts the browser client.
