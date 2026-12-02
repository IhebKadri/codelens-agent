"""Single entry point for every CodeLens command.

    python -m codelens.cli <command> --help

`reproduce` is the one-command reproduction of the full experiment.
"""

from __future__ import annotations

import argparse
import json
import runpy
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from codelens.config import Config
from codelens.models import DocUnit
from codelens.reporting import build_report
from codelens.security import redact


def _require_real_providers(config: Config) -> None:
    """Reject mock/missing keys before any command that spends real tokens."""

    from codelens.workspace import assert_real_providers

    try:
        assert_real_providers(config)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


def _load_docs(path: Path) -> list[DocUnit]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    items = payload["docs"] if isinstance(payload, dict) and "docs" in payload else payload
    return [DocUnit.from_dict(d) for d in items]


def _run_script(script: str) -> None:
    """Run a standalone helper script with a clean argv (no CLI subcommand)."""
    original = list(sys.argv)
    try:
        sys.argv = [script]
        runpy.run_path(script, run_name="__main__")
    finally:
        sys.argv = original


def _find(run_dir: Path, filename: str) -> Path:
    direct = run_dir / filename
    if direct.is_file():
        return direct
    matches = sorted(run_dir.rglob(filename))
    if not matches:
        raise FileNotFoundError(f"No {filename} under {run_dir}")
    return matches[0]


def _store(run_dir: Path):
    from codelens.graph.store import GraphStore

    return GraphStore.load(_find(run_dir, "graph.json"))


def cmd_analyze(args: argparse.Namespace, config: Config) -> None:
    from codelens.graph.store import GraphStore

    store = GraphStore.build(Path(args.repo), config)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    store.save(out / "graph.json")
    print(f"nodes={store.graph.number_of_nodes()} edges={store.graph.number_of_edges()} "
          f"-> {out / 'graph.json'}")


def cmd_document(args: argparse.Namespace, config: Config) -> None:
    _require_real_providers(config)
    from codelens.agent.explore import ExplorationAgent
    from codelens.llm.client import LLMClient
    from codelens.verify import Verifier

    store = _store(Path(args.out)) if (Path(args.out) / "graph.json").is_file() else None
    if store is None:
        from codelens.graph.store import GraphStore
        store = GraphStore.build(Path(args.repo), config)
        store.save(Path(args.out) / "graph.json")
    llm = LLMClient(config, stage="documentation")
    agent = ExplorationAgent(store, llm, config)
    docs = agent.document_repo(
        use_graph=not args.no_graph,
        use_exploration=not args.no_exploration,
        config_name=args.config_name,
    )
    if not args.no_verifier:
        Verifier(store, llm).verify_all(docs)
    Path(args.out).mkdir(parents=True, exist_ok=True)
    (Path(args.out) / "docs.json").write_text(
        json.dumps({"docs": [d.to_dict() for d in docs]}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"wrote {len(docs)} documentation units to {Path(args.out) / 'docs.json'}")


def cmd_site(args: argparse.Namespace, config: Config) -> None:
    from codelens.docs.render import render_site
    from codelens.graph.visualize import render_graph

    run = Path(args.run)
    docs = _load_docs(_find(run, "docs.json"))
    store = _store(run)
    out = Path(args.out)
    print(render_site(docs, store, out))
    print(render_graph(store, out / "graph.html"))


def cmd_ask(args: argparse.Namespace, config: Config) -> None:
    _require_real_providers(config)
    from codelens.llm.client import LLMClient
    from codelens.qa.answer import answer_question

    run = Path(args.run)
    docs = _load_docs(_find(run, "docs.json"))
    store = _store(run)
    question = " ".join(args.question)
    llm = LLMClient(config, stage="qa")
    answer = answer_question(
        llm, docs, store, question, "cli", use_code=bool(getattr(args, "code", False))
    )
    print(answer.answer)
    for cit in answer.citations:
        print(f"  [{cit.file}:{cit.start_line}-{cit.end_line}]")


def cmd_update(args: argparse.Namespace, config: Config) -> None:
    from codelens.llm.client import LLMClient
    from codelens.update import apply_update

    llm = LLMClient(config, stage="update")
    report = apply_update(
        args.run, args.repo, llm, config, since=args.since,
        use_graph=not args.no_graph, use_exploration=not args.no_exploration,
        use_verifier=not args.no_verifier,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))


def cmd_eval(args: argparse.Namespace, config: Config) -> None:
    _require_real_providers(config)
    from codelens.eval.run import run_evaluation

    run_evaluation(config, args.out, args.runs)


def cmd_local(args: argparse.Namespace, config: Config) -> None:
    _require_real_providers(config)
    from codelens.workspace import github_ref, prepare_source, run_workspace

    question = " ".join(args.question) if args.question else None
    instant = bool(getattr(args, "instant", False))
    fast = bool(getattr(args, "fast", False))
    if instant:
        config = config.instant()
    elif args.quick:
        config = config.quick()
    elif fast:
        config = replace(config, max_claims_per_doc=2)
    config_name = (
        "instant" if instant and args.config_name == "full"
        else "quick" if args.quick and args.config_name == "full"
        else "fast" if fast and args.config_name == "full"
        else args.config_name
    )

    def cli_progress(message: str, fraction: float) -> None:
        print(f"[{fraction:>5.0%}] {message}", file=sys.stderr, flush=True)

    try:
        source = (
            args.github
            if getattr(args, "github", None)
            else Path(args.repo)
        )
        repo = prepare_source(
            source,
            config,
            from_github=bool(getattr(args, "github", None)),
            branch=getattr(args, "branch", None),
            reclone=bool(getattr(args, "reclone", False)),
            progress=cli_progress,
        )
        result = run_workspace(
            repo,
            Path(args.out),
            config,
            use_graph=not args.no_graph,
            use_exploration=not args.no_exploration and not instant,
            use_verifier=not args.no_verifier and not instant,
            config_name=config_name,
            question=question,
            source_url=getattr(args, "github", None),
            source_ref=(
                github_ref(repo, getattr(args, "branch", None))
                if getattr(args, "github", None) else None
            ),
            progress=cli_progress,
            verify_batch_size=max(
                1, int(getattr(args, "verify_batch", 10 if fast else 1) or 1)
            ),
            fast=fast,
        )
    except (ValueError, FileNotFoundError, RuntimeError) as exc:
        raise SystemExit(redact(str(exc))) from exc
    print(json.dumps(result, indent=2, ensure_ascii=False))


def cmd_ui(args: argparse.Namespace, config: Config) -> None:
    import importlib.util
    import subprocess

    if importlib.util.find_spec("streamlit") is None:
        raise SystemExit(
            "Streamlit is not installed. Run: "
            ".venv\\Scripts\\pip install -r requirements.txt"
        )
    loopback = {"127.0.0.1", "localhost", "::1"}
    if args.address not in loopback and not args.allow_network:
        raise SystemExit(
            f"Refusing to expose the unauthenticated UI on {args.address}. "
            "Use --address 127.0.0.1 or pass --allow-network explicitly."
        )
    if args.address not in loopback:
        print("WARNING: the UI is network-exposed and has no authentication.")
    app = Path(__file__).resolve().parent / "ui" / "streamlit_app.py"
    command = [
        sys.executable, "-m", "streamlit", "run", str(app),
        "--server.address", args.address,
        "--server.port", str(args.port),
    ]
    print("Starting CodeLens UI at http://" + args.address + ":" + str(args.port))
    raise SystemExit(subprocess.run(command, check=False).returncode)


def cmd_reproduce(args: argparse.Namespace, config: Config) -> None:
    _require_real_providers(config)
    from codelens.eval.fetch_repos import fetch_one, load_specs
    from codelens.eval.run import run_evaluation
    from codelens.docs.render import render_site
    from codelens.graph.visualize import render_graph

    out = Path(args.out)
    for spec in load_specs():
        path = fetch_one(spec, Path(config.data_dir))
        print(f"repository {spec.name}: {path}")
    run_evaluation(config, out, progress=True)
    docs = _load_docs(_find(out / "full", "docs.json"))
    store = _store(out / "full")
    print(render_site(docs, store, out / "site"))
    print(render_graph(store, out / "site" / "graph.html"))
    paths = build_report(out, "report")
    for name, path in paths.items():
        print(f"report ({name}): {path}")
    print(f"summary: {out / 'summary.json'}")


def _default_prog() -> str:
    """Show the installed command name in help text (codelens or clagent)."""

    name = Path(sys.argv[0]).name
    return name if name in {"codelens", "clagent"} else "codelens"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=_default_prog(), description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("analyze", help="deterministic tree-sitter + NetworkX graph")
    p.add_argument("--repo", required=True)
    p.add_argument("--out", default="runs/analysis")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("document", help="exploration agent + verifier")
    p.add_argument("--repo", required=True)
    p.add_argument("--out", default="runs/manual")
    p.add_argument("--config-name", default="full")
    p.add_argument("--no-graph", action="store_true")
    p.add_argument("--no-exploration", action="store_true")
    p.add_argument("--no-verifier", action="store_true")
    p.set_defaults(func=cmd_document)

    p = sub.add_parser("site", help="MkDocs site + hierarchical graph")
    p.add_argument("--run", required=True)
    p.add_argument("--out", default="site")
    p.set_defaults(func=cmd_site)

    p = sub.add_parser("ask", help="graph-and-docs grounded question answering")
    p.add_argument("--run", required=True)
    p.add_argument(
        "--code", action="store_true",
        help="also retrieve live source symbols from the graph for this question",
    )
    p.add_argument("question", nargs="+")
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("update", help="regenerate docs affected by a git diff")
    p.add_argument("--run", required=True)
    p.add_argument("--repo", required=True)
    p.add_argument("--since", default="HEAD~1")
    p.add_argument("--no-graph", action="store_true")
    p.add_argument("--no-exploration", action="store_true")
    p.add_argument("--no-verifier", action="store_true")
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("eval", help="run frozen evaluation (full, baseline, ablations)")
    p.add_argument("--out", default="results")
    p.add_argument("--runs", nargs="*", default=None)
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser(
        "run", aliases=["local"],
        help="run the full pipeline on one local Python repo or GitHub URL",
    )
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo", help="local Python repository directory")
    source.add_argument(
        "--github", help="public GitHub URL, e.g. https://github.com/owner/repo"
    )
    p.add_argument("--branch", help="optional GitHub branch to clone")
    p.add_argument(
        "--reclone", action="store_true",
        help="replace an existing GitHub clone before running",
    )
    p.add_argument("--out", default="workspace")
    p.add_argument("--question", nargs="*", default=None)
    p.add_argument("--config-name", default="full")
    p.add_argument("--no-graph", action="store_true")
    p.add_argument("--no-exploration", action="store_true")
    p.add_argument("--no-verifier", action="store_true")
    depth = p.add_mutually_exclusive_group()
    depth.add_argument(
        "--fast", action="store_true",
        help="fast Full: same 30 units and tools, ~8 LLM calls (~2 min at 5 RPM)",
    )
    depth.add_argument(
        "--instant", action="store_true",
        help="fastest: graph + architecture page only (~2 LLM calls, plus one per question)",
    )
    depth.add_argument(
        "--quick", action="store_true",
        help="fast smoke run: 2 functions, 1 module, architecture only (~12 LLM calls)",
    )
    p.add_argument(
        "--verify-batch", type=int, default=1, metavar="N",
        help="verify claims from N docs per call (e.g. 4) to cut Full-run calls",
    )
    p.set_defaults(func=cmd_local)

    p = sub.add_parser("ui", help="launch the local Streamlit client")
    p.add_argument("--address", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8501)
    p.add_argument(
        "--allow-network", action="store_true",
        help="explicitly expose the unauthenticated UI beyond loopback",
    )
    p.set_defaults(func=cmd_ui)

    p = sub.add_parser("estimate", help="estimate LLM calls before running anything")
    p.set_defaults(func=lambda a, c: _run_script("scripts/estimate_calls.py"))

    p = sub.add_parser("probe", help="one-call free-tier quota probe")
    p.set_defaults(func=lambda a, c: _run_script("scripts/probe_quota.py"))

    p = sub.add_parser("reproduce", help="one command to reproduce all results and the report")
    p.add_argument("--out", default="results")
    p.set_defaults(func=cmd_reproduce)
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    config = Config.from_env()
    args.func(args, config)


if __name__ == "__main__":
    main()
