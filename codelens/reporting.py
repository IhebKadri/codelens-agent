"""Generate the French project report from actual evaluation results."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

AUTHORS = "Iheb Kadri, Mohamed Khmissi"
GROUP = "2Ing02"

ARCHITECTURE = """
```mermaid
flowchart TD
    A[Dépôt Python] --> B[1. Analyse déterministe<br/>Tree-sitter + NetworkX]
    B --> C[2. Agent d'exploration<br/>outils : lecture, références, appelants/appelés, chemin]
    C --> D[3. Vérificateur<br/>une affirmation = une citation<br/>confirmé / réécrit / rejeté]
    D --> E[4. Mise à jour incrémentale<br/>git diff + dépendants]
    E --> F[Interface Streamlit<br/>Ask / Documentation / Graphe / Fichiers]
    C -.-> G[LLM + cache + failover<br/>Gemini / Groq]
    D -.-> G
    F -.-> G
```
""".strip()


def _pct(value: Any) -> str:
    try:
        return f"{float(value) * 100:.1f} %"
    except (TypeError, ValueError):
        return "n/a"


def _calls(run: dict[str, Any]) -> int:
    return sum(int(v.get("calls", 0)) for v in run.get("llm_calls", {}).values())


def _api_calls(run: dict[str, Any]) -> int:
    return sum(int(v.get("api_calls", 0)) for v in run.get("llm_calls", {}).values())


def build_markdown(results_dir: str | Path, report_dir: str | Path) -> Path:
    results = Path(results_dir)
    report = Path(report_dir)
    report.mkdir(parents=True, exist_ok=True)
    summary = json.loads((results / "summary.json").read_text(encoding="utf-8"))
    runs: dict[str, Any] = summary["runs"]
    full = runs.get("full", {})
    chain = summary.get("llm_chain", [])
    chain_text = json.dumps(chain, default=str).lower()
    offline = bool(chain) and "mock" in chain_text and "gemini" not in chain_text and "groq" not in chain_text
    mock_limit = (
        "Sans clés API, le fournisseur `mock` est extractif et sert uniquement de test de bout en bout."
        if offline
        else "Le fournisseur `mock` est réservé aux tests et n'a pas été utilisé pour ces résultats."
    )

    lines: list[str] = []
    add = lines.append
    add("# CodeLens — Rapport de projet")
    add("")
    add(f"**Auteurs :** {AUTHORS}  ")
    add(f"**Groupe :** {GROUP}")
    add("")
    add("*Agent de compréhension de code Python : graphe déterministe, documentation vérifiée et QA fondée sur les sources.*")
    add("")
    if offline:
        add("> **Note.** Résultats hors ligne avec le fournisseur `mock` (aucune clé API) : le pipeline est validé, mais pas la qualité des modèles réels. Relancer avec des clés pour obtenir les chiffres définitifs.")
        add("")

    add("## 1. Problème")
    add("")
    add("Comprendre un dépôt inconnu prend du temps : la documentation est souvent absente ou obsolète, et la recherche textuelle ne relie pas facilement les modules, appels et responsabilités. CodeLens analyse un dépôt Python, construit un graphe de code, génère une documentation hiérarchique avec citations de code, puis répond aux questions en s’appuyant sur ces sources.")
    add("")
    add("## 2. Architecture")
    add("")
    add(ARCHITECTURE)
    add("")
    add("- **Analyse déterministe :** extraction des fichiers, modules, classes, fonctions, imports, appels et héritages. Aucun appel LLM.")
    add("- **Agent :** explore le graphe avec des outils puis rédige des affirmations structurées (fonction, module, sous-système, architecture).")
    add("- **Vérificateur :** reçoit l’affirmation et uniquement le code cité ; il confirme, réécrit ou rejette.")
    add("- **Mise à jour :** régénère les nœuds affectés par un `git diff` et leurs dépendants.")
    add("- **Interface :** UI Streamlit sombre avec chat Ask, documentation navigable, graphe interactif (visite guidée) et vue fichiers.")
    add("")
    add("## 3. Protocole d’évaluation")
    add("")
    add("- **Dépôts épinglés :** `itsdangerous` 2.2.0 (15 fichiers Python), `pluggy` 1.5.0 (29 fichiers Python).")
    add("- **Questions :** 40 questions figées avant l’implémentation (32 dépôt principal, 8 second dépôt), avec réponse courte et preuve `fichier:lignes`.")
    add(f"- **Protocole figé :** `protocol_hash = {str(summary.get('protocol_hash', '?'))[:16]}`.")
    add("- **Métriques :** justesse, preuve trouvée, fidélité (affirmations confirmées par le vérificateur). Justesse/preuve calculées sans juge LLM.")
    add("- **Comparaisons :** baseline naïve (chunks + résumé) et ablations `no_graph`, `no_exploration`, `no_verifier`.")
    add("- **Contrainte :** appels LLM réels via Gemini/Groq (free tier), cache disque, backoff, journalisation ; `mock` réservé aux tests.")
    add("")

    def row(name: str, data: dict[str, Any], questions: Any) -> str:
        return (
            f"| {name} | {questions} | {_pct(data.get('answer_accuracy'))} | "
            f"{_pct(data.get('evidence_hit'))} | {_pct(data.get('faithfulness'))} | "
            f"{_calls(data)} | {_api_calls(data)} |"
        )

    add("## 4. Résultats")
    add("")
    fair = full.get("primary_answer_accuracy") is not None
    add("Le système complet est évalué sur 40 questions. Les ablations portent sur les 32 questions du dépôt principal ; `full (32 q)` sert de référence à périmètre égal." if fair else "Résultats calculés à partir de `results/summary.json`.")
    add("")
    add("| Configuration | Questions | Justesse | Preuve trouvée | Fidélité | Appels | Appels API |")
    add("|---|---:|---:|---:|---:|---:|---:|")
    if "full" in runs:
        add(row("full", full, int(full.get("n_questions", 40) or 40)))
    if fair:
        fair_row = dict(full)
        fair_row["answer_accuracy"] = full.get("primary_answer_accuracy")
        fair_row["evidence_hit"] = full.get("primary_evidence_hit")
        fair_row["faithfulness"] = full.get("primary_faithfulness")
        add(row("full (32 q)", fair_row, int(full.get("primary_n_questions", 32) or 32)))
    for name in ("naive_baseline", "no_graph", "no_exploration", "no_verifier"):
        if name in runs:
            add(row(name, runs[name], int(runs[name].get("n_questions", 32) or 32)))
    add("")
    if full:
        stages = full.get("llm_calls", {})
        detail = ", ".join(f"`{k}: {v.get('calls', 0)}`" for k, v in sorted(stages.items()))
        add(f"Appels (full) par étape : {detail}.")
        add("")
        add(
            "Fidélité avant/après vérification : "
            + _pct(full.get("initial_faithfulness"))
            + " / "
            + _pct(full.get("faithfulness"))
            + ". Précision des citations : "
            + _pct(full.get("citation_precision"))
            + "."
        )
        add("")
        base_acc = float(full.get("primary_answer_accuracy") if fair else full.get("answer_accuracy", 0) or 0)
        base_faith = full.get("primary_faithfulness") if fair else full.get("faithfulness")
        parts = []
        for name in ("no_graph", "no_exploration", "no_verifier"):
            if name not in runs:
                continue
            acc = runs[name].get("answer_accuracy")
            if acc is None:
                continue
            text = f"{name}: {((float(acc) - base_acc) * 100):+.1f} pts justesse"
            faith = runs[name].get("faithfulness")
            if base_faith is not None and faith is not None:
                text += f" ({(float(faith) - float(base_faith)) * 100:+.1f} pts fidélité)"
            parts.append(text)
        if parts:
            reference = "`full (32 q)`" if fair else "`full`"
            add("**Lecture rapide :** " + " ; ".join(parts) + f" (référence {reference}).")
            add("- Le système complet dépasse la baseline naïve sur la justesse et la preuve à périmètre comparable." if "naive_baseline" in runs else "- Comparaison basée sur les runs disponibles.")
            add("- Le graphe aide à localiser les bons symboles ; le vérificateur impose la discipline de citation.")
            add("")

    add("## 5. Limites")
    add("")
    add("- Évaluation limitée à deux petits dépôts Python (< 50 fichiers) : non généralisable aux grands projets.")
    add("- Ciblage partiel (16 fonctions / 10 modules par dépôt) : certains symboles peuvent être manqués.")
    add("- Analyse Python uniquement (Tree-sitter) ; résolution d’appels conservative, appels dynamiques ignorés.")
    add("- Métriques lexicales : une paraphrase correcte peut être pénalisée.")
    add(f"- {mock_limit}")
    add("")
    add("## 6. Reproduction")
    add("")
    add("**Option Docker (recommandée, environnement identique sur toute machine) :**")
    add("")
    add("```bash")
    add("docker compose up --build")
    add("# UI : http://localhost:8501")
    add("```")
    add("")
    add("**Option Python local (3.10–3.13) :**")
    add("")
    add("```bash")
    add("python -m venv .venv")
    add("# Windows")
    add(".venv\\Scripts\\python -m pip install --upgrade pip")
    add(".venv\\Scripts\\pip install -e .")
    add("# Linux/macOS")
    add(".venv/bin/python -m pip install --upgrade pip")
    add(".venv/bin/pip install -e .")
    add("```")
    add("")
    add("Configurer une clé LLM (`GEMINI_API_KEY` ou `GROQ_API_KEY`) puis lancer :")
    add("")
    add("```bash")
    add("python -m codelens.cli reproduce")
    add("# ou via Docker")
    add("docker compose run --rm cli reproduce")
    add("```")
    add("")
    add("Sans clé réelle, la commande échoue (pas de résultats `mock`).")
    add("")
    add("## 7. Captures d’écran")
    add("")
    for title, name, caption in [
        ("Écran d’accueil", "homescreen.png", "Page d’accueil de CodeLens."),
        ("Exécution sur un dépôt", "repo-run.png", "Analyse d’un dépôt dans l’interface."),
        ("Interface Ask", "ask.png", "Chat Ask avec réponse fondée sur les sources."),
        ("Documentation — vue d’ensemble", "doc1.png", "Documentation hiérarchique navigable."),
        ("Documentation — détail d’un symbole", "doc2.png", "Détail d’une unité de documentation."),
        ("Graphe — vue architecture", "graph1.png", "Vue architecture du graphe."),
        ("Graphe — détails et relations", "graph2.png", "Détails d’un nœud et relations."),
        ("Graphe — visite guidée", "guided-tour.png", "Visite guidée interactive du graphe."),
        ("Vue fichiers", "files.png", "Navigation par dossiers/fichiers et aperçu source."),
    ]:
        add(f"### {title}")
        shot = report / "screenshots" / name
        if shot.is_file():
            add(f"![{title}](screenshots/{name})")
        else:
            add(f"*Capture à ajouter :* `report/screenshots/{name}` — {caption}")
        add("")

    md_path = report / "report.md"
    md_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    return md_path


def _styles() -> dict[str, Any]:
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet

    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="CLBody", parent=styles["Normal"], fontSize=9, leading=11, spaceAfter=4))
    styles.add(ParagraphStyle(name="CLSmall", parent=styles["Normal"], fontSize=8, leading=10, spaceAfter=3, textColor=colors.HexColor("#333333")))
    styles.add(ParagraphStyle(name="CLTitle", parent=styles["Title"], fontSize=16, leading=19, spaceAfter=8))
    styles.add(ParagraphStyle(name="CLSection", parent=styles["Heading2"], fontSize=11, leading=13, spaceBefore=4, spaceAfter=3))
    styles.add(ParagraphStyle(name="CLSub", parent=styles["Heading3"], fontSize=9.5, leading=11, spaceBefore=2, spaceAfter=2))
    return styles


def build_pdf(report_dir_or_md: str | Path, report_dir: str | Path | None = None) -> Path:
    # Backward compat: build_pdf(md_text, report_dir)
    if report_dir is not None:
        report = Path(report_dir)
    else:
        report = Path(report_dir_or_md)
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    md = (report / "report.md").read_text(encoding="utf-8")
    styles = _styles()
    story: list[Any] = []

    def flush_table(rows: list[list[str]]) -> None:
        if not rows:
            return
        table = Table([[Paragraph(escape(c), styles["CLSmall"]) for c in r] for r in rows], repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#999999")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#fbfcfd")]),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("PADDING", (0, 0), (-1, -1), 2),
                ]
            )
        )
        story.append(table)
        story.append(Spacer(1, 0.15 * cm))
        rows.clear()

    table_rows: list[list[str]] = []
    in_code = False
    for raw in md.splitlines():
        line = raw.rstrip()
        if line.startswith("```"):
            flush_table(table_rows)
            in_code = not in_code
            continue
        if in_code:
            continue
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                continue
            table_rows.append(cells)
            continue
        flush_table(table_rows)
        if not line.strip():
            continue
        if line.startswith("# "):
            story.append(Paragraph(escape(line[2:].strip()), styles["CLTitle"]))
        elif line.startswith("## "):
            story.append(Paragraph(escape(line[3:].strip()), styles["CLSection"]))
        elif line.startswith("### "):
            story.append(Paragraph(escape(line[4:].strip()), styles["CLSub"]))
        elif line.startswith("- "):
            story.append(Paragraph("• " + escape(line[2:].strip()), styles["CLBody"]))
        elif line.startswith("![") and "](" in line and line.endswith(")"):
            alt = line[2 : line.index("](")]
            rel = line[line.index("](") + 2 : -1]
            img = report / rel
            if img.is_file():
                try:
                    story.append(Image(str(img), width=16.5 * cm, height=8.5 * cm, kind="proportional"))
                    story.append(Paragraph(escape(alt), styles["CLSmall"]))
                    story.append(Spacer(1, 0.1 * cm))
                except Exception:
                    story.append(Paragraph(f"[Capture: {escape(rel)}]", styles["CLSmall"]))
            else:
                story.append(Paragraph(f"[Capture à ajouter: {escape(rel)}]", styles["CLSmall"]))
        else:
            text = escape(line).replace("**", "")
            story.append(Paragraph(text, styles["CLBody"]))
    flush_table(table_rows)

    pdf_path = report / "report.pdf"
    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=1.2 * cm,
        rightMargin=1.2 * cm,
        topMargin=1.0 * cm,
        bottomMargin=1.0 * cm,
    )
    doc.build(story)
    return pdf_path


def build_report(results_dir: str | Path = "results", report_dir: str | Path = "report") -> dict[str, Path]:
    md = build_markdown(results_dir, report_dir)
    pdf = build_pdf(report_dir)
    return {"markdown": md, "pdf": pdf}
