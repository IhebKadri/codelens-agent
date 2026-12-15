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
    # (kept for CLI reproducibility; manual report.md may be edited separately)
    results = Path(results_dir)
    report = Path(report_dir)
    report.mkdir(parents=True, exist_ok=True)
    summary = json.loads((results / "summary.json").read_text(encoding="utf-8"))
    runs: dict[str, Any] = summary["runs"]
    full = runs.get("full", {})
    lines: list[str] = []
    add = lines.append
    add("# Rapport de projet")
    add("")
    add("## CodeLens : Agent de compréhension de code Python")
    add("")
    add(f"**Auteurs :** {AUTHORS}  ")
    add(f"**Groupe :** {GROUP}  ")
    add(f"**Github Repo :** {REPO_URL}  ")
    add(f"**Date :** {DATE}")
    add("")
    add("---")
    add("")
    add("## Sommaire")
    add("")
    for i, t in enumerate(["Contexte et problématique","Objectifs du projet","Solution proposée","Architecture technique","Interface utilisateur","Protocole d’évaluation","Résultats et analyse","Limites et perspectives","Reproduction","Captures d’écran"],1):
        add(f"{i}. {t}")
    add("")
    add("---")
    add("")
    add("## 1. Contexte et problématique")
    add("")
    add("Comprendre un dépôt inconnu est coûteux (onboarding, maintenance, revue, audit). La documentation manque souvent, la recherche textuelle ne relie pas les composants, et un LLM seul peut halluciner. CodeLens fournit des explications structurées, traçables et vérifiables, reliées au code source.")
    add("")
    add("## 2. Objectifs du projet")
    add("")
    add("- Accélérer la prise en main d’un dépôt Python inconnu.")
    add("- Produire une documentation utile (fonction, module, sous-système, architecture).")
    add("- Garantir la traçabilité par citations `fichier:lignes`.")
    add("- Réduire les hallucinations via vérification indépendante.")
    add("- Rester reproductible (protocole figé, métriques, résultats).")
    add("- Être exécutable sur toute machine (Python 3.10–3.13 ou Docker).")
    add("")
    add("## 3. Solution proposée")
    add("")
    add("CodeLens combine un graphe de code déterministe, un agent d’exploration outillé et un vérificateur. L’utilisateur obtient une réponse, les sources associées et les relations entre composants.")
    add("")
    add("## 4. Architecture technique")
    add("")
    add(ARCHITECTURE)
    add("")
    add("## 5. Interface utilisateur")
    add("")
    add("L’interface Streamlit (Ask, Documentation, Graphe, Fichiers) permet de passer d’une question à la preuve, au graphe et au code source.")
    add("")
    add("## 6. Protocole d’évaluation")
    add("")
    add("- Dépôts : `itsdangerous` 2.2.0 et `pluggy` 1.5.0.")
    add("- 40 questions figées (32 + 8), preuve `fichier:lignes`.")
    add(f"- `protocol_hash = {str(summary.get('protocol_hash', '?'))[:16]}`.")
    add("")
    add("## 7. Résultats et analyse")
    add("")
    add("| Configuration | Questions | Justesse | Preuve trouvée | Fidélité | Appels | Appels API |")
    add("|---|---:|---:|---:|---:|---:|---:|")
    def row(name: str, data: dict[str, Any], questions: Any) -> str:
        return f"| {name} | {questions} | {_pct(data.get('answer_accuracy'))} | {_pct(data.get('evidence_hit'))} | {_pct(data.get('faithfulness'))} | {_calls(data)} | {_api_calls(data)} |"
    if "full" in runs:
        add(row("full", full, int(full.get("n_questions", 40) or 40)))
    for name in ("naive_baseline", "no_graph", "no_exploration", "no_verifier"):
        if name in runs:
            add(row(name, runs[name], int(runs[name].get("n_questions", 32) or 32)))
    add("")
    add("## 8. Limites et perspectives")
    add("")
    add("- Deux petits dépôts Python, analyse Python uniquement, appels dynamiques non couverts.")
    add("")
    add("## 9. Reproduction")
    add("")
    add("```bash")
    add("docker compose up --build")
    add("```")
    add("")
    add("## 10. Captures d’écran")
    add("")
    for title, name, caption in [
        ("Écran d’accueil", "homescreen.png", "Page d’accueil de CodeLens."),
        ("Exécution sur un dépôt", "repo-run.png", "Analyse d’un dépôt."),
        ("Interface Ask", "ask.png", "Chat Ask avec sources."),
        ("Documentation — vue d’ensemble", "doc1.png", "Vue d’ensemble de la documentation."),
        ("Documentation — détail d’un symbole", "doc2.png", "Détail d’une unité de documentation."),
        ("Graphe — vue architecture", "graph1.png", "Vue architecture du graphe."),
        ("Graphe — détails et relations", "graph2.png", "Détails et relations d’un nœud."),
        ("Graphe — visite guidée", "guided-tour.png", "Visite guidée du graphe."),
    ]:
        add(f"### {title}")
        shot = report / "screenshots" / name
        if shot.is_file():
            add(f"![{title}](screenshots/{name})")
            add(f"*{caption}*")
        add("")
    md_path = report / "report.md"
    md_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    return md_path


def _styles() -> dict[str, Any]:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet

    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="CLBody", parent=styles["Normal"], fontSize=9.5, leading=13.5, spaceAfter=6, textColor=colors.HexColor("#1f2937"), alignment=TA_JUSTIFY))
    styles.add(ParagraphStyle(name="CLSmall", parent=styles["Normal"], fontSize=8.3, leading=10.8, spaceAfter=4, textColor=colors.HexColor("#475569")))
    styles.add(ParagraphStyle(name="CLCaption", parent=styles["Normal"], fontSize=8.6, leading=11, spaceBefore=3, spaceAfter=10, textColor=colors.HexColor("#475569"), leftIndent=8, rightIndent=8, alignment=TA_CENTER))
    styles.add(ParagraphStyle(name="CLNumbered", parent=styles["Normal"], fontSize=9.5, leading=14, spaceAfter=2, leftIndent=10, textColor=colors.HexColor("#1f2937")))
    styles.add(ParagraphStyle(name="CLCoverTitle", parent=styles["Title"], fontSize=30, leading=36, spaceAfter=14, textColor=colors.HexColor("#0f172a"), alignment=TA_CENTER, fontName="Helvetica-Bold"))
    styles.add(ParagraphStyle(name="CLCoverSub", parent=styles["Normal"], fontSize=14, leading=18, spaceAfter=18, textColor=colors.HexColor("#334155"), alignment=TA_CENTER))
    styles.add(ParagraphStyle(name="CLCoverMeta", parent=styles["Normal"], fontSize=10.8, leading=15, spaceAfter=5, textColor=colors.HexColor("#1f2937"), alignment=TA_CENTER))
    styles.add(ParagraphStyle(name="CLSection", parent=styles["Heading2"], fontSize=13.5, leading=16, spaceBefore=10, spaceAfter=6, textColor=colors.HexColor("#0f172a"), fontName="Helvetica-Bold"))
    styles.add(ParagraphStyle(name="CLSub", parent=styles["Heading3"], fontSize=10.8, leading=13, spaceBefore=6, spaceAfter=3, textColor=colors.HexColor("#1e293b"), fontName="Helvetica-Bold"))
    styles.add(ParagraphStyle(name="CLCode", parent=styles["Code"], fontSize=7.8, leading=10, spaceBefore=3, spaceAfter=8, backColor=colors.HexColor("#f8fafc"), borderPadding=6, textColor=colors.HexColor("#0f172a")))
    return styles


def _draw_architecture(flowable_width: float):
    from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
    from reportlab.lib import colors

    w = min(flowable_width, 520)
    h = 320
    d = Drawing(w, h)
    # scale helpers
    def box(x, y, bw, bh, text, fill="#f8fafc", stroke="#64748b"):
        d.add(Rect(x, y, bw, bh, fillColor=colors.HexColor(fill), strokeColor=colors.HexColor(stroke), strokeWidth=0.8, rx=6, ry=6))
        lines = text.split("\n")
        start_y = y + bh/2 + (len(lines)-1)*6
        for i, line in enumerate(lines):
            d.add(String(x + bw/2, start_y - i*12, line, textAnchor="middle", fontSize=7.2, fillColor=colors.HexColor("#0f172a"), fontName="Helvetica"))
    def arrow(x1,y1,x2,y2, dashed=False):
        d.add(Line(x1,y1,x2,y2, strokeColor=colors.HexColor("#475569"), strokeWidth=0.9, strokeDashArray=[3,2] if dashed else None))
        # arrow head
        if abs(x1-x2) < 0.1:  # vertical
            sign = 1 if y2>y1 else -1
            d.add(Polygon([x2, y2, x2-3, y2-sign*6, x2+3, y2-sign*6], fillColor=colors.HexColor("#475569"), strokeColor=colors.HexColor("#475569")))
        else:
            sign = 1 if x2>x1 else -1
            d.add(Polygon([x2, y2, x2-sign*6, y2-3, x2-sign*6, y2+3], fillColor=colors.HexColor("#475569"), strokeColor=colors.HexColor("#475569")))

    cx = w/2
    bw, bh = 250, 34
    box(cx-bw/2, 275, bw, bh, "Dépôt Python", fill="#eef2ff", stroke="#6366f1")
    box(cx-bw/2, 225, bw, bh, "1. Analyse déterministe\nTree-sitter + NetworkX", fill="#f8fafc")
    box(cx-bw/2, 170, bw, 42, "2. Agent d'exploration\noutils : lecture, références, appelants/appelés, chemin", fill="#f8fafc")
    box(cx-bw/2, 112, bw, 42, "3. Vérificateur\nune affirmation = une citation (confirmé / réécrit / rejeté)", fill="#f8fafc")
    box(cx-bw/2, 58, bw, 38, "4. Mise à jour incrémentale\ngit diff + dépendants", fill="#f8fafc")
    box(cx-bw/2, 6, bw, 38, "5. Interface Streamlit\nAsk / Documentation / Graphe / Fichiers", fill="#ecfeff", stroke="#0891b2")
    # LLM side
    llm_x, llm_y, llm_w, llm_h = w-150, 150, 130, 40
    box(llm_x, llm_y, llm_w, llm_h, "LLM + cache + failover\nGemini / Groq", fill="#fff7ed", stroke="#ea580c")

    arrow(cx, 275, cx, 259)
    arrow(cx, 225, cx, 212)
    arrow(cx, 170, cx, 154)
    arrow(cx, 112, cx, 96)
    arrow(cx, 58, cx, 44)
    # dashed arrows to LLM (with arrowheads)
    def dashed_arrow(x1, y1, x2, y2):
        d.add(Line(x1, y1, x2, y2, strokeColor=colors.HexColor("#ea580c"), strokeWidth=0.9, strokeDashArray=[3, 2]))
        # arrowhead pointing to (x2,y2)
        import math
        ang = math.atan2(y2 - y1, x2 - x1)
        size = 5
        p1 = (x2, y2)
        p2 = (x2 - size * math.cos(ang - 0.45), y2 - size * math.sin(ang - 0.45))
        p3 = (x2 - size * math.cos(ang + 0.45), y2 - size * math.sin(ang + 0.45))
        d.add(Polygon([p1[0], p1[1], p2[0], p2[1], p3[0], p3[1]], fillColor=colors.HexColor("#ea580c"), strokeColor=colors.HexColor("#ea580c")))

    # from Agent box right side -> LLM left side
    dashed_arrow(cx + bw/2, 191, llm_x, 178)
    # from Verifier box right side -> LLM left side
    dashed_arrow(cx + bw/2, 133, llm_x, 162)
    # from Interface box right side -> LLM bottom area
    dashed_arrow(cx + bw/2, 25, llm_x + 65, llm_y)
    d.add(String(llm_x + llm_w/2, llm_y - 10, "appels LLM (cache/failover)", textAnchor="middle", fontSize=6.5, fillColor=colors.HexColor("#9a3412"), fontName="Helvetica-Oblique"))
    return d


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
    from reportlab.platypus import (
        HRFlowable, Image, ListFlowable, ListItem, PageBreak, Paragraph,
        Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle,
    )

    md = (report / "report.md").read_text(encoding="utf-8")
    styles = _styles()
    story: list[Any] = []

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#cbd5e1"))
        canvas.line(1.5 * cm, 1.05 * cm, A4[0] - 1.5 * cm, 1.05 * cm)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawString(1.5 * cm, 0.75 * cm, "CodeLens — Rapport de projet")
        canvas.drawRightString(A4[0] - 1.5 * cm, 0.75 * cm, f"Page {doc.page}")
        canvas.restoreState()

    def on_cover(canvas, doc):
        # no footer on cover
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#6366f1"))
        canvas.setLineWidth(2)
        canvas.line(2*cm, A4[1]-2*cm, A4[0]-2*cm, A4[1]-2*cm)
        canvas.line(2*cm, 2*cm, A4[0]-2*cm, 2*cm)
        canvas.restoreState()

    def flush_table(rows: list[list[str]]) -> None:
        if not rows:
            return
        # compute relative widths
        ncols = max(len(r) for r in rows)
        for r in rows:
            while len(r) < ncols:
                r.append("")
        avail = A4[0] - 3.4 * cm
        if ncols == 7:
            widths = [avail*0.20, avail*0.10, avail*0.12, avail*0.13, avail*0.12, avail*0.11, avail*0.12]
        else:
            widths = [avail / ncols] * ncols
        table = Table([[Paragraph(escape(c), styles["CLSmall"]) for c in r] for r in rows], colWidths=widths, repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef7")),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 7.6),
            ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#94a3b8")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("PADDING", (0, 0), (-1, -1), 3),
        ]))
        story.append(table)
        story.append(Spacer(1, 0.2 * cm))
        rows.clear()

    table_rows: list[list[str]] = []
    in_code = False
    code_lines: list[str] = []
    code_lang = ""
    bullets: list[str] = []
    numbered: list[str] = []
    pending_heading: Any = None
    pending_figure: list[Any] | None = None
    lines = md.splitlines()

    def flush_bullets():
        nonlocal bullets
        if not bullets:
            return
        items = [ListItem(Paragraph(_inline(escape(b)), styles["CLBody"]), leftIndent=8) for b in bullets]
        story.append(ListFlowable(items, bulletType="bullet", leftIndent=10, bulletFontSize=6, bulletColor=colors.HexColor("#475569")))
        story.append(Spacer(1, 0.05 * cm))
        bullets = []

    def flush_numbered():
        nonlocal numbered
        if not numbered:
            return
        for idx, b in enumerate(numbered, 1):
            story.append(Paragraph(f"{idx}.&nbsp;&nbsp;{_inline(escape(b))}", styles["CLNumbered"]))
        story.append(Spacer(1, 0.1 * cm))
        numbered = []

    def flush_figure():
        nonlocal pending_figure, pending_heading
        if pending_figure:
            from reportlab.platypus import KeepTogether
            story.append(KeepTogether(pending_figure))
            pending_figure = None
        if pending_heading is not None:
            story.append(pending_heading)
            pending_heading = None

    def flush_code():
        nonlocal code_lines, code_lang
        if not code_lines:
            code_lang = ""
            return
        if code_lang.strip().lower() == "mermaid":
            story.append(Spacer(1, 0.1 * cm))
            story.append(_draw_architecture(A4[0] - 3.4 * cm))
            story.append(Paragraph("<i>Figure — Architecture du pipeline CodeLens.</i>", styles["CLCaption"]))
            story.append(Spacer(1, 0.15 * cm))
        else:
            txt = "\n".join(code_lines)
            story.append(Preformatted(txt, styles["CLCode"]))
        code_lines = []
        code_lang = ""

    def _inline(text: str) -> str:
        # text is already escaped except we may have inserted tags
        while "**" in text:
            text = text.replace("**", "<b>", 1).replace("**", "</b>", 1)
        # inline code
        import re
        text = re.sub(r"`([^`]+)`", r'<font name="Courier" color="#0f172a">\1</font>', text)
        # simple italic *text* (not bullets)
        if text.startswith("*") and text.endswith("*") and len(text) > 2:
            text = "<i>" + text[1:-1].strip() + "</i>"
        return text

    # Cover page
    cover_title = "Rapport de projet"
    cover_sub = "CodeLens : Agent de compréhension de code Python"
    cover_meta: list[str] = []
    body_start = 0
    for idx, raw in enumerate(lines[:60]):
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
    story.append(Spacer(1, 3.4 * cm))
    story.append(Paragraph(escape(cover_title), styles["CLCoverTitle"]))
    story.append(Paragraph(escape(cover_sub), styles["CLCoverSub"]))
    story.append(HRFlowable(width="45%", thickness=1.2, color=colors.HexColor("#6366f1"), spaceBefore=8, spaceAfter=24, hAlign='CENTER'))
    for meta in cover_meta:
        story.append(Paragraph(escape(meta), styles["CLCoverMeta"]))
    story.append(Spacer(1, 0.8 * cm))
    story.append(PageBreak())

    in_cover = False
    for raw in lines[body_start:]:
        line = raw.rstrip()
        if line.startswith("```"):
            flush_figure(); flush_bullets(); flush_numbered(); flush_table(table_rows)
            if in_code:
                flush_code(); in_code = False
            else:
                in_code = True
                code_lang = line[3:].strip()
            continue
        if in_code:
            code_lines.append(line)
            continue
        if line.startswith("|"):
            flush_figure(); flush_bullets(); flush_numbered()
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                continue
            table_rows.append(cells)
            continue
        flush_table(table_rows)
        if not line.strip():
            flush_figure(); flush_bullets(); flush_numbered()
            continue
        if line.startswith("- "):
            flush_figure(); flush_numbered()
            bullets.append(line[2:].strip())
            continue
        if len(line) > 2 and line[0].isdigit() and ". " in line[:4]:
            # numbered list
            flush_figure(); flush_bullets()
            num_text = line.split(". ", 1)[1].strip() if ". " in line else line
            numbered.append(num_text)
            continue
        flush_bullets(); flush_numbered()

        if line.strip() == "---":
            flush_figure()
            story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#cbd5e1"), spaceBefore=4, spaceAfter=6))
            continue
        if line.startswith("<div") or line.startswith("</div>"):
            continue
        if line.startswith("# "):
            continue
        if line.startswith("## "):
            flush_figure()
            story.append(Spacer(1, 0.05 * cm))
            story.append(Paragraph(escape(line[3:].strip()), styles["CLSection"]))
            story.append(HRFlowable(width="100%", thickness=0.4, color=colors.HexColor("#e2e8f0"), spaceBefore=0, spaceAfter=4))
        elif line.startswith("### "):
            flush_figure()
            pending_heading = Paragraph(escape(line[4:].strip()), styles["CLSub"])
        elif line.startswith("> "):
            story.append(Paragraph(_inline(escape(line[2:].strip())), styles["CLSmall"]))
        elif line.startswith("![") and "](" in line and line.endswith(")"):
            alt = line[2 : line.index("](")]
            rel = line[line.index("](") + 2 : -1]
            img = report / rel
            img_flow = None
            if img.is_file():
                try:
                    im = Image(str(img))
                    avail_w = A4[0] - 3.4 * cm
                    max_h = 8.8 * cm
                    iw, ih = im.imageWidth, im.imageHeight
                    scale = min(avail_w / iw, max_h / ih, 1.0)
                    im.drawWidth = iw * scale
                    im.drawHeight = ih * scale
                    im.hAlign = 'CENTER'
                    img_flow = im
                except Exception:
                    img_flow = Paragraph(f"[Capture: {escape(rel)}]", styles["CLSmall"])
            else:
                img_flow = Paragraph(f"[Capture à ajouter: {escape(rel)}]", styles["CLSmall"])

            if pending_heading is not None:
                pending_figure = [pending_heading, Spacer(1, 0.05 * cm), img_flow]
                pending_heading = None
            else:
                flush_figure()
                story.append(Spacer(1, 0.05 * cm))
                story.append(img_flow)
        else:
            text = escape(line)
            text = _inline(text)
            # caption line (italic) after image
            if text.startswith("<i>") and text.endswith("</i>"):
                if pending_figure is not None:
                    pending_figure.append(Paragraph(text, styles["CLCaption"]))
                    flush_figure()
                else:
                    story.append(Paragraph(text, styles["CLCaption"]))
            else:
                flush_figure()
                story.append(Paragraph(text, styles["CLBody"]))

    flush_figure(); flush_bullets(); flush_numbered(); flush_table(table_rows); flush_code()

    pdf_path = report / "report.pdf"
    doc = SimpleDocTemplate(
        str(pdf_path), pagesize=A4,
        leftMargin=1.7 * cm, rightMargin=1.7 * cm,
        topMargin=1.4 * cm, bottomMargin=1.4 * cm,
        title=cover_title, author=AUTHORS,
    )
    doc.build(story, onFirstPage=on_cover, onLaterPages=on_page)
    return pdf_path


def build_report(results_dir: str | Path = "results", report_dir: str | Path = "report") -> dict[str, Path]:
    md = build_markdown(results_dir, report_dir)
    pdf = build_pdf(report_dir)
    return {"markdown": md, "pdf": pdf}
