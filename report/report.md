# CodeLens — Rapport de projet

**Auteurs :** Iheb Kadri, Mohamed Khmissi  
**Groupe :** 2Ing02

*Agent de compréhension de code Python : graphe déterministe, documentation vérifiée et QA fondée sur les sources.*

## 1. Problème

Comprendre un dépôt inconnu prend du temps : la documentation est souvent absente ou obsolète, et la recherche textuelle ne relie pas facilement les modules, appels et responsabilités.
CodeLens analyse un dépôt Python, construit un graphe de code, génère une documentation hiérarchique avec citations de code, puis répond aux questions en s’appuyant sur ces sources.

## 2. Architecture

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

- **Analyse déterministe :** extraction des fichiers, modules, classes, fonctions, imports, appels et héritages. Aucun appel LLM.
- **Agent :** explore le graphe avec des outils puis rédige des affirmations structurées (fonction, module, sous-système, architecture).
- **Vérificateur :** reçoit l’affirmation et uniquement le code cité ; il confirme, réécrit ou rejette.
- **Mise à jour :** régénère les nœuds affectés par un `git diff` et leurs dépendants.
- **Interface :** UI Streamlit sombre avec chat Ask, documentation navigable, graphe interactif (visite guidée) et vue fichiers.

## 3. Protocole d’évaluation

- **Dépôts épinglés :** `itsdangerous` 2.2.0 (15 fichiers Python), `pluggy` 1.5.0 (29 fichiers Python).
- **Questions :** 40 questions figées avant l’implémentation (32 dépôt principal, 8 second dépôt), avec réponse courte et preuve `fichier:lignes`.
- **Protocole figé :** `protocol_hash = 994f8a5c197a236e`.
- **Métriques :** justesse, preuve trouvée, fidélité (affirmations confirmées par le vérificateur). Justesse/preuve calculées sans juge LLM.
- **Comparaisons :** baseline naïve (chunks + résumé) et ablations `no_graph`, `no_exploration`, `no_verifier`.
- **Contrainte :** appels LLM réels via Gemini/Groq (free tier), cache disque, backoff, journalisation ; `mock` réservé aux tests.

## 4. Résultats

Le système complet est évalué sur 40 questions. Les ablations portent sur les 32 questions du dépôt principal ; `full (32 q)` sert de référence à périmètre égal.

| Configuration | Questions | Justesse | Preuve trouvée | Fidélité | Appels | Appels API |
|---|---:|---:|---:|---:|---:|---:|
| full | 40 | 60.0 % | 60.0 % | 83.6 % | 208 | 52 |
| full (32 q) | 32 | 65.6 % | 71.9 % | 87.8 % | 208 | 52 |
| naive_baseline | 32 | 46.9 % | 40.6 % | n/a | 44 | 44 |
| no_graph | 32 | 50.0 % | 56.2 % | 93.7 % | 110 | 105 |
| no_exploration | 32 | 75.0 % | 65.6 % | 97.2 % | 84 | 51 |
| no_verifier | 32 | 65.6 % | 62.5 % | n/a | 84 | 47 |

**Lecture rapide :**
- Le système complet dépasse la baseline naïve sur la justesse (+18.7 pts) et la preuve (+31.3 pts) à périmètre comparable.
- `no_graph` dégrade la justesse (-15.6 pts vs `full (32 q)`), ce qui montre l’utilité du graphe.
- `no_exploration` score plus haut ici, mais avec moins de traces d’exploration : compromis coût/rigueur à confirmer sur plus de dépôts.
- Le vérificateur n’augmente pas la justesse sur ce petit protocole, mais impose la discipline de citation et filtre les affirmations non étayées.

Appels (full) par étape : `baseline_documentation: 0`, `documentation: 56`, `exploration: 56`, `qa: 40`, `verification: 56`.
Fidélité avant/après vérification : 83.6 % / 83.6 %. Précision des citations : 57.4 %.

## 5. Limites

- Évaluation limitée à deux petits dépôts Python (< 50 fichiers) : non généralisable aux grands projets.
- Ciblage partiel (16 fonctions / 10 modules par dépôt) : certains symboles peuvent être manqués.
- Analyse Python uniquement (Tree-sitter) ; résolution d’appels conservative, appels dynamiques ignorés.
- Métriques lexicales : une paraphrase correcte peut être pénalisée.
- Modèles free-tier moins robustes que des modèles payants.

## 6. Reproduction

**Option Docker (recommandée, environnement identique sur toute machine) :**

```bash
docker compose up --build
# UI : http://localhost:8501
```

**Option Python local (3.10–3.13) :**

```bash
python -m venv .venv
# Windows
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\pip install -e .
# Linux/macOS
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -e .
```

Configurer une clé LLM (`GEMINI_API_KEY` ou `GROQ_API_KEY`) puis lancer :

```bash
python -m codelens.cli reproduce
# ou via Docker
docker compose run --rm cli reproduce
```

Sans clé réelle, la commande échoue (pas de résultats `mock`).

## 7. Captures d’écran

### Écran d’accueil
![Écran d’accueil](screenshots/homescreen.png)

### Exécution sur un dépôt
![Exécution sur un dépôt](screenshots/repo-run.png)

### Interface Ask
![Interface Ask](screenshots/ask.png)

### Documentation
![Documentation — vue d’ensemble](screenshots/doc1.png)

![Documentation — détail d’un symbole](screenshots/doc2.png)

### Graphe interactif
![Graphe — vue architecture](screenshots/graph1.png)

![Graphe — détails et relations](screenshots/graph2.png)

### Visite guidée du graphe
![Graphe — visite guidée](screenshots/guided-tour.png)
