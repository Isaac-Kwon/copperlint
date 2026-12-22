---
translates: 11c0d743fe8a
---

# Démon et MCP pour les agents de codage

Le démon est un processus unique par utilisateur. Il héberge les sessions de carte (en direct, hors ligne ou en mode rapport seul), surveille les fichiers,
exécute des tâches (DRC, points de contrôle humains) et expose à la fois le tableau de bord et le serveur MCP.

```bash
copperlint serve [--port PORT] [--detach] [--idle-exit MIN] [--launch-url-on-console]
copperlint status      # shows the running daemon, never the token
copperlint stop
```

## Sécurité

Le démon écoute uniquement sur l'interface de bouclage (loopback). Les requêtes exigent un jeton Bearer propre à la session
(ou le cookie de connexion d'une fenêtre copperlint), et les en-têtes Host et Origin sont validés. Les données de la carte ne
sont envoyées nulle part ; le seul trafic sortant autorisé est destiné à un point de terminaison LLM que vous avez vous-même
configuré.

Les actions d'une personne (approuver l'intention, répondre à une étape d'assemblage, les boutons d'exécution du chat,
libérer les holds) n'acceptent que la connexion d'une fenêtre, jamais le jeton Bearer. Cela tient à l'écart les clients MCP
et les modèles du chat.

### Comment une fenêtre se connecte

Le démon ouvre lui-même la fenêtre, dans votre navigateur ou dans l'[application de bureau](desktop-app.md), avec un lien à usage unique valable une fois, pendant une
vingtaine de secondes. `copperlint app`, `copperlint view` et le bouton de KiCad ne font que demander une fenêtre au démon ;
la réponse dit s'il en a ouvert une, jamais le lien. Un programme qui détient le jeton Bearer (un agent de codage, un script)
peut donc faire apparaître une fenêtre, mais il n'obtient pas de connexion. Le démon ouvre au plus une fenêtre toutes les
2 secondes et six par minute.

Chaque fenêtre ouverte affiche un avis quand un autre navigateur se connecte (*New window login 3fa2c1d0, 14:02*), avec
*Sign out*. **Logins**, dans l'en-tête de la fenêtre (touche `a`), liste les connexions actives : leur provenance (ouverte
par copperlint, lien pour un autre navigateur, lien de la console du démon), leur début, leur dernière activité et le nombre
d'actions faites en tant que personne. *Sign out* met fin à une connexion aussitôt : sa requête suivante est refusée et son
flux d'événements se ferme. Un lien ouvert une deuxième fois affiche *This link was already used* ; la première connexion
reste, vérifiez donc la liste.

Pour connecter un autre navigateur (ces deux moyens sont pour vous, pas pour un agent) :

- *Link for another browser*, dans **Logins**, crée un lien à usage unique, valable deux minutes, et l'affiche dans cette
  fenêtre.
- `copperlint serve --launch-url-on-console` exécute le démon au premier plan d'un terminal et y affiche le lien de chaque
  fenêtre au lieu d'ouvrir un navigateur ; `copperlint status` et un bandeau dans la fenêtre l'indiquent. Un démon en
  arrière-plan (`--detach`, ou démarré par `copperlint app`) refuse cette option.

`copperlint app --print-url` et `--no-browser` ont été supprimés : un lien affiché est une connexion pour ce qui a lancé la
commande.

Ce que cela n'empêche pas : un programme qui tourne sous votre utilisateur sur cette machine peut encore intervenir. Il peut
lire le lien sur la ligne de commande du navigateur pendant son démarrage, prendre le cookie du navigateur ou exécuter une
copie modifiée du démon. Une telle connexion apparaît quand même dans **Logins** et dans le journal du démon, qui enregistre
chaque fenêtre ouverte et chaque connexion avec un court identifiant de connexion (jamais le code, le jeton, le cookie ni la
valeur CSRF). Le journal des étapes du plan garde cet identifiant sur chaque réponse d'assemblage donnée en tant que
personne.

## MCP

`copperlint mcp-stdio` communique en MCP sur stdio et relaie vers le démon (qu'il démarre sauf avec `--no-start`). Affichez la
configuration pour votre client avec :

```bash
copperlint mcp-config          # Claude Code command and generic JSON
copperlint mcp-config --http   # direct HTTP configuration with the current token
```

Pour Claude Code : `claude mcp add copperlint -- copperlint mcp-stdio`. Si `copperlint` n'est pas dans votre `PATH`,
enregistrez plutôt la commande qu'affiche `copperlint mcp-config` ; lancez-la dans l'environnement de copperlint (par
exemple `uv run copperlint mcp-config`) pour qu'elle désigne le Python de cet environnement.

### Quand la commande `claude` est introuvable

Dans Claude Code, `/mcp` reconnecte, active ou désactive des serveurs déjà enregistrés ; il ne peut pas en ajouter. Si
votre terminal ne trouve pas `claude` (par exemple si vous n'utilisez que l'extension VS Code), utilisez l'une de ces deux
méthodes :

- **La CLI incluse dans l'extension VS Code.** L'extension contient le programme `claude` dans son dossier, sous
  `resources/native-binary/`. Sous Windows, avec le dossier de la version la plus récente de l'extension :

  ```powershell
  & "$env:USERPROFILE\.vscode\extensions\anthropic.claude-code-<version>-win32-x64\resources\native-binary\claude.exe" mcp add copperlint -- <command printed by copperlint mcp-config>
  ```

  Le serveur est alors enregistré pour ce dossier de projet et votre compte seulement (la portée `local` par défaut de
  Claude Code).

- **Un fichier `.mcp.json`** dans le dossier du projet, contenant le JSON générique qu'affiche `copperlint mcp-config`.
  Au démarrage de la session suivante, Claude Code demande une fois s'il doit autoriser le serveur. Le fichier contient un
  chemin valable uniquement sur votre machine : ne le committez pas.

Ouvrez ensuite une nouvelle session Claude Code, ou choisissez copperlint dans `/mcp` et reconnectez-le. `/mcp` liste le
serveur et son état.

Le serveur propose 28 outils :

| Groupe | Outils |
| --- | --- |
| Sessions | `list_sessions`, `open_session`, `get_board_summary` |
| Lecture | `get_lint_report` (`violation` : une violation en détail), `get_components`, `get_pins`, `get_placement_map`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph` |
| Modification | `apply_actions` (`dry_run` : aperçu seulement), `apply_fix`, `transaction` (`op` : begin, commit, rollback, revert) |
| KiCad | `overlays` (`op` : render, clear), `select_in_kicad`, `export_copy` |
| Parcours et tâches | `get_flow`, `run_placer`, `run_drc`, `get_job`, `cancel_job`, `request_human_checkpoint` |
| Planification | `get_planner_context`, `propose_intent`, `get_assembly`, `assembly_step`, `propose_assembly` |

Les outils qui ne différaient que par un argument sont devenus un seul outil avec cet argument. Les anciens noms
(`get_violation`, `preview_actions`, `begin`, `commit`, `rollback`, `revert_to`, `render_overlays`, `clear_overlays`) ne sont plus listés,
mais un appel sous l'un d'eux fonctionne toujours avec ses anciens arguments : les prompts et scripts enregistrés continuent de marcher.

<a id="stage-tool-sets"></a>

### Jeux d'outils par étape

Un modèle choisit mieux dans une liste courte. copperlint peut ne donner à un client MCP que les outils d'une étape :
les outils communs (`list_sessions`, `open_session`, `get_board_summary`, `get_flow`, `get_job`, `cancel_job`,
`request_human_checkpoint`, `select_in_kicad`) plus ceux de son profil.

| Profil | Ajoute aux outils communs | `tools/list` |
| --- | --- | --- |
| `planner` | `get_lint_report`, `get_components`, `get_pins`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph`, `get_planner_context`, `propose_intent`, `get_assembly`, `propose_assembly` | 19 outils, 19.7 kB |
| `placer` | `get_lint_report`, `get_components`, `get_pins`, `get_facts`, `get_placement_map`, `get_assembly`, `apply_actions`, `apply_fix`, `transaction`, `overlays`, `run_placer`, `run_drc`, `export_copy` | 21 outils, 18.3 kB |
| `assembly` | `get_lint_report`, `get_components`, `get_assembly`, `assembly_step`, `propose_assembly`, `overlays`, `export_copy` | 15 outils, 15.7 kB |
| `all` (par défaut) | tous les outils | 28 outils, 29.3 kB |

La skill `copperlint-planner` a besoin de `planner`, `copperlint-placer` de `placer`, le prompt `assemble_board`
d'`assembly`, et `copperlint-flow` de `all` (ou de `dynamic`, voir plus bas).

Les jeux d'outils par étape sont désactivés tant que vous ne les activez pas : *Settings* dans la fenêtre copperlint,
*Stage tool sets for coding agents*, ou `stage_profiles` dans la section `[mcp]` de `config.toml`.

- `off` (par défaut) : chaque client voit tous les outils. Un client qui demande un profil reçoit quand même tous les
  outils ; les instructions du serveur le disent, et le journal du démon le dit une fois.
- `connect` : un client demande son profil à la connexion. Sans profil, il reçoit `all`.
- `dynamic` : comme `connect`, et un client qui ne demande aucun profil suit l'étape du parcours de sa carte :
  `planner` jusqu'à l'étape approve, `planner` et `assembly` à l'étape assemble, `placer` à partir de l'étape place et
  sur une carte terminée. Quand l'étape change, la réponse suivante du serveur à ce client commence par
  `notifications/tools/list_changed`, envoyée comme un court flux d'événements avant la réponse ; aucun flux ne reste
  ouvert. Un client qui n'accepte que du JSON voit la nouvelle liste à son prochain `tools/list`. Seuls ces clients
  reçoivent `tools.listChanged: true` dans les capacités du serveur.

Un client demande un profil ainsi :

```bash
claude mcp add copperlint-planner -- copperlint mcp-stdio --profile planner
copperlint mcp-config --profile placer          # la même chose pour les autres clients
```

En HTTP, c'est `/mcp?profile=planner`, ou l'en-tête `Copperlint-Profile: planner`. Un profil inconnu est refusé à la
connexion. L'appel d'un outil hors de la liste est refusé avec l'erreur `not_in_profile`, qui nomme le jeu d'outils du
client, celui qui contient l'outil et comment se connecter pour l'obtenir (`--profile placer`, ou `all` pour tous les
outils). Un ancien nom d'outil suit l'outil qu'il est devenu : `begin` est un appel de `transaction`, il fait donc
partie de `placer`. Un réglage modifié s'applique aux clients qui se connectent ensuite.

La fenêtre enregistre ses *Settings* dans `settings.json`, dans le dossier de données du démon. Une valeur enregistrée
là l'emporte sur la même clé dans `config.toml` :

```toml
[mcp]
stage_profiles = "connect"   # off | connect | dynamic

[chat]
stage_tools = true           # les jeux d'outils du chat IA, voir chat IA
```

`GET /api/v1/settings` liste les réglages et `POST /api/v1/settings` avec `{"values": {"mcp.stage_profiles":
"dynamic"}}` les modifie ; les deux n'acceptent que la connexion de la fenêtre.

Les agents n'optimisent que ce que le rapport mesure. `apply_actions` avec `dry_run: true` est un essai à blanc qui donne le
score avant et après ; sans lui, `apply_actions` applique une étape (une entrée dans l'historique d'annulation de KiCad) et
refuse un ensemble d'actions qui ferait augmenter le nombre de violations HARD, sauf instruction contraire ; `transaction`
`commit` annule toute la transaction si le nombre de violations HARD a augmenté. Les empreintes verrouillées ou figées ne sont jamais
déplacées, et une session hors ligne n'écrit que dans un nouveau dossier via `export_copy`.

Les outils de planification appartiennent à l'[agent planificateur](planner.md) : `get_planner_context` renvoie les composants, les fiches techniques et les questions ouvertes, et `propose_intent` écrit des entrées sourcées avec `status: proposed`, qui ne changent aucun résultat du lint tant qu'une personne ne les a pas approuvées. `get_project_docs`, `get_netgraph` et `propose_assembly` servent à établir le plan d'assemblage d'une grande carte ; voir [planifier une grande carte](planning.md).

## Variantes et carte de couleurs

`run_placer` avec `variants` (2 à 8) crée autant de candidats de placement pour la carte, ou pour un groupe avec la
portée `cluster`. Rien n'est appliqué. On les lit avec `get_assembly` et `kind: variants` : d'abord le tableau de
classement, puis les déplacements de chaque candidat par pages. La personne compare et choisit dans la fenêtre (voir les
[variantes de placement](variants.md)). Un agent ne choisit pas et n'envoie pas les déplacements d'un candidat par `apply_actions`. Il peut lancer, lister et
montrer les candidats et renvoyer la personne vers la fenêtre, où seule la personne choisit. Les aperçus de routage
tournent sur une copie et ne sont jamais appliqués.

La carte de couleurs **Where can it go?** est une fonction de la fenêtre, une question en lecture seule posée au daemon
pour un composant. Elle ne déplace rien. Un agent peut poser la même question avec `get_placement_map` (profil placeur). Voir
[placer un groupe à la main](hand.md#where-can-it-go).

## Prompts et skills

`get_flow` indique où en est la carte entre le schéma et la carte placée, et comment faire l'étape suivante ;
`run_placer` lance le placeur sur la carte ouverte en une seule étape annulable. Voir
[du schéma à la carte placée](flow.md).

Les tâches s'exécutent en arrière-plan. `get_job` accepte `wait_s` (0 à 60) : l'appel bloque jusqu'à ce que l'état ou l'étape de la tâche change, ou que le délai soit écoulé ; une tâche du placeur en cours renvoie `progress` (étape, candidats utilisés, secondes écoulées), si bien qu'un agent attend au lieu d'interroger en boucle. `cancel_job` arrête une tâche du placeur en cours au prochain contrôle de budget ; rien n'est appliqué et l'état est `cancelled`. `run_placer` accepte `time_cap_s` (1 à 600, 120 par défaut) : au plafond, le meilleur placement obtenu est appliqué et le résultat indique `time_capped`. Sans `mode`, il lance scratch quand plus de la moitié des pièces mobiles sont hors du contour de la carte, sinon improve, et le résultat dit lequel et pourquoi. `get_lint_report` avec `view: "summary"` répond en moins de 1 ko (compteurs par niveau et par règle, pièces hors du contour, les dix pièces avec le plus de constats) ; un `cursor` n'accepte aucun autre argument : pour changer un filtre, on repart sans curseur.

Le serveur propose aussi quatre prompts MCP. Un prompt est un modèle de texte qui indique à l'agent quels outils appeler et dans quel ordre ; il n'exécute rien lui-même. Dans Claude Code, ils apparaissent comme des commandes slash du serveur.

| Prompt | Rôle |
| --- | --- |
| `zero_to_placing` | Orchestrateur : fait passer la carte par les étapes à partir de là où elle en est, et s'arrête là où vous décidez. Voir [du schéma à la carte placée](flow.md). |
| `plan_board` | Planificateur : lit les composants et les fiches techniques et propose une intention de conception sourcée, soumise à votre approbation. Voir [agent planificateur](planner.md). |
| `assemble_board` | Exécutant : déroule le plan d'assemblage d'une grande carte cluster par cluster ; il ne modifie le plan qu'en scindant, fusionnant ou ignorant des clusters. Voir [assemblage par étapes](assembly.md). |
| `place_board` | Placeur : corrige les constats du rapport de lint par petites étapes annulables ; il exige une intention approuvée. Voir [agent placeur](placer-agent.md). |

Tous acceptent les arguments `session_id`, `board_path` et `focus`, tous facultatifs ; `zero_to_placing` accepte
aussi `plan_path`, un plan fait ailleurs, à fusionner sous forme d'entrées proposées.

Pour enseigner à Claude Code les mêmes flux de travail sous forme de skills, copiez les skills du dépôt dans votre dossier de skills :

```bash
copperlint install-skills              # copies skills/* to ~/.claude/skills
copperlint install-skills --print-dir  # shows the folder and exits
copperlint install-skills --force      # overwrite the files of skills that already exist
```

Les skills ne sont pas installés avec le paquet. Lancez `copperlint install-skills` une fois
(`uv run copperlint install-skills` dans l'environnement de copperlint), puis de nouveau avec `--force` après une mise à
jour pour obtenir les nouvelles versions. Claude Code lit le dossier des skills au démarrage d'une session : ouvrez donc
une nouvelle session après l'installation ; `copperlint-flow`, `copperlint-planner` et `copperlint-placer` apparaissent
alors parmi ses skills. Les skills appellent le serveur MCP, enregistrez-le donc aussi (voir plus haut).
