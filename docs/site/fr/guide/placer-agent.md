---
translates: 0132d4de4797
---

# Agent placeur

copperlint sépare [la planification et le placement](../philosophy.md) : le planificateur décide de ce dont la carte a besoin et l'enregistre
sous forme d'intention de conception approuvée, et le placeur ne fait que déplacer des composants jusqu'à ce que le rapport du lint s'améliore. Le placeur n'a besoin d'aucun
jugement propre ; ce peut donc être le [placeur déterministe](placer.md), un agent de codage ou un petit modèle local.
Cette page traite des deux derniers : le skill **copperlint-placer** pour Claude Code, et `copperlint agent-place`, un
harnais qui permet à un modèle moins coûteux ou local de faire le même travail à travers un choix borné.

Les deux passent par le même [démon et les mêmes outils MCP](daemon-mcp.md) : chaque étape est donc prévisualisée, peut être annulée dans KiCad
et est jugée par le même rapport.

## Claude Code avec le skill

Le dépôt fournit un skill dans `skills/copperlint-placer/SKILL.md`. Il enseigne la boucle : se rattacher à une session, lire
le rapport en commençant par ce qui est corrigible, prévisualiser, appliquer avec `expected_state_hash`, regrouper les étapes dans une transaction, lancer
le placeur (`run_placer`) lorsque de nombreux composants sont loin de leur place, s'arrêter selon des critères clairs, et rendre compte. Il énumère aussi les pièges qui
ont fait perdre le plus de temps aux exécutions d'agents précédentes.

```bash
# once: give Claude Code the tools and the skill
claude mcp add copperlint -- copperlint mcp-stdio
mkdir -p ~/.claude/skills && cp -r skills/copperlint-placer ~/.claude/skills/
```

Demandez ensuite, par exemple : « Place the decoupling caps and clear the HARD findings on this board; the intent is approved. »
Le skill ne modifie jamais l'intention, les verrous ni le routage, et n'écrit jamais dans votre fichier de carte : les modifications en direct sont des commits KiCad que vous
pouvez annuler, et une session hors ligne écrit une copie distincte.

## Un modèle local ou moins coûteux avec `agent-place`

```bash
copperlint agent-place BOARD -o COPY [--hybrid] [--provider none|openai|anthropic] [--model NAME]
                       [--endpoint URL] [--api-key-env NAME] [--max-turns N] [--max-tokens N] [--wall-s S]
copperlint agent-place --session s1 [--provider ...]     # attach to a live (or offline) session
```

Le modèle n'écrit jamais de coordonnée et ne voit jamais d'outil dont il pourrait faire mauvais usage. À chaque tour, le harnais lit le rapport
et montre au modèle un état compact : la clé de score et les principaux constats corrigibles, chacun avec les corrections que copperlint
a lui-même énumérées.

```text
Turn 1 of 20. Score: HARD 6 (161.6 mm), SOFT 293.549. Lower is better.
Fixes:
[0] GROUP HARD HARD-OUTLINE 161.6 | move_inward C1 dx_mm=-28.501,dy_mm=0.0; move_inward C9 ...; +2 more
[1] HARD HARD-OUTLINE 28.5 | C1 pad copper extends 28.5 mm beyond the board edge. | move_inward C1 ...
[7] SOFT PROX-CRIT 134.425 | Put load cap C2 beside Y1 on the same side ... | place_adjacent C2 target_ref=Y1,...
Reply with {"choose": [indices]} or {"choose": "stop"}.
```

Le modèle répond par un numéro de correction, une courte liste (trois au plus, jamais deux qui déplacent le même composant) ou `stop`.
Toute autre réponse lui est renvoyée une ou deux fois avec la raison, puis l'exécution se termine. Le harnais fait le reste :

1. Il prévisualise les corrections choisies. Une étape n'est appliquée que si la clé de score s'améliore, comparée dans cet ordre : nombre de
   HARD, magnitude HARD, coût SOFT. Une étape qui ferait augmenter les HARD est toujours refusée.
2. Il applique l'étape dans une transaction avec le `state_hash` qu'il vient de lire, vérifie de nouveau le résultat et annule
   si la carte n'est pas meilleure que ce que la prévisualisation promettait.
3. Une correction rejetée n'est plus proposée tant qu'une étape n'a pas été appliquée, et l'exécution s'arrête après quatre rejets consécutifs.

L'exécution s'arrête aussi lorsque le modèle dit `stop`, lorsqu'il ne reste plus de correction (les constats SOFT sous `--min-cost`, 1.0 par défaut,
ne sont pas proposés), ou lorsqu'un budget est atteint : `--max-turns` (20), `--max-tokens` (60000, entrée plus sortie), `--wall-s` (600).
Le code de sortie est 1 s'il reste des constats HARD et 0 sinon.

### Fournisseurs et configuration

| Fournisseur | Format d'échange | À utiliser pour |
| --- | --- | --- |
| `none` (alias `mock`) | aucun réseau ; choisit toujours la correction 0 | les tests, et la référence qu'un vrai modèle doit battre |
| `openai` | `POST {endpoint}/chat/completions` compatible OpenAI | Ollama, LM Studio, vLLM, OpenAI |
| `anthropic` | Anthropic Messages `POST {endpoint}/v1/messages` | modèles Claude |

Les options l'emportent sur les variables d'environnement. La clé d'API n'est jamais une valeur d'option ni une entrée de fichier : vous indiquez le **nom** de
la variable d'environnement qui la contient.

| Option | Variable | Valeur par défaut |
| --- | --- | --- |
| `--provider` | `COPPERLINT_AGENT_PROVIDER` | `none` |
| `--endpoint` | `COPPERLINT_AGENT_ENDPOINT` | `http://127.0.0.1:11434/v1` (openai), `https://api.anthropic.com` (anthropic) |
| `--model` | `COPPERLINT_AGENT_MODEL` | obligatoire pour un vrai fournisseur |
| `--api-key-env` | `COPPERLINT_AGENT_API_KEY_ENV` | aucune pour openai ; `ANTHROPIC_API_KEY` pour anthropic |

Exemple avec [Ollama](https://ollama.com), après `ollama pull qwen2.5:14b-instruct` :

```bash
export COPPERLINT_AGENT_PROVIDER=openai
export COPPERLINT_AGENT_ENDPOINT=http://127.0.0.1:11434/v1
export COPPERLINT_AGENT_MODEL=qwen2.5:14b-instruct
copperlint agent-place my.kicad_pcb -o my.agent.kicad_pcb --max-turns 15
```

LM Studio utilise `http://127.0.0.1:1234/v1` ; un serveur vLLM utilise le `--port` que vous lui avez donné, avec `/v1`. Un modèle qui
raisonne longuement peut exiger d'augmenter `--max-tokens`. Les requêtes ne sont pas envoyées en streaming ; les requêtes compatibles OpenAI utilisent une température de 0.

### Mode hybride

```bash
copperlint agent-place my.kicad_pcb -o my.agent.kicad_pcb --hybrid --place-mode scratch --seed 1
```

`--hybrid` exécute d'abord le placeur déterministe (le même code que `copperlint place` ; son résultat va dans
`COPY.place.json`), ouvre le résultat comme session et laisse le modèle peaufiner ce qui reste. Utilisez-le lorsque la carte est
loin d'être placée : le solveur déplace beaucoup de composants à peu de frais et le modèle n'a que quelques choix à faire. `--place-mode`,
`--seed` et `--place-budget` configurent le placeur. Le mode hybride exige un `BOARD` hors ligne.

### Ce qui est envoyé, et où

| Données | Destination | Remarques |
| --- | --- | --- |
| Fichier de carte, intention, rapport du lint | le démon local (`127.0.0.1`) | comme pour tous les outils copperlint |
| L'état montré au modèle (score, noms de règles, références de composants, indications, texte des corrections) | **uniquement** le point de terminaison que vous avez configuré | affiché sur stderr avant l'exécution ; un point de terminaison distant doit utiliser https |
| Clé d'API | le point de terminaison, dans un en-tête de requête | lue dans la variable que vous avez nommée ; jamais journalisée ni écrite |
| Sortie | `COPY` et le journal, à côté | la carte source n'est jamais écrite ; les sessions en direct ne changent que par des commits KiCad |

Ni le fichier de carte ni la netlist ne sont envoyés : le modèle voit la liste numérotée des corrections, pas la carte. Avec `--provider none`, rien ne quitte la machine.

### Lire le journal

Chaque exécution écrit un journal JSON Lines à côté de la copie (`COPY.agent.jsonl`, ou `--log PATH` ; pour une session en direct, la
valeur par défaut est `copperlint-agent-place.jsonl` dans le dossier courant). C'est le relevé de « ce qui a été envoyé ».

| Enregistrement | Champs |
| --- | --- |
| `run` (premier) | fournisseur, modèle, point de terminaison, mode, hybride, budgets |
| `turn` (un par appel au modèle) | `turn`, `state_hash`, `score`, `options` (combien de corrections ont été proposées), `sent` (la requête : URL, noms des en-têtes et corps JSON exact), `reply` (le texte du modèle), `tokens`, `picks`, `outcome`, et pour une étape les scores `preview` et `after` |
| `end` (dernier) | raison de l'arrêt, tours, étapes appliquées et rejetées, réponses inutilisables, tokens, durée, score de début et de fin, `solver` (hybride) |

`outcome` vaut `applied`, `rejected` (avec `why`), `invalid` (la réponse n'a pas pu être utilisée), `stop` ou
`provider_error`. Un résumé rapide :

```bash
python -c "import json,sys; [print(r['turn'], r['outcome'], r.get('why','')) for r in map(json.loads, open(sys.argv[1])) if r['kind']=='turn']" my.agent.kicad_pcb.agent.jsonl
```

Le journal contient des références de composants et du texte de règles issus de votre carte. Il reste sur votre disque ; supprimez-le lorsque vous avez terminé.

## Comparer les variantes

`scripts/bench_placer_arms.py` exécute trois variantes sur les cartes versionnées et sur des copies dégradées (petits composants déplacés hors du
contour) : le solveur seul, la boucle seule et l'hybride. Il enregistre la clé de score, les étapes, les tours, les tokens et la durée
dans `bench/results/local/placer_arms.jsonl` (ignoré par git) et affiche un tableau. Par défaut, le fournisseur est `none` :
il s'exécute donc hors ligne et la variante boucle est la référence « toujours la correction 0 ». Pour essayer un modèle, indiquez les options explicitement :

```bash
python scripts/bench_placer_arms.py --provider openai --model qwen2.5:14b-instruct
```

Un modèle ne justifie sa place que s'il bat cette référence sur les mêmes cartes et avec la même clé de score.

## Voir aussi

- [Pourquoi copperlint](../philosophy.md) : la séparation entre planificateur et placeur.
- [Placeur](placer.md) : le placeur déterministe.
- [Démon et MCP](daemon-mcp.md) : les outils que les deux voies utilisent.
