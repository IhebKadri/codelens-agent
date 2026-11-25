# Guide d'explication — CodeLens Agent

> Objectif : permettre à un étudiant d'expliquer le projet à un enseignant en 5 minutes, puis de répondre aux questions techniques pendant une dizaine de minutes. Ce guide est volontairement pratique : il privilégie les faits vérifiables du dépôt aux formulations marketing.

---

## 1. Pitch oral de 5 minutes (à réciter)

> « CodeLens Agent est un outil de **compréhension de code Python** en quatre étapes.
>
> D'abord, on construit un **graphe déterministe** avec tree-sitter et NetworkX : fichiers, modules, classes, fonctions, imports, appels et héritage. Aucun LLM n'intervient : pour le même dépôt, on obtient le même graphe.
>
> Ensuite, un **agent LLM d'exploration** utilise sept outils — lire une fonction, lire un fichier, chercher des références, trouver les appelants ou les appelés, chercher des symboles, tracer un chemin d'appel — pour parcourir ce graphe et rédiger une documentation **du bas vers le haut** : fonction, puis module, puis sous-système, puis architecture.
>
> Troisièmement, un **vérificateur indépendant** relit chaque affirmation et exige une citation vers le code, avec un chemin relatif au dépôt. Il peut réécrire ou rejeter une affirmation non étayée.
>
> Quatrièmement, quand le dépôt évolue, on part d'un `git diff`, on identifie les nœuds modifiés, on calcule la fermeture des dépendances inverses, puis on ne régénère que la documentation concernée.
>
> Tout passe par **un seul routeur LLM** configuré en une ligne `CODELENS_LLM`, avec bascule Gemini/Groq gratuits, cache disque, retries, limite de débit et plafond d'appels. Le coût d'une exécution est donc borné : environ 12 appels en mode local rapide, 90 en mode complet.
>
> On évalue le système sur deux dépôts figés, **itsdangerous 2.2.0** et **pluggy 1.5.0**, avec 40 questions. Le dernier résultat réel complet donne une justesse de **0,600** et une fidélité de **0,836** pour **208 appels**. Le rapport est dans `report/report.md`. Ce chiffre n'est pas une promesse : il s'agit d'une mesure sur un protocole public, reproductible, avec ablations qui montrent ce qu'apporte chaque brique. »

---

## 2. Vocabulaire : bien distinguer les termes

| Notion | Définition générale | Exemple concret dans CodeLens |
|---|---|---|
| **IA générative** | Modèle qui produit du texte nouveau (résumé, explication, code). | Un modèle rédige la doc d'une fonction à partir de son code source. |
| **IA agentique** | Système où le modèle **choisit ses actions** et les enchaîne pour atteindre un objectif, au lieu d'un unique appel. | L'agent décide de lire `get_callers`, puis `read_function`, puis `trace_call_path` avant d'écrire. |
| **Agent LLM** | Le composant qui raisonne, décide et appelle les outils. | `codelens/agent` : boucle « observation → décision → outil → observation ». |
| **Outils** | Fonctions lisibles et bornées que l'agent appelle, jamais du code arbitraire. | `read_function`, `read_file`, `find_references`, `get_callers`, `get_callees`, `search_symbols`, `trace_call_path`. |
| **Boucle décisionnelle** | Répétition contrôlée : l'agent observe un résultat, choisit l'outil suivant, s'arrête quand il a assez d'éléments. | Explorer les appelants d'une fonction avant d'écrire la doc du module qui l'utilise. |
| **Mémoire / état** | Ce que le système retient entre deux étapes. | Le graphe NetworkX, les docs déjà produites (couche inférieure), le cache de prompts, et l'historique de la session UI. |
| **Budget** | Limite explicite sur les ressources consommées. | 12 appels en rapide, ~90 en complet, 1000 appels maximum par processus, 5 RPM par défaut, 240 s de cooldown. |

**Formulation-clé pour l'enseignant :** « Le LLM ne *connait* pas le dépôt, il le *visite* par des outils contraints, et un autre LLM vérifie ensuite ses dires. »

---

## 3. Architecture et correspondance des fichiers

```text
  Dépôt Python source
        │
        ▼
 [1] GRAPHE DETERMINISTE  ── tree-sitter + NetworkX (sans LLM)
        │  codelens/graph/  -> fichiers, modules, classes, fonctions,
        │                      imports, appels, héritage
        ▼
 [2] AGENT D'EXPLORATION  ── 7 outils, docs du bas vers le haut
        │  codelens/agent/     fonction -> module -> sous-système -> architecture
        │  codelens/docs/      mise en forme des documents
        ▼
 [3] VERIFICATEUR INDEPENDANT ── affirmation + citation + verdict
        │  codelens/verify/    réécrit ou rejette
        ▼
 [4] MISE A JOUR INCREMENTALE ── git diff -> nœuds -> dépendances inverses
           codelens/update/     -> régénération ciblée

  Routeur transverse : codelens/llm/  (1 ligne CODELENS_LLM, failover, cache, RPM, logs)
  Interface : codelens/ui/ (Streamlit loopback) • codelens/cli.py
  Evaluation : codelens/eval/ • protocol.yaml • results/full/metrics.json • codelens/reporting.py
  Support : codelens/workspace.py • codelens/reporting.py • tests/ • docs/CONTRACT.md • docs/CALL_BUDGET.md
```

**Table de correspondance rapide**

| Étape | Dossier principal | Ce qu'on peut montrer |
|---|---|---|
| 1. Graphe | `codelens/graph` | Nœuds et arêtes construits sans appel LLM |
| 2. Exploration | `codelens/agent`, `codelens/docs` | Journal des outils appelés, ordre bottom-up |
| 3. Vérification | `codelens/verify` | Citations repo-relative, verdicts |
| 4. Update | `codelens/update` | Diff → fermeture inverse → docs impactées |
| Routeur | `codelens/llm` | Config en une ligne, cache, limite, logs JSONL |
| Interface | `codelens/ui`, `codelens/cli.py` | UI guidée et commandes CLI |
| Qualité | `codelens/qa`, `codelens/eval` | Questions, ablations, métriques |

---

## 4. Pourquoi un graphe déterministe, et pourquoi c'est important

Le graphe est produit par **tree-sitter** (analyse syntaxique) et **NetworkX** (structure). Il ne dépend pas du modèle, ni de l'ordre des appels LLM.

Conséquences concrètes :

1. **Fidélité** : une citation « `module.py:42` » pointe vers du code réel, pas vers une invention du modèle.
2. **Reproductibilité** : le protocole d'évaluation est identifié par un hash, `994f8a5c197a236e` ; relancer le protocole compare les mêmes dépôts et les mêmes questions.
3. **Traçabilité des ablations** : si on retire le graphe (`no_graph`), on mesure précisément sa contribution aux métriques, sans que le reste change aléatoirement.
4. **Sécurité** : les lectures restent relatives au dépôt, avec plafond de 2 Mo par source et 2000 fichiers pour le graphe.

> À dire à l'enseignant : « La partie déterministe sert d'ancrage. Le LLM est autorisé à *interpréter*, pas à *inventer le terrain*. »

---

## 5. Comment l'agent explore, et pourquoi du bas vers le haut

L'agent reçoit un objectif (« documenter ce module ») et un petit jeu d'outils en lecture seule. Il observe, choisit l'outil suivant, puis s'arrête quand son budget ou sa collecte d'éléments est suffisant.

Exemple de séquence elliptique :

```text
search_symbols("parse") -> get_callers("parse") -> read_function("parse")
   -> trace_call_path("entry", "parse") -> rédaction de la doc "fonction"
   -> (une fois les fonctions documentées) rédaction de la doc "module"
```

La génération **bottom-up** (fonction → module → sous-système → architecture) est plus fiable qu'un unique appel « résume tout le dépôt », pour trois raisons :

- **Contexte borné** : une fonction tient dans la fenêtre du modèle ; un dépôt entier non.
- **Vérifiabilité locale** : chaque petite doc peut être confrontée à une citation précise avant d'être réutilisée comme contexte pour la couche supérieure.
- **Propagation d'erreurs réduite** : une affirmation hasardeuse sur une fonction est corrigée avant d'alimenter la doc du module.

Le mode par défaut de l'UI est le **complet rapide** : les mêmes 30 unités, les mêmes outils et le même vérificateur affirmé par affirmation, mais le travail LLM est groupé en environ **8 appels** (1 plan, 3 écritures, 3 vérifications, 1 question), soit environ 2 minutes à 5 RPM. Le mode **instantané** ne construit que le graphe et une page d'architecture (~2 appels) ; le mode **rapide** couvre 2 fonctions et 1 module (~12 appels) ; le **complet minutieux** conserve un appel par unité (~90 appels). L'évaluation figée, elle, est un protocole séparé et n'utilise aucun groupage (voir§9). Le curseur « requests per minute » de l'UI (5 par défaut) permet d'accélérer seulement si le quota gratuit le supporte.

Après une exécution, l'onglet **Ask** de l'UI n'est pas limité aux pages générées : il interroge aussi les symboles réels du graphe avec `search_symbols` et `read_symbol`. On peut donc poser une question sur une fonction non documentée sans relancer le pipeline. Chaque nouvelle question coûte un seul appel LLM ; une question répétée est servie par le cache disque. C'est la stratégie la moins coûteuse : un run rapide, puis autant de questions que nécessaire.

---

## 6. Vérification : affirmations, citations, verdicts — et limites

Le vérificateur (`codelens/verify`) est **indépendant** de l'agent qui a écrit le texte. Pour chaque affirmation, il exige une citation vers le code, sous forme de chemin **relatif au dépôt** (avec localisation). Il peut :

- **accepter** l'affirmation telle quelle ;
- **réécrire** une formulation inexacte mais réparable ;
- **rejeter** une affirmation non étayée.

**Limites à annoncer honnêtement :**

- Le vérificateur contrôle la **correspondance** entre texte et code, pas la vérité métier d'une bibliothèque externe.
- Il ne remplace pas une relecture humaine ni des tests d'exécution.
- Il ne garantit pas l'absence d'erreur sur du code non couvert par les outils (par exemple des effets indirects hors du graphe).
- La métrique *citation precision* mesure la qualité des citations, pas l'exhaustivité de l'analyse.

---

## 7. Mise à jour incrémentale depuis `git diff`

Quand le dépôt source change :

1. `git diff` fournit les fichiers et zones modifiés ;
2. ces changements sont projetés sur les **nœuds du graphe** (fonctions, classes, modules) ;
3. on calcule la **fermeture des dépendances inverses** : tout ce qui appelle ou importe un nœud modifié ;
4. seules les documentations de cette fermeture sont régénérées, puis revérifiées.

Intérêt : on évite de rejouer ~90 appels LLM pour une modification locale, tout en gardant cohérentes les docs qui référencent le code changé. Le cache disque (clé SHA-256 du prompt) évite en plus de repayer les prompts inchangés.

---

## 8. Le routeur LLM : une seule configuration, des garde-fous

Tout le projet passe par `codelens/llm/`. La configuration tient dans **une ligne `CODELENS_LLM`**, qui décrit la chaîne provider/modèle.

| Mécanisme | Détail vérifié |
|---|---|
| Failover | Gemini et Groq (paliers gratuits), bascule automatique si un fournisseur échoue |
| Cache | Disque, clé **SHA-256 du prompt** ; revalidation du cache |
| Résilience | Retries avec backoff, **cooldown 240 s** |
| Débit | Limiteur global sliding-window, **5 RPM par défaut** |
| Plafond | **1000 appels maximum par processus** |
| Sortie | Validation par **schéma JSON** ( évite les réponses mal formées ) |
| Traçabilité | Logs **JSONL par étape**, **redaction des secrets** |
| Tests | `mock/mock-v1` **uniquement pour les tests** ; refusé par la vraie UI et le vrai CLI |

À retenir : le budget n'est pas une estimation après coup, il est **imposé avant l'exécution**. C'est ce qui rend la démo reproductible et le coût prévisible.

---

## 9. Protocole d'évaluation et ablations

**Dispositif figé :** deux dépôts épinglés — **itsdangerous 2.2.0** et **pluggy 1.5.0** —, **40 questions**, protocole `994f8a5c197a236e`. Une baseline naïve sert de point de comparaison.

**Ablations :**

| Variante | Ce qu'on retire | Ce que cela mesure |
|---|---|---|
| `no_graph` | Le graphe déterministe | Apport de l'ancrage structurel et des citations |
| `no_exploration` | L'agent à outils | Apport de la visite active du code |
| `no_verifier` | Le vérificateur | Apport du contrôle des affirmations |

**Métriques :** accuracy, evidence hit, faithfulness, initial faithfulness, citation precision, nombre d'appels.

**Dernier résultat réel complet (`results/full/metrics.json`)** : accuracy **0,600**, evidence hit **0,600**, faithfulness **0,836**, citation precision **0,574**, calls **208**. Le rapport lisible est `report/report.md` et sa version PDF est `report/report.pdf` (4 pages). Les chiffres peuvent être régénérés avec `codelens reproduce` ; ils ne dépendent pas du fournisseur `mock`.

**Limites à mentionner :**

- Aucun modèle local n'est utilisé : les résultats dépendent des paliers gratuits Gemini/Groq.
- Les quotas gratuits varient ; le failover et le cache atténuent le problème sans le supprimer.
- CPU modeste : les étapes deterministes et l'analyse de gros dépôts peuvent être lentes.
- Les citations pointent vers des **copies locales épinglées** des dépôts, pas vers une version en ligne mutable.
- 40 questions sur deux petits dépôts ne constituent pas une preuve de généralisation à tout projet Python.

---

## 10. Commandes de démonstration

```bash
# Installation des commandes codelens / clagent
.venv\Scripts\pip install -e .

# Interface Streamlit (127.0.0.1:8501) — toutes les variantes fonctionnent
python -m codelens.cli ui
codelens ui
clagent ui

# Exécution locale rapide (~12 appels : 2 fonctions, 1 module, architecture)
codelens run --quick --repo /chemin/vers/mon-depot
clagent local --quick --repo /chemin/vers/mon-depot

# Source GitHub : clonage puis analyse en une seule commande
codelens run --quick --github https://github.com/owner/repo
codelens run --quick --github https://github.com/owner/repo --branch main --reclone
```

Dans l'UI guidée : choisir la source (dépôt local ou GitHub, **une seule fois**), choisir **quick** ou **full**, lancer, puis consulter directement les onglets **documentation**, **graphe**, **QA** et **fichiers**, et exporter en **ZIP**. Aucune navigation manuelle dans les fichiers n'est nécessaire.

Les clés saisies dans la sidebar restent **propres à la session** ; le projet **ne modifie jamais le `.env`**. Quand la source est une URL GitHub, les citations affichées pointent vers ce dépôt et cette branche ; pour une source locale, elles restent des libellés `fichier:lignes`.

Autres commandes utiles : `python -m codelens.cli analyze`, `document`, `site`, `ask`, `update`, `eval`, `estimate`, `probe`, `reproduce`.

---

## 11. Check-list de vérification en 10 minutes (pour l'enseignant)

| # | À vérifier | Où regarder |
|---|---|---|
| 1 | Le graphe se construit **sans appel LLM** | `codelens/graph`, logs d'exécution |
| 2 | Sept outils sont exposés à l'agent | `codelens/agent` |
| 3 | Les docs suivent l'ordre fonction → module → sous-système → architecture | `codelens/docs`, doc générée |
| 4 | Chaque affirmation vérifiée porte une citation relative au dépôt | `codelens/verify` |
| 5 | Un `git diff` ne régénère que les docs concernées | `codelens/update`, démo incrémentale |
| 6 | Une seule ligne `CODELENS_LLM` pilote tout | `codelens/llm` |
| 7 | Le cache évite un second appel pour un prompt identique | logs JSONL + cache disque |
| 8 | Le mode rapide reste ≈12 appels, le complet ≈90 | `docs/CALL_BUDGET.md`, sortie CLI |
| 9 | `mock/mock-v1` est refusé par l'UI/CLI réelle | tentative de config mock |
| 10 | Les métriques figées correspondent aux fichiers du dépôt | `results/full/metrics.json`, `codelens/eval/protocol.yaml` |
| 11 | L'UI écoute bien sur `127.0.0.1` et n'écrit pas le `.env` | `codelens/ui`, sidebar |
| 12 | Le rapport est en français, tient en 4 pages et ne contient pas d'avertissement `mock` | `report/report.md`, `report/report.pdf` |

**Question finale utile à poser à l'étudiant :** « Si je supprime le vérificateur, quelle métrique doit baisser en premier, et pourquoi ? » Réponse attendue : la *faithfulness* (et la précision des citations), mesurée par l'ablation `no_verifier`.
