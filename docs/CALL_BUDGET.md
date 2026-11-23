# Call budget (estimated before implementation)

Daily free-tier limits must not be discovered after the code is written. The
budget below was fixed in `codelens/eval/protocol.yaml` on day one, before any system
code, and is recomputed by `python -m codelens.cli estimate`.

## Formula

`units = max_functions (16) + max_modules (10) + max_subsystems (3) + architecture (1) = 30`

For one repository with exploration and verification:

* exploration planner: 30 calls (one per unit, at most 2 deterministic tools each);
* documentation writer: 30 calls (one per unit);
* verifier: 30 calls (one batched call per document, each claim judged separately);
* total: **90** calls per repository.

## Runs

| Run | Scope | Documentation | QA | Total |
|---|---|---:|---:|---:|
| full | 2 repositories | 180 | 40 | 220 |
| no_graph | primary only | 90 | 32 | 122 |
| no_exploration | primary only | 60 | 32 | 92 |
| no_verifier | primary only | 60 | 32 | 92 |
| naive_baseline | primary only | 12 | 32 | 44 |
| **Total** | | **402** | **168** | **570** |

With 10 % retry headroom: **627 calls**. Cache hits make repeated experiments
free; a fresh run with a different model/chain is required to measure a new
provider. This fits a conservative 1000 calls/day provider quota. If a probe
(`python -m codelens.cli probe`) shows a lower quota, reduce `max_functions` in
`codelens/eval/protocol.yaml` (and re-freeze the protocol as v1.1) before running.
