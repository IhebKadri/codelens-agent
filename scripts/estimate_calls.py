"""Compute the frozen call budget from eval/protocol.yaml.

The formula must stay independent of observed results: it is derived only from
the frozen configuration limits and the run flags recorded in the protocol.
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from codelens.config import Config


def _docs_calls(flags: dict, units: int, baseline_chunks: int) -> int:
    """Calls needed to document and verify one repository under one config."""

    if flags.get("chunk_summarize", False):
        return baseline_chunks
    calls = units * (2 if flags.get("exploration", False) else 1)
    if flags.get("verifier", False):
        calls += units  # one verification call per produced unit
    return calls


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--protocol",
        default=str(ROOT / "codelens" / "eval" / "protocol.yaml"),
        help="path to the frozen protocol (default: codelens/eval/protocol.yaml)",
    )
    args = parser.parse_args()

    protocol = yaml.safe_load(Path(args.protocol).read_text(encoding="utf-8"))
    config = Config.from_env()
    pconfig = protocol.get("config", {})
    budget = protocol.get("call_budget", {})

    units = config.max_functions + config.max_modules + config.max_subsystems + 1
    baseline_chunks = int(pconfig.get("baseline_chunks_per_repo", 12))
    runs = protocol.get("runs", {})
    full_flags = runs.get(
        "full", {"graph": True, "exploration": True, "verifier": True}
    )
    full_runs = len(protocol.get("repositories", [])) or 2
    per_repo_full = _docs_calls(full_flags, units, baseline_chunks)
    full_docs = full_runs * per_repo_full

    ablation_rows = [
        (name, _docs_calls(flags, units, baseline_chunks))
        for name, flags in runs.items()
        if name != "full" and not flags.get("chunk_summarize", False)
    ]
    ablation_docs = sum(calls for _name, calls in ablation_rows)
    qa_full = int(budget.get("qa_calls_full", 40))
    n_ablation_runs = max(len(runs) - 1, 0)
    qa_ablation = int(budget.get("qa_calls_ablation", 32)) * n_ablation_runs
    naive = int(budget.get("naive_calls", 12))
    headroom = float(budget.get("retry_headroom", 0.10))

    rows: list[tuple[str, int]] = [
        (f"documentation full ({full_runs} repos x {per_repo_full})", full_docs),
        *[
            (f"ablation {name} (primary repo)", calls)
            for name, calls in ablation_rows
        ],
        ("qa full", qa_full),
        (f"qa ablations ({n_ablation_runs} runs)", qa_ablation),
        ("naive baseline", naive),
    ]
    total = sum(calls for _name, calls in rows)
    with_retries = math.ceil(total * (1.0 + headroom))

    print(f"units = {config.max_functions} + {config.max_modules} + "
          f"{config.max_subsystems} + 1 = {units}")
    print(f"{'Stage':<44}{'Calls':>8}")
    print("-" * 52)
    for name, calls in rows:
        print(f"{name:<44}{calls:>8}")
    print("-" * 52)
    print(f"{'TOTAL':<44}{total:>8}")
    print(f"{f'retry headroom ({headroom:.0%})':<44}{total * headroom:>8.1f}")
    print(f"{'TOTAL WITH RETRIES (ceil)':<44}{with_retries:>8}")
    print(f"frozen budget: {budget.get('estimated_total')} calls, "
          f"{budget.get('estimated_with_retries')} with retries")

    # The derived lower bound must stay inside the pre-registered budget.
    assert total <= int(budget.get("estimated_total", total)), "computed total exceeds frozen estimate"
    assert with_retries <= int(
        budget.get("estimated_with_retries", with_retries)
    ), "computed total with retries exceeds frozen estimate"


if __name__ == "__main__":
    main()
