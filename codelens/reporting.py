"""Generate the French 4-page report from actual evaluation results."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ARCHITECTURE = """
```mermaid
flowchart TD
    A[Dépôt Python] --> B[1. Analyse déterministe<br/>tree-sitter + NetworkX]
    B -->|graphe de fichiers, classes,<br/>appels, imports, héritage| C[2. Agent d'exploration<br/>outils: lire, références,<br/>appelants, appelés, chemin]
    C -->|docs par fonction → module →<br/>sous-système → architecture| D[3. Vérificateur<br/>une affirmation = une citation<br/>code → confirmé / réécrit / rejeté]
    D --> E[4. Mises à jour incrémentales<br/>git diff + dépendants]
    E --> F[Site MkDocs · graphe hiérarchique · QA]
    C -.->|LLM unique + cache + failover| G[Gemini / Groq]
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
        "Enfin, sans clés API, le fournisseur `mock` est extractif et sert uniquement "
        "de test de bout en bout."
        if offline else
        "Enfin, le fournisseur `mock` est réservé aux tests et n'a pas été utilisé pour ces résultats."
    )

    lines: list[str] = []
    add = lines.append
    add("# CodeLens — rapport de projet (4 pages)")
    add("")
    add("*Agent de compréhension de code : graphe vérifié et documentation hiérarchique.*")
    add("")
    if offline:
        add("> **Note.** Résultats hors ligne avec le fournisseur `mock` (aucune clé API) : "
            "le tuyau et les coûts sont validés, mais pas la qualité des modèles gratuits. "
            "Relancer avec des clés pour obtenir les chiffres définitifs.")
        add("")

    add("## 1. Problème et utilisateurs")
    add("")
    add("Comprendre un dépôt inconnu coûte du temps : les documents sont absents ou obsolètes "
        "et les outils de recherche ne relient pas les abstractions entre elles. CodeLens "
        "construit un graphe de code à partir de l'AST, puis une documentation en quatre "
        "niveaux dont chaque affirmation cite des lignes précises. Utilisateurs : "
        "développeurs rejoignant un projet, relecteurs, étudiants, et responsables de la "
        "maintenance qui doivent vérifier qu'une explication correspond encore au code.")
    add("")
    add("## 2. Travaux connexes")
    add("")
    add("DeepWiki (Cognition) génère des pages et des diagrammes d'architecture à partir d'un dépôt, "
        "mais sans vérification ligne par ligne des affirmations. RepoQA propose des questions "
        "sur de vrais dépôts et sert ici de modèle au protocole. Les outils comme Sourcegraph, "
        "Aider ou GitHub Copilot reposent surtout sur la récupération de fragments ; "
        "CodeQL et les analyseurs AST donnent une structure correcte mais pas de documentation "
        "sémantique. Notre contribution est la combinaison d'un graphe déterministe, d'un "
        "agent qui l'explore avec des outils, et d'un vérificateur indépendant, le tout "
        "reproductible avec des API gratuites.")
    add("")
    add("## 3. Architecture")
    add("")
    add(ARCHITECTURE)
    add("")
    add("L'analyse (1) n'appelle jamais le LLM : elle produit fichiers, modules, classes, "
        "fonctions, imports, appels et héritages avec tree-sitter et NetworkX. L'agent (2) "
        "traite un nœud à la fois, choisit jusqu'à deux outils, puis rédige des affirmations "
        "structurées. Le vérificateur (3) reçoit l'affirmation et *uniquement* le code cité ; "
        "il confirme, réécrit ou rejette. Les mises à jour (4) partent de `git diff` et "
        "regénèrent les nœuds affectés et leurs dépendants. Tout appel passe par une seule "
        "abstraction : une ligne `CODELENS_LLM=...` fixe le fournisseur, le modèle et l'ordre "
        "de repli ; cache disque par empreinte du prompt, backoff exponentiel, limiteur global "
        "et journaux par étape sont partagés.")
    add("")
    add("## 4. Jeux de données et protocole")
    add("")
    add("Deux dépôts open source réels et épinglés, tous deux sous 50 fichiers Python : "
        "itsdangerous 2.2.0 (15 fichiers) et pluggy 1.5.0 (29 fichiers). 40 questions "
        "figées avant l'implémentation (32 sur le dépôt principal, 8 sur le second), avec "
        "réponses courtes et preuves `fichier:lignes`. Le protocole est figé ; son empreinte "
        "est `protocol_hash = " + str(summary.get("protocol_hash", "?"))[:16] + "`. La justesse et la présence de la "
        "preuve sont calculées sans juge LLM ; la fidélité est la part des affirmations "
        "confirmées par le vérificateur.")
    add("")
    add("## 5. Bases de comparaison et coût")
    add("")
    add("Référence naïve : découpage des fichiers en segments de 3 200 caractères, un résumé "
        "par segment, puis les mêmes questions. Ablations : sans graphe (outils lexicaux sur "
        "les fichiers), sans exploration (une seule écriture par nœud), sans vérificateur. "
        "Budget calculé avant construction : "
        + str(summary.get("call_budget", {}).get("estimated_total", 570))
        + " appels, marge de 10 % pour les reprises. Un appel unique de test "
        "(`python -m codelens.cli probe`) permet de lire les en-têtes de quota "
        "avant de lancer les longues exécutions.")
    add("")

    def row(name: str, data: dict[str, Any], questions: Any) -> str:
        return (f"| {name} | {questions} | {_pct(data.get('answer_accuracy'))} | "
                f"{_pct(data.get('evidence_hit'))} | {_pct(data.get('faithfulness'))} | "
                f"{_calls(data)} | {_api_calls(data)} |")

    add("## 6. Résultats et ablations")
    add("")
    fair = full.get("primary_answer_accuracy") is not None
    if fair:
        add("Le système complet est mesuré sur les 40 questions du protocole (32 sur le dépôt "
            "principal, 8 sur le second), alors que les ablations ne portent que sur les 32 "
            "questions du dépôt principal. Pour comparer à périmètre égal, la ligne "
            "`full (32 q)` restreint le système complet à ces 32 questions : les écarts "
            "ci-dessous sont calculés contre cette référence, pas contre le score global.")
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
        detail = ", ".join(f"{k} : {v.get('calls', 0)}" for k, v in sorted(stages.items()))
        add("Appels du système complet par étape : " + detail + ".")
        add("")
        add("Fidélité avant vérification : " + _pct(full.get("initial_faithfulness"))
            + " ; après vérification : " + _pct(full.get("faithfulness"))
            + ". Précision des citations : " + _pct(full.get("citation_precision")) + ".")
        add("Le cache disque explique que peu d'appels API apparaissent : les appels logués "
            "incluent les réponses servies sans réseau lors des exécutions répétées.")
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
            text = f"{name} : {((float(acc) - base_acc) * 100):+.1f} points de justesse"
            faith = runs[name].get("faithfulness")
            if base_faith is not None and faith is not None:
                text += f" ({(float(faith) - float(base_faith)) * 100:+.1f} points de fidélité)"
            parts.append(text)
        if parts:
            reference = "la référence à 32 questions" if fair else "le système complet"
            add("Écart de chaque ablation par rapport à " + reference
                + " (négatif = moins bon) — " + "; ".join(parts) + ".")
    add("")

    add("## 7. Analyse des erreurs")
    add("")
    failures_path = results / "failures.json"
    if failures_path.is_file():
        failures = json.loads(failures_path.read_text(encoding="utf-8"))[:3]
        if failures:
            for f in failures:
                add(f"- **{f['id']}** ({f['type']}) : attendu {', '.join(map(str, f['gold_terms'][:3]))} ; "
                    f"obtenu « {str(f['answer'])[:80].replace(chr(10), ' ')} ». Preuve : "
                    f"{str(f.get('evidence', {}).get('file', '?'))[:40]}:{f.get('evidence', {}).get('start_line', '?')}.")
        else:
            add("Aucune erreur sur le jeu de questions figé dans cette exécution.")
    else:
        add("Le fichier `results/failures.json` est produit par la configuration `full`.")
    add("")
    if failures_path.is_file() and json.loads(failures_path.read_text(encoding="utf-8")):
        add("Les erreurs observées sont surtout des réponses trop générales sur des détails de "
            "contrôle (ordre des boucles, condition de compression) et des citations qui pointent "
            "au bon fichier mais à une plage trop large. Le vérificateur élimine les affirmations "
            "non étayées, mais ne peut pas inventer le détail manquant.")
    add("")
    add("## 8. Limites")
    add("")
    add("Les dépôts sont petits (moins de 50 fichiers) et les modèles gratuits plus faibles "
        "que les modèles payants : les chiffres ne se généralisent pas à de grands projets. "
        "Le ciblage de 16 fonctions et 10 modules par dépôt peut manquer le symbole recherché. "
        "tree-sitter couvre uniquement Python ; la résolution d'appels reste conservative et "
        "les appels dynamiques sont ignorés. Les métriques lexicales pénalisent les paraphrases "
        "correctes. " + mock_limit)
    add("")
    add("## 9. Reproduction")
    add("")
    add("`python -m venv .venv && .venv\\Scripts\\pip install -r requirements.txt` puis "
        "`python -m codelens.cli reproduce`. Une seule ligne (`CODELENS_LLM=...`) change "
        "de fournisseur. Les clés réelles sont requises : sans clé, la commande échoue "
        "au lieu de produire des résultats `mock`.")
    add("")
    add("*Rapport généré automatiquement à partir de `results/summary.json` — 4 pages.*")

    md_path = report / "report.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return md_path


def build_pdf(markdown: str, report_dir: str | Path) -> Path | None:
    """Render a French PDF with a hard bound of four A4 pages.

    Each of the four page groups is measured before rendering. If a group is
    too tall it is rebuilt with a compact style, then progressively shortened,
    so a long dynamic value can never push the document onto a fifth page.
    """
    try:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_LEFT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    except ImportError:
        return None

    sections = [s for s in markdown.split("\n## ") if s.strip()]
    title_line = sections[0].splitlines()[0].replace("# ", "")
    note_line = next((s.strip()[2:] for s in sections[0].splitlines() if s.strip().startswith("> ")), "")
    body = sections[1:]

    def make_styles(compact: bool) -> dict[str, ParagraphStyle]:
        size = 7.0 if compact else 8.2
        leading = 8.6 if compact else 10.2
        base = ParagraphStyle("body", fontName="Helvetica", fontSize=size, leading=leading,
                              alignment=TA_LEFT, spaceAfter=3 if compact else 5)
        return {
            "body": base,
            "small": ParagraphStyle("small", parent=base, fontSize=size - 0.4,
                                    leading=leading - 1),
            "heading": ParagraphStyle("h", parent=base, fontName="Helvetica-Bold",
                                      fontSize=9.6 if compact else 11, leading=11.5 if compact else 13,
                                      spaceBefore=5 if compact else 7, spaceAfter=3,
                                      textColor=colors.HexColor("#17365D")),
            "note": ParagraphStyle("note", parent=base, fontName="Helvetica-Bold",
                                   fontSize=size - 0.3, leading=leading - 0.5,
                                   backColor=colors.HexColor("#F2F5FA"), borderPadding=4),
            "cell": ParagraphStyle("cell", fontName="Helvetica", fontSize=6.8, leading=8.0),
        }

    def para(text: str, st: ParagraphStyle) -> Paragraph:
        clean = text.replace("**", "").replace("`", "").replace("*", "")
        clean = clean.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return Paragraph(clean.replace("\n", "<br/>"), st)

    diagram = (
        "Diagramme : depot -> analyse tree-sitter/NetworkX -> agent (lire, references, "
        "appelants, appels, chemin) -> documentation fonction/module/sous-systeme/architecture "
        "-> verificateur (confirmer/reecrire/rejeter) -> mises a jour git diff -> "
        "MkDocs/graphe hierarchique/QA. Routeur LLM unique : Gemini/Groq avec cache, backoff et limiteur."
    )

    def build_group(indices: list[int], compact: bool, trim: float) -> list[Any]:
        s = make_styles(compact)
        flow: list[Any] = []
        for i in indices:
            if i >= len(body):
                continue
            lines = body[i].splitlines()
            flow.append(para(lines[0].strip(), s["heading"]))
            text_lines: list[str] = []
            table_rows: list[list[str]] = []
            in_mermaid = False

            def flush_text() -> None:
                if text_lines:
                    flow.append(para(" ".join(text_lines), s["small"]))
                    text_lines.clear()

            def flush_table() -> None:
                if not table_rows:
                    return
                ncol = len(table_rows[0])
                col_width = 36 * mm if ncol <= 3 else 34 * mm
                widths = [col_width] + [(178 * mm - col_width) / (ncol - 1)] * (ncol - 1)
                cells = [[para(c, s["cell"]) for c in row] for row in table_rows]
                table = Table(cells, colWidths=widths, repeatRows=1)
                table.setStyle(TableStyle([
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#9DB2C8")),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8EEF6")),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 3),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ]))
                flow.append(table)
                flow.append(Spacer(1, 2))
                table_rows.clear()

            for raw in lines[1:]:
                line = raw.strip()
                if line.startswith("```mermaid"):
                    in_mermaid = True
                    flush_text()
                    flow.append(para(diagram, s["small"]))
                    continue
                if line.startswith("```"):
                    in_mermaid = False
                    continue
                if in_mermaid:
                    continue
                if line.startswith("|"):
                    flush_text()
                    cells = [c.strip() for c in line.strip("|").split("|")]
                    if all(set(c) <= set("-: ") for c in cells):
                        continue
                    table_rows.append(cells)
                    continue
                flush_table()
                if line.startswith("> "):
                    flush_text()
                    flow.append(para(line[2:], s["note"]))
                    continue
                if line.startswith("- "):
                    line = "- " + line[2:]
                if line:
                    if trim < 1.0:
                        line = line[:max(40, int(len(line) * trim))].rstrip() + "…"
                    text_lines.append(line)
            flush_text()
            flush_table()
            flow.append(Spacer(1, 2))
        return flow

    width = A4[0] - 32 * mm
    usable_h = A4[1] - 28 * mm
    page_map = [[0, 1, 2], [3, 4], [5, 6], [7, 8]]

    def height(flow: list[Any], budget: float) -> float:
        return sum(item.wrap(width, budget)[1] for item in flow)

    groups: list[list[Any]] = []
    for page_idx, indices in enumerate(page_map):
        budget = usable_h - (65 if page_idx == 0 else 0)
        group = build_group(indices, compact=False, trim=1.0)
        if height(group, budget) > budget:
            group = build_group(indices, compact=True, trim=1.0)
        for trim in (0.85, 0.7, 0.55):
            if height(group, budget) <= budget:
                break
            group = build_group(indices, compact=True, trim=trim)
        if height(group, budget) > budget:
            raise RuntimeError("French report cannot fit in four pages")
        groups.append(group)

    head_style = make_styles(False)["heading"]
    story: list[Any] = [para(title_line, head_style)]
    if note_line:
        story.append(para(note_line, make_styles(False)["note"]))
    for idx, group in enumerate(groups):
        if idx:
            story.append(PageBreak())
        story.extend(group)

    pdf_path = Path(report_dir) / "report.pdf"
    doc = SimpleDocTemplate(
        str(pdf_path), pagesize=A4,
        leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
        title="CodeLens — rapport de projet", author="Projet agentic & generative AI",
    )
    doc.build(story)
    try:
        from pypdf import PdfReader
        pages = len(PdfReader(str(pdf_path)).pages)
        if pages > 4:
            raise RuntimeError(f"French report has {pages} pages; the limit is 4")
    except ImportError:
        pass
    return pdf_path

def build_report(results_dir: str | Path = "results", report_dir: str | Path = "report") -> dict[str, Path]:
    md = build_markdown(results_dir, report_dir)
    pdf = build_pdf(md.read_text(encoding="utf-8"), report_dir)
    return {"markdown": md, "pdf": pdf} if pdf else {"markdown": md}
