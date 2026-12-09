---
translates: 176c981f4903
---

# Planifier une grande carte avec un LLM

Une carte de 80 composants mobiles ou plus est placée par étapes : l'[assemblage par étapes](assembly.md) place d'abord de
petits groupes de composants, puis les blocs qu'ils forment, puis le reste. Quels composants forment un groupe, dans quel
ordre les groupes se posent et où sur la carte ils vont, c'est le *plan d'assemblage*. Un planificateur LLM l'écrit :
Claude Code (ou un autre agent de codage) via MCP, ou le chat IA de la fenêtre copperlint dans le rôle *Planner*. Cette
page décrit comment le planificateur procède, pour que vous sachiez quoi demander et quoi vérifier.

Le plan est un fichier, `copperlint/assembly.yaml`. Ce n'est pas une [intention de conception](intent.md) : il n'a pas
besoin d'approbation, ne change aucun résultat du lint et n'écrit jamais le fichier de la carte. Il indique seulement à
l'exécution de l'assemblage où chercher. Le lint continue de juger si un composant est trop loin de son CI.

## Avant de commencer

- **Claude Code.** Connectez-le et installez les skills (voir [démon et MCP](daemon-mcp.md)). Le skill
  `copperlint-planner` suit la procédure ci-dessous. Si les [jeux d'outils par étape](daemon-mcp.md#stage-tool-sets)
  sont activés, connectez Claude Code avec le profil `planner`.
- **Le chat dans la fenêtre.** Choisissez le rôle *Planner* (voir [chat IA](ai-chat.md)). Le plan d'une grande carte
  demande un long contexte (32 k jetons ou plus) ; un modèle hébergé comme l'API Claude s'en tire mieux qu'un petit
  modèle local.
- **Vos documents.** Placez les notes de conception, le README et les fiches techniques des composants principaux dans
  le dossier du projet (ou ajoutez les fiches techniques avec *Add datasheets*). Le planificateur les lit ; plus il sait
  à quoi sert chaque composant, meilleur est le regroupement.

Une première demande peut être aussi courte que ceci :

```text
Make the assembly plan for board.kicad_pcb with copperlint. Read the project notes first.
The input BNCs are on the right edge and the USB connector is on the left edge.
```

## La procédure

Le planificateur regroupe les composants d'après les documents et la netlist, jamais d'après l'endroit où ils se trouvent
actuellement. Si les composants sont posés au hasard (comme après *Update PCB from Schematic*), dites-le-lui : voir
[quand les composants sont n'importe où](#when-the-parts-sit-anywhere).

### 1. Lire les documents du projet

`get_project_docs` lit les documents du dossier de projet de la carte : fichiers Markdown, texte, reStructuredText,
AsciiDoc, HTML et PDF (le texte des PDF demande le paquet `pypdf`). Appelé sans argument, il les liste. `query` les
parcourt et renvoie les sections correspondantes, `section` lit une section, et `path` lit un fichier ou filtre la liste
par un motif tel que `docs/*.md`. Les dossiers cachés, les dossiers de sauvegarde et tout ce qui se trouve sous un
dossier `private` ne sont jamais listés ni lus. Les fichiers sont lus sur votre machine ; seul ce que l'outil renvoie
parvient au modèle du planificateur.

La recherche est une simple correspondance de texte : le planificateur cherche donc dans la langue des documents (par
exemple « decoupling » et « 디커플링 ») et lit les sections trouvées plutôt que des fichiers entiers. Si un agent a aidé
à concevoir le circuit, il sait déjà à quoi sert chaque composant et doit s'en servir.

### 2. Lire le graphe de la netlist

`get_netgraph` présente la netlist sous forme de groupes de composants, sans lire les positions des composants :

| Vue | Contenu |
| --- | --- |
| `summary` | l'arborescence des feuilles de schéma, les rails d'alimentation et leur sortance (fan-out), les limites en vigueur, la taille de la carte et sa boîte englobante `box_mm` |
| `text` | par feuille, chaque composant maître (un CI ou un connecteur) avec les composants associés : condensateurs de découplage par rail et broche, composants de régulateur, quartz, résistances de rappel, composants série, protections ; et ses liens vers les autres maîtres. `~medium` et `~low` signalent une supposition |
| `clusters` | des groupes suggérés de maîtres fortement liés, un point de départ à nommer et à modifier |
| `blocks` | le même graphe entre les groupes du planificateur |
| `check` | la vérification du plan (étape 6) |

### 3. Regrouper par fonction

Le planificateur écrit un *bloc* par fonction : une voie, un convertisseur avec sa référence de tension et son driver, une section
d'alimentation, un connecteur avec sa protection. Les blocs peuvent contenir des groupes plus petits. Un groupe sans
sous-groupe est une *feuille*, en général un CI avec les composants associés. Gardez l'arbre peu profond :
deux ou trois niveaux suffisent, sauf si la fonction en demande plus.

L'exécution construit chaque feuille d'un seul tenant, puis chaque bloc à partir de ses feuilles, et pose chaque bloc de
premier niveau sur la carte comme un bloc rigide. Un bloc de premier niveau doit donc tenir sur la carte ; quand il
est trop large, faites de ses sous-blocs des blocs de premier niveau et gardez-les côte à côte dans `order` (l'ordre dans
lequel l'exécution les place).

Le planificateur n'a pas besoin de nommer chaque petit composant. Il met les composants associés d'une fonction
(condensateurs, résistances) dans les `members` propres du bloc, et le *remplissage* les déplace dans la bonne feuille
(étape 7). Chaque composant doit se trouver dans un groupe ou figurer dans `unassigned_ok` avec une raison (un trou de
fixation, un logo). Les composants qui ne rentrent dans aucun de ces deux cas sont signalés comme *non assignés* et placés en
dernier.

<a id="4-give-groups-a-region"></a>

### 4. Donner une région aux groupes

Une région est une zone de la carte pour un groupe : un coin, un tronçon le long d'un bord, une bande le long de tout un
bord, ou un polygone quelconque. Une région contraint le groupe qui la nomme ainsi que tous ses sous-groupes : à chaque étape,
l'exécution garde la zone d'encombrement (courtyard) de chaque composant à l'intérieur. Les régions sont mesurées à
partir de la boîte englobante du contour de la carte, dans les coordonnées de KiCad en mm (y croît vers le bas ; `top`
est donc le bord que l'on voit en haut dans KiCad).

| Forme | Zone |
| --- | --- |
| `corner: top_left`, `width_mm`, `depth_mm` | une zone rectangulaire dans ce coin (`top_right`, `bottom_left`, `bottom_right` aussi) |
| `edge: bottom`, `at: left`, `length_mm`, `depth_mm` | une zone rectangulaire le long d'un bord, à partir d'une de ses extrémités |
| `edge_band: {edge: right, depth_mm: 40}` | une bande de 40 mm de profondeur le long de tout le bord ; `from_pct` et `to_pct` la limitent à un tronçon du bord |
| `polygon_mm: [[x, y], ...]` | un polygone quelconque |

Le planificateur ne fixe des régions que d'après ce que vous indiquez du plan d'implantation (quel connecteur va sur quel bord,
où se trouve la section analogique) ; il n'invente pas de zones de la carte. Dans ce cadre, il sépare l'analogique du
numérique et met un convertisseur à la frontière entre les deux. Une région doit être assez grande pour ce qu'elle
contient ; la vérification du plan signale quand elle ne l'est pas.

### 5. Écrire une voie répétée une seule fois

Une carte à deux voies identiques ou plus a chaque composant en plusieurs exemplaires. Le planificateur écrit la première
voie en entier et déclare les autres comme *miroirs* : `{id: ch2, mirror: {of: ch1}}`. copperlint trouve le composant
correspondant de chaque membre : par défaut le même symbole dans une autre instance de la même feuille hiérarchique ;
sinon par un décalage de référence (`offset: 100` transforme `R301` en `R401`) ou par un `map` explicite. Un composant
sans correspondance est signalé comme une erreur, par son nom, et le rapport de `propose_assembly` liste chaque paire, ce
qui vous permet de les vérifier.

### 6. Vérifier le plan

Appelé avec `view: check` et le plan, `get_netgraph` indique pour chaque groupe sa taille, sa surface (en part de la
carte ou de sa région) et la force de ses liens avec les autres groupes (le poids de coupe des nets), et signale ce qui
peut clocher :

| Indicateur | Signification |
| --- | --- |
| `parts>N` | une feuille avec trop de composants pour être construite efficacement d'un seul tenant |
| `own>N` | un bloc avec trop de composants propres, hors de toute feuille |
| `wide` | un bloc de premier niveau plus large que ce que la carte permet |
| `over_region` | les groupes d'une région demandent plus de surface qu'elle n'en a |
| `misplaced` | un composant plus fortement lié à un autre groupe qu'au sien |
| `apart` | un composant placé dans un autre groupe que le CI qu'il sert |
| `lone`, `deep` | une feuille avec un seul composant ; un arbre plus profond que nécessaire |

La vérification est un conseil, pas une barrière. Quand les documents appuient un choix que la vérification signale, le
planificateur le garde et en donne la raison : un `reason` sur le membre, ou une ligne `ack: C12 reason` dans la note du
groupe. La vérification le considère alors comme acquitté.

### 7. Proposer le plan

`propose_assembly` avec `start: planner` et le plan écrit `copperlint/assembly.yaml` en un seul appel. Le planificateur
envoie d'abord l'appel avec `dry_run: true` : la réponse liste d'un coup tous les problèmes du plan, les composants non
assignés et un rapport de ce que le remplissage a fait. Après correction des problèmes, il envoie le même appel sans
`dry_run`.

Le *remplissage* (activé par défaut) forme les petites feuilles à l'intérieur des groupes du planificateur : il met avec
leur CI les condensateurs de découplage, les composants d'entrée et de sortie de régulateur et les composants sur des
broches dédiées. Il ne travaille qu'à l'intérieur d'un groupe et ne sort jamais un composant du groupe où le
planificateur l'a mis. Avec `fill: graph`, il ajoute aussi les composants que le graphe de la netlist désigne comme
associés à un CI, quand il en est assez sûr (pas une supposition `~low`) et que la feuille a la place.

### 8. Laisser des notes plutôt qu'attendre

Quand les documents ne disent rien (quel bord, l'ordre des connecteurs, un composant qui semble manquer), le
planificateur ne s'arrête pas pour demander. Il fait le choix le plus probable et l'écrit dans la `note` du groupe, avec
un marqueur qui permet de la retrouver :

| Marqueur | Usage |
| --- | --- |
| `assume: ...` | un choix qu'il a fait, avec la raison |
| `ask: ...` | une question pour vous |
| `change: ...` | un changement qu'il ne peut pas faire lui-même, comme un composant à ajouter au schéma |
| `ack: REF reason` | un avertissement de la vérification qu'il garde volontairement |

La vérification du plan liste chaque ligne `assume:`, `ask:` et `change:`. Lisez-les avant l'exécution, ou répondez-y et
laissez le planificateur modifier le plan.

### 9. Passer la main et exécuter

Le planificateur termine par un court résumé : le fichier, les groupes, ses hypothèses et ses questions. Relire le plan
dans la fenêtre est facultatif et l'exécution ne l'attend jamais. Lancez l'exécution avec le prompt `assemble_board`, le
rôle *Assembler* du chat ou l'onglet Assembly de la fenêtre (voir [assemblage par étapes](assembly.md)). Les changements
ultérieurs passent par les opérations d'édition de `propose_assembly`, jusqu'à 200 par appel, vérifiées ensemble :
toutes s'appliquent ou aucune.

## Un exemple

Une esquisse pour un enregistreur de données à deux voies imaginaire : un connecteur USB sur le bord gauche, deux voies
d'entrée analogiques identiques avec des connecteurs BNC sur le bord droit, une section d'alimentation dans le coin
inférieur gauche, et un microcontrôleur avec son quartz. Le plan d'implantation (bords et coin) est défini par l'utilisateur ; les
références sont inventées pour l'exemple.

```yaml
order: [usb, power, ch1, ch2, mcu]
regions:
  - {id: usb_edge, domain: digital, edge: left, at: top, length_mm: 30, depth_mm: 15}
  - {id: power_corner, domain: power, corner: bottom_left, width_mm: 40, depth_mm: 25}
  - {id: analog_in, domain: analog, edge_band: {edge: right, depth_mm: 40}}
groups:
  - id: usb
    label: USB input and protection
    region: usb_edge
    members: [J1, U5, R1, R2]
  - id: power
    label: Power
    kind: power
    domain: power
    region: power_corner
    note: "assume: the LDO is fed from the buck, so the buck goes first (no supply tree in the notes)"
    members: [L1, C20, C21, C22, C23]
    children:
      - {id: buck, seed: U2, members: [U2]}
      - {id: ldo, seed: U3, members: [U3]}
  - id: ch1
    label: Channel 1
    domain: analog
    region: analog_in
    note: "ask: which BNC is channel 1 on the front panel?"
    members: [R30, R31, R32, C30, C31, C32]
    children:
      - {id: ch1_amp, seed: U10, members: [U10, J10]}
      - {id: ch1_adc, seed: U11, members: [U11]}
  - id: ch2
    mirror: {of: ch1, rename: {"Channel 1": "Channel 2"}}
    region: analog_in
  - id: mcu
    label: Microcontroller
    domain: digital
    members: [U1, Y1, C40, C41, C42]
unassigned_ok: [{ref: MH1, reason: mounting hole}]
```

`ch2` copie `ch1` et ses feuilles (`ch2_amp`, `ch2_adc`) avec les composants de la seconde instance de la feuille de schéma de
la voie. Les condensateurs et résistances des `members` de chaque bloc passent dans la feuille du CI auquel ils sont associés quand le
remplissage s'exécute.

<a id="when-the-parts-sit-anywhere"></a>

## Quand les composants sont n'importe où

Si les composants de la carte y ont été posés au hasard (tout juste sortis de *Update PCB from Schematic*, ou un
placement que vous ne voulez pas garder), dites-le au planificateur. Il fixe alors `params: {placement: untrusted}` dans
le plan. L'exécution repart alors de zéro et place chaque composant mobile à côté de la carte, où qu'il se trouve actuellement, au
lieu de construire une feuille autour d'un composant déjà sur la carte. Les composants verrouillés, ceux que vous
avez maintenus en position (déplacés à la main pendant cette session) et ceux que leurs pistes retiennent ne bougent jamais.

La valeur par défaut, `trusted`, garde les composants déjà sur la carte où ils sont et construit leurs feuilles autour
d'eux : adaptée à une carte que vous avez en partie placée à la main.
