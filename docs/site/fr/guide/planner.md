---
translates: 223fd30cf867
---

# Agent planificateur

copperlint sépare le travail de layout en *planification* et *placement* (voir [pourquoi copperlint](../philosophy.md)). Le planificateur
est l'agent qui décide de ce dont la carte a besoin : il lit les faits du schéma et les fiches techniques, et écrit une
[intention de conception](intent.md) qu'une personne approuve. Le placeur, qui déplace les composants, intervient ensuite et travaille à partir de
ce que vous avez approuvé.

## Ce que fait le planificateur

1. Ouvre la carte (hors ligne, il n'écrit jamais votre fichier) et lit les composants, les fiches techniques enregistrées, les ébauches
   des proposeurs et les règles qui n'ont pas pu se prononcer.
2. Choisit les composants critiques : convertisseurs, références, régulateurs, horloges, connecteurs, circuits analogiques sensibles.
3. Vous demande d'ajouter la fiche technique de chacun, puis lit les pages consacrées au layout.
4. Transforme les recommandations en entrées : groupes, ancres, limites et contraintes par composant, et les sections de signaux mixtes
   (`data_converters`, `references`, `ground_domains`, `clocks`, `regulators`, ...). Chaque limite comporte une
   citation : le document, la page et un extrait copié de celle-ci. copperlint vérifie que l'extrait figure sur la page
   et contient le nombre, et refuse l'entrée dans le cas contraire.
5. Les écrit avec `status: proposed` et vous indique lesquelles approuver en premier et pourquoi.

Il n'approuve jamais, ne modifie jamais d'entrée approuvée, ne déplace jamais de composant et ne télécharge jamais de documents. Une valeur
que la fiche technique ne donne pas est laissée sous forme de question pour vous, ou marquée `(heuristic)` lorsqu'il ne s'agit que d'un choix
structurel ; les valeurs par défaut des règles restent en vigueur entre-temps.

Sur une grande carte (80 composants mobiles ou plus), le planificateur écrit aussi le plan d'assemblage : quels composants sont construits ensemble, dans quel ordre, et où sur la carte ils vont. Voir [planifier une grande carte](planning.md).

## Installer le skill

Le dépôt fournit un skill pour Claude Code (d'autres agents peuvent lire les mêmes fichiers). Le plus simple : dans la
fenêtre copperlint, ouvrez l'onglet **Agents**, appuyez sur *Connect a coding agent*, puis sur *Install the skills* et *Add
copperlint to Claude Code*. Depuis un terminal, installez-le dans votre dossier de skills :

```bash
copperlint install-skills            # copies skills/* to ~/.claude/skills
copperlint install-skills --print-dir
copperlint install-skills --dest DIR --force   # --force overwrites the files of a skill that exists
```

Un skill existant est ignoré, sauf avec `--force`. Le skill s'appelle
`copperlint-planner` ; il se déclenche sur des demandes telles que « plan this board », « propose design intent » ou « read the
datasheet for layout limits ».

## Connecter Claude Code

L'onglet Agents de la fenêtre le fait avec un bouton (voir plus haut). Depuis un terminal :

```bash
claude mcp add copperlint -- copperlint mcp-stdio
```

`copperlint mcp-config` affiche la configuration pour d'autres clients. Le serveur propose les outils de planification
(`get_planner_context`, `propose_intent`) et le prompt `plan_board`, qui accepte les arguments `session_id`,
`board_path` et `focus`. Dans Claude Code, `plan_board` apparaît comme une commande slash du serveur. Voir
[démon et MCP](daemon-mcp.md).

## Un premier prompt

Que KiCad soit ouvert ou fermé, dans le dossier de votre projet :

```text
Plan this board with copperlint: board.kicad_pcb. Start with the ADC and its reference.
List the critical parts and which datasheets you need; I will add them.
```

ou utilisez le prompt : `/mcp__copperlint__plan_board` avec `board_path` et `focus`. Ajoutez chaque fiche technique lorsqu'on vous la demande : dans l'onglet Flow de la
fenêtre, appuyez sur *Add datasheets*, puis sur *Add its PDF* à côté du composant et choisissez le fichier téléchargé. Depuis un terminal :

```bash
copperlint documents add ads1115.pdf --mpn ADS1115
```

## À quoi ressemble une bonne proposition

- Peu d'entrées, chacune avec une raison. Une limite citée diffère de la valeur par défaut de la règle pour une raison explicite.
- Chaque limite et chaque contrainte comportent des `citations` avec une page et un extrait que vous pouvez ouvrir et lire.
- Les rôles (broches du convertisseur, référence, domaines de masse, horloges) suivent le tableau des broches de la fiche technique, et pas seulement les
  noms de nets.
- Les suppositions sont étiquetées `(heuristic)` ; les valeurs manquantes sont listées comme informations à fournir au lieu d'être inventées.
- Le message final indique ce qu'il faut approuver en premier, ce qui est incertain et ce qui manque.

## Relire et approuver

La proposition est un fichier, par défaut `copperlint/design_intent.yaml` à côté de la carte. Les entrées proposées ne changent aucun
résultat du lint. Dans l'onglet Flow de la fenêtre, *Review and approve the plan* montre chaque entrée proposée avec sa
raison, les pages qu'elle cite et ce que la vérification a trouvé ; cochez ce qui vous convient et appuyez sur *Approve
selected*. Depuis un terminal :

```bash
copperlint intent check   --intent copperlint/design_intent.yaml --board board.kicad_pcb
copperlint documents cited --intent copperlint/design_intent.yaml --board board.kicad_pcb
copperlint intent approve --intent copperlint/design_intent.yaml --board board.kicad_pcb \
    --by "Your Name" limits/U1_REF_DECAP groups/BUCK
```

`documents cited` indique quelles entrées citent quelles pages, afin que vous puissiez ouvrir la page et lire l'extrait. Approuvez
ce qui vous convient ; modifiez ou supprimez le reste dans le fichier. Une fois des entrées approuvées, lancez le placeur (le
prompt `place_board`, la boucle MCP ou `copperlint place`), et le rapport juge la carte par rapport à elles.

Une session complète avec des sorties d'outils réelles se trouve dans le dossier `examples/planner/` du dépôt.
