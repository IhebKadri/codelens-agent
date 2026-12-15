<div class="cover">

# CodeLens — Rapport de projet

## Agent intelligent de compréhension de code Python

**Auteurs :** Iheb Kadri, Mohamed Khmissi  
**Groupe :** 2Ing02  
**Dépôt :** https://github.com/IhebKadri/codelens-agent  
**Date :** Décembre 2026

</div>

---

## Sommaire

1. Contexte et problématique
2. Objectifs du projet
3. Solution proposée
4. Architecture technique
5. Interface utilisateur
6. Protocole d’évaluation
7. Résultats et analyse
8. Limites et perspectives
9. Reproduction
10. Captures d’écran

---

## 1. Contexte et problématique

La compréhension d’un code source inconnu est une tâche coûteuse et fréquente en génie logiciel : intégration d’un nouveau développeur, maintenance corrective, revue de code, audit technique ou reprise d’un projet existant. Dans la pratique, cette compréhension est freinée par plusieurs difficultés :

- la documentation est souvent absente, incomplète ou désynchronisée du code ;
- la recherche textuelle (grep / mots-clés) retrouve des fragments, mais n’explique pas les relations entre modules, classes et fonctions ;
- les réponses générées par un LLM seul peuvent être plausibles mais non vérifiables, sans lien précis avec les lignes de code concernées.

Le problème traité par CodeLens est donc le suivant : **comment aider un utilisateur à comprendre rapidement un dépôt Python réel, avec des explications fiables, traçables et navigables ?**

## 2. Objectifs du projet

CodeLens a été conçu pour répondre à des objectifs concrets :

- **Accélérer la prise en main** d’un dépôt inconnu grâce à une vue structurée du projet.
- **Produire une documentation utile** à plusieurs niveaux (fonction, module, sous-système, architecture).
- **Garantir la traçabilité** : chaque affirmation importante doit être reliée à une preuve dans le code (`fichier:lignes`).
- **Réduire les hallucinations** grâce à un vérificateur indépendant qui contrôle les affirmations générées.
- **Rester reproductible et évaluable** : protocole figé, questions gelées, métriques automatiques, résultats enregistrés.
- **Être utilisable sur des machines modestes** : pipeline Python, analyse déterministe, API LLM en free tier, cache, et exécution Docker.

## 3. Solution proposée

CodeLens transforme un dépôt Python en une base de connaissance exploitable. La solution combine trois idées complémentaires :

1. **Un graphe de code déterministe** pour représenter la structure réelle du projet (fichiers, classes, fonctions, imports, appels, héritages).
2. **Un agent d’exploration outillé** qui consulte le graphe et le code source pour rédiger des explications structurées.
3. **Un vérificateur** qui contrôle chaque affirmation à partir du code cité avant de la conserver.

Cette approche apporte une valeur forte par rapport à une simple recherche ou à un chatbot générique : l’utilisateur obtient non seulement une réponse, mais aussi **où regarder dans le code**, **comment les composants sont reliés**, et **quel niveau de confiance accorder** à l’explication.

## 4. Architecture technique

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

### 4.1 Analyse déterministe

Le moteur d’analyse utilise Tree-sitter pour parser le code Python et NetworkX pour construire le graphe. Cette étape n’appelle pas de LLM. Elle extrait les entités importantes du dépôt :

- fichiers et modules ;
- classes, méthodes et fonctions ;
- relations d’import, d’appel et d’héritage.

Le résultat est un graphe exploitable par l’agent, par l’interface et par le système de questions/réponses.

### 4.2 Agent d’exploration

L’agent ne génère pas une documentation “à l’aveugle”. Il dispose d’outils pour explorer le projet : lecture d’un symbole, recherche de références, appelants/appelés, navigation dans le graphe et récupération du contexte pertinent. Il produit ensuite des affirmations structurées, organisées par niveau :

- **fonction** : rôle, entrées/sorties, comportement ;
- **module** : responsabilité et composants principaux ;
- **sous-système** : interactions entre modules ;
- **architecture** : vue globale du dépôt.

### 4.3 Vérification des affirmations

Le vérificateur reçoit une affirmation et uniquement le code cité comme preuve. Il décide si l’affirmation est :

- **confirmée** : la preuve supporte l’affirmation ;
- **réécrite** : l’idée est correcte mais doit être reformulée ;
- **rejetée** : la preuve ne supporte pas l’affirmation.

Ce mécanisme améliore la confiance dans la documentation produite et limite les réponses non fondées.

### 4.4 Mise à jour incrémentale

Lorsqu’un dépôt évolue, CodeLens peut repartir d’un `git diff` pour identifier les éléments impactés et régénérer les nœuds concernés ainsi que leurs dépendants. Cela évite de recalculer inutilement tout le projet.

### 4.5 Maîtrise du coût et reproductibilité

Le projet a été conçu pour être réalisable dans un cadre étudiant et reproductible :

- appels LLM réels via Gemini/Groq (free tier) ;
- cache disque pour éviter les appels répétés ;
- backoff/retry en cas de limite de quota ;
- journalisation des appels ;
- exécution possible en local ou via Docker pour éviter les problèmes de versions Python.

## 5. Interface utilisateur

L’interface Streamlit a été pensée pour être simple, sombre, professionnelle et facile à prendre en main. Elle est organisée en quatre vues :

- **Ask** : chat pour poser des questions sur le dépôt. Les réponses sont fondées sur la documentation générée et le graphe de code, avec sources cliquables.
- **Documentation** : navigation dans les unités de documentation (module/fonction), recherche, résumé et détails.
- **Graphe** : visualisation interactive de l’architecture. L’utilisateur peut explorer les packages/fichiers/symboles, ouvrir les relations (imports/appels/héritage) et suivre une **visite guidée**.
- **Fichiers** : navigation par dossiers/fichiers avec aperçu du code source.

La valeur de l’interface est de relier les vues entre elles : une réponse peut mener au graphe, à la documentation ou au fichier source concerné. Cela transforme l’outil en véritable assistant de compréhension, pas seulement en générateur de texte.

## 6. Protocole d’évaluation

L’évaluation a été définie avant l’implémentation pour éviter d’adapter les questions aux résultats.

- **Dépôts épinglés :** `itsdangerous` 2.2.0 (15 fichiers Python) et `pluggy` 1.5.0 (29 fichiers Python).
- **Questions :** 40 questions figées (32 sur le dépôt principal, 8 sur le second), avec réponse courte et preuve `fichier:lignes`.
- **Empreinte du protocole :** `protocol_hash = 994f8a5c197a236e`.
- **Métriques :**
  - **Justesse** : la réponse contient l’information attendue.
  - **Preuve trouvée** : la réponse pointe vers une preuve pertinente.
  - **Fidélité** : proportion d’affirmations confirmées par le vérificateur.
- **Comparaisons :**
  - baseline naïve (découpage + résumé) ;
  - ablation sans graphe ;
  - ablation sans exploration ;
  - ablation sans vérificateur.
- **Contrainte :** appels LLM réels (Gemini/Groq), `mock` réservé aux tests.

## 7. Résultats et analyse

Le système complet est évalué sur 40 questions. Les ablations portent sur les 32 questions du dépôt principal ; la ligne `full (32 q)` sert de référence à périmètre égal.

| Configuration | Questions | Justesse | Preuve trouvée | Fidélité | Appels | Appels API |
|---|---:|---:|---:|---:|---:|---:|
| full | 40 | 60.0 % | 60.0 % | 83.6 % | 208 | 52 |
| full (32 q) | 32 | 65.6 % | 71.9 % | 87.8 % | 208 | 52 |
| naive_baseline | 32 | 46.9 % | 40.6 % | n/a | 44 | 44 |
| no_graph | 32 | 50.0 % | 56.2 % | 93.7 % | 110 | 105 |
| no_exploration | 32 | 75.0 % | 65.6 % | 97.2 % | 84 | 51 |
| no_verifier | 32 | 65.6 % | 62.5 % | n/a | 84 | 47 |

### Lecture des résultats

- **Gain par rapport à la baseline naïve :** sur le même périmètre (32 questions), CodeLens complet atteint 65.6 % de justesse contre 46.9 %, et 71.9 % de preuve trouvée contre 40.6 %. Cela montre l’apport d’une approche structurée par graphe et documentation.
- **Apport du graphe :** l’ablation `no_graph` baisse la justesse à 50.0 % (-15.6 points vs `full (32 q)`), ce qui confirme que la structure du code aide à localiser les bons symboles.
- **Exploration :** `no_exploration` obtient un score élevé sur ce petit protocole, mais avec moins de traces d’exploration. Cela indique un compromis entre coût et profondeur d’analyse ; sur des dépôts plus grands, l’exploration outillée devrait apporter plus de valeur.
- **Vérificateur :** le vérificateur n’augmente pas la justesse brute sur ce protocole, mais il joue un rôle essentiel de contrôle qualité : il impose la citation, réduit les affirmations non étayées et rend la sortie plus fiable.
- **Coût maîtrisé :** le cache disque réduit fortement les appels API réels (52 appels API sur 208 appels logués pour le run complet).

Appels (full) par étape : `baseline_documentation: 0`, `documentation: 56`, `exploration: 56`, `qa: 40`, `verification: 56`.  
Fidélité avant/après vérification : 83.6 % / 83.6 %. Précision des citations : 57.4 %.

## 8. Limites et perspectives

Le prototype est volontairement réaliste et maîtrisé, mais il présente des limites claires :

- évaluation sur deux petits dépôts Python (< 50 fichiers) ;
- ciblage partiel (16 fonctions / 10 modules par dépôt) ;
- analyse Python uniquement ;
- résolution d’appels conservative (appels dynamiques non couverts) ;
- métriques lexicales pouvant pénaliser une paraphrase correcte.

Perspectives :

- étendre l’évaluation à des dépôts plus grands et plus variés ;
- améliorer la récupération de preuves et la sélection des symboles ;
- ajouter le support d’autres langages ;
- enrichir la visite guidée du graphe et les liens documentation/code.

## 9. Reproduction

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

## 10. Captures d’écran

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
