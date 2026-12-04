# CodeLens — rapport de projet (4 pages)

*Agent de compréhension de code : graphe vérifié et documentation hiérarchique.*

## 1. Problème et utilisateurs

Comprendre un dépôt inconnu coûte du temps : les documents sont absents ou obsolètes et les outils de recherche ne relient pas les abstractions entre elles. CodeLens construit un graphe de code à partir de l'AST, puis une documentation en quatre niveaux dont chaque affirmation cite des lignes précises. Utilisateurs : développeurs rejoignant un projet, relecteurs, étudiants, et responsables de la maintenance qui doivent vérifier qu'une explication correspond encore au code.

## 2. Travaux connexes

DeepWiki (Cognition) génère des pages et des diagrammes d'architecture à partir d'un dépôt, mais sans vérification ligne par ligne des affirmations. RepoQA propose des questions sur de vrais dépôts et sert ici de modèle au protocole. Les outils comme Sourcegraph, Aider ou GitHub Copilot reposent surtout sur la récupération de fragments ; CodeQL et les analyseurs AST donnent une structure correcte mais pas de documentation sémantique. Notre contribution est la combinaison d'un graphe déterministe, d'un agent qui l'explore avec des outils, et d'un vérificateur indépendant, le tout reproductible avec des API gratuites.

## 3. Architecture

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

L'analyse (1) n'appelle jamais le LLM : elle produit fichiers, modules, classes, fonctions, imports, appels et héritages avec tree-sitter et NetworkX. L'agent (2) traite un nœud à la fois, choisit jusqu'à deux outils, puis rédige des affirmations structurées. Le vérificateur (3) reçoit l'affirmation et *uniquement* le code cité ; il confirme, réécrit ou rejette. Les mises à jour (4) partent de `git diff` et regénèrent les nœuds affectés et leurs dépendants. Tout appel passe par une seule abstraction : une ligne `CODELENS_LLM=...` fixe le fournisseur, le modèle et l'ordre de repli ; cache disque par empreinte du prompt, backoff exponentiel, limiteur global et journaux par étape sont partagés.

## 4. Jeux de données et protocole

Deux dépôts open source réels et épinglés, tous deux sous 50 fichiers Python : itsdangerous 2.2.0 (15 fichiers) et pluggy 1.5.0 (29 fichiers). 40 questions figées avant l'implémentation (32 sur le dépôt principal, 8 sur le second), avec réponses courtes et preuves `fichier:lignes`. Le protocole est figé ; son empreinte est `protocol_hash = 994f8a5c197a236e`. La justesse et la présence de la preuve sont calculées sans juge LLM ; la fidélité est la part des affirmations confirmées par le vérificateur.

## 5. Bases de comparaison et coût

Référence naïve : découpage des fichiers en segments de 3 200 caractères, un résumé par segment, puis les mêmes questions. Ablations : sans graphe (outils lexicaux sur les fichiers), sans exploration (une seule écriture par nœud), sans vérificateur. Budget calculé avant construction : 570 appels, marge de 10 % pour les reprises. Un appel unique de test (`python -m codelens.cli probe`) permet de lire les en-têtes de quota avant de lancer les longues exécutions.

## 6. Résultats et ablations

Le système complet est mesuré sur les 40 questions du protocole (32 sur le dépôt principal, 8 sur le second), alors que les ablations ne portent que sur les 32 questions du dépôt principal. Pour comparer à périmètre égal, la ligne `full (32 q)` restreint le système complet à ces 32 questions : les écarts ci-dessous sont calculés contre cette référence, pas contre le score global.

| Configuration | Questions | Justesse | Preuve trouvée | Fidélité | Appels | Appels API |
|---|---:|---:|---:|---:|---:|---:|
| full | 40 | 60.0 % | 60.0 % | 83.6 % | 208 | 52 |
| full (32 q) | 32 | 65.6 % | 71.9 % | 87.8 % | 208 | 52 |
| naive_baseline | 32 | 46.9 % | 40.6 % | n/a | 44 | 44 |
| no_graph | 32 | 50.0 % | 56.2 % | 93.7 % | 110 | 105 |
| no_exploration | 32 | 75.0 % | 65.6 % | 97.2 % | 84 | 51 |
| no_verifier | 32 | 65.6 % | 62.5 % | n/a | 84 | 47 |

Appels du système complet par étape : baseline_documentation : 0, documentation : 56, exploration : 56, qa : 40, verification : 56.

Fidélité avant vérification : 83.6 % ; après vérification : 83.6 %. Précision des citations : 57.4 %.
Le cache disque explique que peu d'appels API apparaissent : les appels logués incluent les réponses servies sans réseau lors des exécutions répétées.

Écart de chaque ablation par rapport à la référence à 32 questions (négatif = moins bon) — no_graph : -15.6 points de justesse (+5.9 points de fidélité); no_exploration : +9.4 points de justesse (+9.4 points de fidélité); no_verifier : +0.0 points de justesse.

## 7. Analyse des erreurs

- **q001** (fact) : attendu HMACAlgorithm ; obtenu « Signer uses the lazily‑loaded SHA‑1 algorithm (the _lazy_sha1 implementation) as ». Preuve : src/itsdangerous/signer.py:170.
- **q002** (fact) : attendu django-concat ; obtenu « Signer supports key derivation methods such as concat, django-concat, hmac, or n ». Preuve : src/itsdangerous/signer.py:122.
- **q003** (fact) : attendu sha1, hashlib.sha1, _lazy_sha1 ; obtenu « The default digest method of Signer is SHA-1. ». Preuve : src/itsdangerous/signer.py:114.

Les erreurs observées sont surtout des réponses trop générales sur des détails de contrôle (ordre des boucles, condition de compression) et des citations qui pointent au bon fichier mais à une plage trop large. Le vérificateur élimine les affirmations non étayées, mais ne peut pas inventer le détail manquant.

## 8. Limites

Les dépôts sont petits (moins de 50 fichiers) et les modèles gratuits plus faibles que les modèles payants : les chiffres ne se généralisent pas à de grands projets. Le ciblage de 16 fonctions et 10 modules par dépôt peut manquer le symbole recherché. tree-sitter couvre uniquement Python ; la résolution d'appels reste conservative et les appels dynamiques sont ignorés. Les métriques lexicales pénalisent les paraphrases correctes. Enfin, le fournisseur `mock` est réservé aux tests et n'a pas été utilisé pour ces résultats.

## 9. Reproduction

`python -m venv .venv && .venv\Scripts\pip install -r requirements.txt` puis `python -m codelens.cli reproduce`. Une seule ligne (`CODELENS_LLM=...`) change de fournisseur. Les clés réelles sont requises : sans clé, la commande échoue au lieu de produire des résultats `mock`.

*Rapport généré automatiquement à partir de `results/summary.json` — 4 pages.*
