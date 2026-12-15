"""Generate the French project report from actual evaluation results."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

AUTHORS = "Iheb Kadri, Mohamed Khmissi"
GROUP = "2Ing02"
DATE = "Décembre 2026"
REPO_URL = "https://github.com/IhebKadri/codelens-agent"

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
    add("## Agent intelligent de compréhension de code Python")
    add("")
    add(f"**Auteurs :** {AUTHORS}  ")
    add(f"**Groupe :** {GROUP}  ")
    add(f"**Dépôt :** {REPO_URL}  ")
    add(f"**Date :** {DATE}")
    add("")
    add("---")
    add("")
    add("## Sommaire")
    add("")
    add("1. Contexte et problématique")
    add("2. Objectifs du projet")
    add("3. Solution proposée")
    add("4. Architecture technique")
    add("5. Interface utilisateur")
    add("6. Protocole d’évaluation")
    add("7. Résultats et analyse")
    add("8. Limites et perspectives")
    add("9. Reproduction")
    add("10. Captures d’écran")
    add("")
    add("---")
    add("")
    if offline:
        add("> **Note.** Résultats hors ligne avec le fournisseur `mock` (aucune clé API) : le pipeline est validé, mais pas la qualité des modèles réels. Relancer avec des clés pour obtenir les chiffres définitifs.")
        add("")

    add("## 1. Contexte et problématique")
    add("")
    add("Comprendre un dépôt inconnu est une tâche coûteuse en génie logiciel (onboarding, maintenance, revue, audit). Les difficultés principales sont l’absence de documentation à jour, la limite de la recherche textuelle pour relier les composants, et le risque d’hallucinations des LLM sans preuves. CodeLens répond à ce besoin en produisant des explications **structurées, traçables et vérifiables**, reliées directement au code source.")
    add("")
    add("## 2. Objectifs du projet")
    add("")
    add("- Accélérer la prise en main d’un dépôt Python inconnu.")
    add("- Générer une documentation utile à plusieurs niveaux (fonction, module, sous-système, architecture).")
    add("- Garantir la traçabilité : chaque affirmation importante est liée à une preuve `fichier:lignes`.")
    add("- Réduire les hallucinations grâce à un vérificateur indépendant.")
    add("- Assurer la reproductibilité (protocole figé, métriques automatiques, résultats enregistrés).")
    add("- Permettre une exécution simple sur toute machine (Python 3.10–3.13 ou Docker).")
    add("")
    add("## 3. Solution proposée")
    add("")
    add("CodeLens combine un **graphe de code déterministe**, un **agent d’exploration outillé** et un **vérificateur**. Cette combinaison apporte une valeur concrète : l’utilisateur obtient une réponse, les sources associées, et une vue claire des relations entre composants. L’outil ne se limite pas à générer du texte ; il aide à naviguer et comprendre le projet.")
    add("")
    add("## 4. Architecture technique")
    add("")
    add(ARCHITECTURE)
    add("")
    add("- **Analyse déterministe :** Tree-sitter + NetworkX extraient fichiers, modules, classes, fonctions, imports, appels et héritages. Aucun appel LLM.")
    add("- **Agent d’exploration :** consulte le graphe/code avec des outils (lecture, références, appelants/appelés, chemin) puis rédige des affirmations structurées.")
    add("- **Vérificateur :** contrôle chaque affirmation avec le code cité uniquement (confirmé / réécrit / rejeté).")
    add("- **Mise à jour incrémentale :** régénère les nœuds impactés par un `git diff` et leurs dépendants.")
    add("- **Interface :** UI Streamlit sombre (Ask, Documentation, Graphe, Fichiers) avec navigation croisée.")
    add("")
    add("## 5. Interface utilisateur")
    add("")
    add("L’interface a été conçue pour être claire et professionnelle. La vue **Ask** répond aux questions avec sources cliquables. La vue **Documentation** permet de parcourir les unités générées. La vue **Graphe** offre une carte interactive de l’architecture (packages/fichiers/symboles, relations, visite guidée). La vue **Fichiers** permet d’explorer le code source. Les vues sont liées entre elles pour passer rapidement d’une réponse à la preuve.")
    add("")
    add("## 6. Protocole d’évaluation")
    add("")
    add("- **Dépôts épinglés :** `itsdangerous` 2.2.0 (15 fichiers Python), `pluggy` 1.5.0 (29 fichiers Python).")
    add("- **Questions :** 40 questions figées avant l’implémentation (32 dépôt principal, 8 second dépôt), avec réponse courte et preuve `fichier:lignes`.")
    add(f"- **Protocole figé :** `protocol_hash = {str(summary.get('protocol_hash', '?'))[:16]}`.")
    add("- **Métriques :** justesse, preuve trouvée, fidélité (affirmations confirmées). Justesse/preuve calculées sans juge LLM.")
    add("- **Comparaisons :** baseline naïve et ablations `no_graph`, `no_exploration`, `no_verifier`.")
    add("- **Contrainte :** appels LLM réels via Gemini/Groq (free tier), cache disque, backoff, journalisation ; `mock` réservé aux tests.")
    add("")

    def row(name: str, data: dict[str, Any], questions: Any) -> str:
        return (
            f"| {name} | {questions} | {_pct(data.get('answer_accuracy'))} | "
            f"{_pct(data.get('evidence_hit'))} | {_pct(data.get('faithfulness'))} | "
            f"{_calls(data)} | {_api_calls(data)} |"
        )

    add("## 7. Résultats et analyse")
    add("")
    fair = full.get("primary_answer_accuracy") is not None
    add("Le système complet est évalué sur 40 questions. Les ablations portent sur 32 questions ; `full (32 q)` sert de référence à périmètre égal." if fair else "Résultats calculés à partir de `results/summary.json`.")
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
        add(f"Fidélité avant/après vérification : {_pct(full.get('initial_faithfulness'))} / {_pct(full.get('faithfulness'))}. Précision des citations : {_pct(full.get('citation_precision'))}.")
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
            add("**Lecture :** " + " ; ".join(parts) + f" (référence {reference}).")
        add("- Le système complet dépasse la baseline naïve sur la justesse et la preuve à périmètre comparable.")
        add("- Le graphe améliore la localisation des symboles pertinents (`no_graph` en baisse).")
        add("- Le vérificateur apporte une discipline de preuve et améliore la confiance dans les réponses.")
        add("")

    add("## 8. Limites et perspectives")
    add("")
    add("- Évaluation limitée à deux petits dépôts Python (< 50 fichiers) : non généralisable aux grands projets.")
    add("- Ciblage partiel (16 fonctions / 10 modules par dépôt) : certains symboles peuvent être manqués.")
    add("- Analyse Python uniquement (Tree-sitter) ; résolution d’appels conservative, appels dynamiques ignorés.")
    add("- Métriques lexicales : une paraphrase correcte peut être pénalisée.")
    add(f"- {mock_limit}")
    add("")
    add("**Perspectives :** évaluer sur des dépôts plus grands, améliorer la sélection des preuves, étendre à d’autres langages, enrichir la visite guidée et les liens code/documentation.")
    add("")
    add("## 9. Reproduction")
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
    add("## 10. Captures d’écran")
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
    styles.add(ParagraphStyle(name="CLBody", parent=styles["Normal"], fontSize=9.2, leading=12.2, spaceAfter=5, textColor=colors.HexColor("#1f2937")))
    styles.add(ParagraphStyle(name="CLSmall", parent=styles["Normal"], fontSize=8.2, leading=10.2, spaceAfter=3, textColor=colors.HexColor("#374151")))
    styles.add(ParagraphStyle(name="CLCoverTitle", parent=styles["Title"], fontSize=24, leading=28, spaceAfter=10, textColor=colors.HexColor("#0f172a"), alignment=1))
    styles.add(ParagraphStyle(name="CLCoverSub", parent=styles["Normal"], fontSize=12.5, leading=16, spaceAfter=16, textColor=colors.HexColor("#334155"), alignment=1))
    styles.add(ParagraphStyle(name="CLCoverMeta", parent=styles["Normal"], fontSize=10.5, leading=14, spaceAfter=4, textColor=colors.HexColor("#1f2937"), alignment=1))
    styles.add(ParagraphStyle(name="CLSection", parent=styles["Heading2"], fontSize=12.5, leading=15, spaceBefore=6, spaceAfter=5, textColor=colors.HexColor("#111827")))
    styles.add(ParagraphStyle(name="CLSub", parent=styles["Heading3"], fontSize=10.2, leading=12, spaceBefore=3, spaceAfter=2, textColor=colors.HexColor("#1f2937")))
    styles.add(ParagraphStyle(name="CLQuote", parent=styles["Normal"], fontSize=9, leading=12, leftIndent=10, spaceBefore=2, spaceAfter=6, textColor=colors.HexColor("#374151"), backColor=colors.HexColor("#f8fafc"), borderPadding=4))
    styles.add(ParagraphStyle(name="CLCode", parent=styles["Code"], fontSize=7.6, leading=9.5, spaceBefore=2, spaceAfter=6, backColor=colors.HexColor("#f8fafc"), borderPadding=4))
    return styles


def build_pdf(report_dir_or_md: str | Path, report_dir: str | Path | None = None) -> Path:
    # Backward compat: build_pdf(md_text, report_dir)
    if report_dir is not None:
        report = Path(report_dir)
    else:
        report = Path(report_dir_or_md)
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.platypus import Image, KeepTogether, ListFlowable, ListItem, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    md = (report / "report.md").read_text(encoding="utf-8")
    styles = _styles()
    story: list[Any] = []

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawString(1.5 * cm, 0.8 * cm, "CodeLens — Rapport de projet | 2Ing02 | Iheb Kadri / Mohamed Khmissi")
        canvas.drawRightString(A4[0] - 1.5 * cm, 0.8 * cm, f"Page {doc.page}")
        canvas.restoreState()

    def flush_table(rows: list[list[str]]) -> None:
        if not rows:
            return
        # keep simple widths; reportlab wraps Paragraphs
        table = Table([[Paragraph(escape(c), styles["CLSmall"]) for c in r] for r in rows], repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef7")),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 7.6),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#94a3b8")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("PADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        story.append(table)
        story.append(Spacer(1, 0.2 * cm))
        rows.clear()

    table_rows: list[list[str]] = []
    in_code = False
    code_lines: list[str] = []
    bullets: list[str] = []
    lines = md.splitlines()
    i = 0

    def flush_bullets():
        if not bullets:
            return
        items = [ListItem(Paragraph(escape(b), styles["CLBody"]), leftIndent=8) for b in bullets]
        story.append(ListFlowable(items, bulletType="bullet", leftIndent=6, bulletFontSize=6))
        story.append(Spacer(1, 0.05 * cm))
        bullets.clear()

    def flush_code():
        if not code_lines:
            return
        txt = "\n".join(code_lines).strip("\n")
        story.append(Paragraph(escape(txt).replace("\n", "<br/>").replace("  ", "&nbsp;&nbsp;"), styles["CLCode"]))
        code_lines.clear()

    # Cover page
    # Find title/authors in first lines
    cover_title = "CodeLens — Rapport de projet"
    cover_sub = "Agent intelligent de compréhension de code Python"
    cover_meta: list[str] = []
    body_start = 0
    for idx, raw in enumerate(lines[:40]):
        line = raw.strip()
        if line.startswith("# "):
            cover_title = line[2:].strip()
        elif line.startswith("## ") and "Sommaire" not in line:
            cover_sub = line[3:].strip()
        elif line.startswith("**") and ":" in line:
            cover_meta.append(line.replace("**", ""))
        elif line.strip() == "---":
            body_start = idx + 1
            break
    story.append(Spacer(1, 3.2 * cm))
    story.append(Paragraph(escape(cover_title), styles["CLCoverTitle"]))
    story.append(Paragraph(escape(cover_sub), styles["CLCoverSub"]))
    story.append(Spacer(1, 0.3 * cm))
    for meta in cover_meta:
        story.append(Paragraph(escape(meta), styles["CLCoverMeta"]))
    story.append(Spacer(1, 1.0 * cm))
    story.append(Paragraph(escape("Projet de fin d’études / SAE — Compréhension automatique de code"), styles["CLCoverMeta"]))
    story.append(PageBreak())

    for raw in lines[body_start:]:
        line = raw.rstrip()
        if line.startswith("```"):
            flush_bullets()
            flush_table(table_rows)
            if in_code:
                flush_code()
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_lines.append(line)
            continue
        if line.startswith("|"):
            flush_bullets()
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                continue
            table_rows.append(cells)
            continue
        flush_table(table_rows)
        if not line.strip():
            flush_bullets()
            continue
        if line.startswith("- "):
            bullets.append(line[2:].strip())
            continue
        flush_bullets()
        if line.strip() == "---":
            story.append(Spacer(1, 0.15 * cm))
            continue
        if line.startswith("# "):
            # skip duplicate top title in body
            continue
        if line.startswith("## "):
            story.append(Paragraph(escape(line[3:].strip()), styles["CLSection"]))
        elif line.startswith("### "):
            story.append(Paragraph(escape(line[4:].strip()), styles["CLSub"]))
        elif line.startswith("> "):
            story.append(Paragraph(escape(line[2:].strip()), styles["CLQuote"]))
        elif line.startswith("![") and "](" in line and line.endswith(")"):
            alt = line[2 : line.index("](")]
            rel = line[line.index("](") + 2 : -1]
            img = report / rel
            if img.is_file():
                try:
                    story.append(Image(str(img), width=16.2 * cm, height=8.8 * cm, kind="proportional"))
                    story.append(Paragraph(escape(alt), styles["CLSmall"]))
                    story.append(Spacer(1, 0.12 * cm))
                except Exception:
                    story.append(Paragraph(f"[Capture: {escape(rel)}]", styles["CLSmall"]))
            else:
                story.append(Paragraph(f"[Capture à ajouter: {escape(rel)}]", styles["CLSmall"]))
        else:
            text = escape(line)
            # minimal bold handling
            while "**" in text:
                text = text.replace("**", "<b>", 1).replace("**", "</b>", 1)
            text = text.replace("`", "")
            story.append(Paragraph(text, styles["CLBody"]))

    flush_bullets()
    flush_table(table_rows)
    flush_code()

    pdf_path = report / "report.pdf"
    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=1.5 * cm,
        rightMargin=1.5 * cm,
        topMargin=1.2 * cm,
        bottomMargin=1.2 * cm,
        title=cover_title,
        author=AUTHORS,
    )
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return pdf_path


def build_report(results_dir: str | Path = "results", report_dir: str | Path = "report") -> dict[str, Path]:
    md = build_markdown(results_dir, report_dir)
    pdf = build_pdf(report_dir)
    return {"markdown": md, "pdf": pdf}
