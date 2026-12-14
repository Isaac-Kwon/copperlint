---
translates: b7f69b35c7e5
---

# Motifs de placement

Un *motif de placement* déclare qu'un ensemble de composants est disposé de façon régulière : huit voies identiques,
une paire en miroir, une daisy chain, une rangée de connecteurs sur un bord. On l'écrit une fois, comme entrée de
`layout_patterns` dans l'[intention de conception](intent.md). Une fois l'entrée approuvée, copperlint fait deux
choses :

- une **règle** SOFT signale les écarts sur la carte ;
- un **générateur** calcule les positions, que l'on applique avec l'action `apply_pattern`.

## L'entrée dans l'intention

Chaque entrée a un `id`, un `kind`, les champs habituels `provenance` et `status`, et ceux propres à son type. Cet
exemple a un réseau de trois voies, avec un composant par voie dans chaque colonne (`null` : cette voie n'a pas ce
composant), et une seconde entrée pour la daisy chain reliant ses convertisseurs :

```yaml
layout_patterns:
  - id: adc
    kind: array
    status: proposed
    provenance: {by: human}
    roles: [adc, r_in, c_filt]
    channels:
      - {id: CH1, parts: [U1, R1, C1]}
      - {id: CH2, parts: [U2, R2, null]}
      - {id: CH3, parts: [U3, R3, C3]}
    lattice: {pitch_mm: [0, 7.5]}      # one channel to the next; x, y on the board, y points down
  - id: adc_chain
    kind: chain
    status: proposed
    provenance: {by: human}
    links:
      - {from: U1.DOUT, to: U2.DIN}
      - {from: U2.DOUT, to: U3.DIN}
    array: adc                         # the chained parts are the channel leads of that array
```

Chaque voie a un **composant de tête** (lead), le composant de la colonne `lead` (par défaut : la première) : il
indique où se trouve la voie et son orientation. La voie de **référence** (`reference`, par défaut : la première) est
celle que les autres copient. Pour plusieurs rangées, `lattice` accepte aussi `per_row`, `row_pitch_mm` et `order:
serpentine`. Le [schéma d'intention](../schemas/index.md) liste tous les champs.

`copperlint intent check` vérifie une entrée et signale par exemple des voies de longueurs différentes, une chaîne qui
ne forme pas un chemin unique, ou une rangée de connecteurs dont le pas ne correspond pas au réseau auquel elle est
liée.

## Approbation

Les motifs suivent la procédure d'[approbation habituelle](intent.md). Les règles, les générateurs et le placeur
n'utilisent que les entrées **approuvées**. Il y a une seule exception : `apply_pattern` en simulation (dry run)
accepte aussi une entrée proposée, pour en prévisualiser l'effet avant de décider. Une entrée dont les composants ont
changé depuis l'approbation est obsolète et n'est pas utilisée.

```bash
copperlint intent approve --intent design_intent.yaml --board board.kicad_pcb --by "Your Name" layout_patterns/adc
```

Un agent peut préparer des ébauches à partir de la netlist et des feuilles de schéma : `get_planner_context` avec
`kind: "suggestions"` et `sections: ["layout_patterns"]`, puis `propose_intent`. Les propositions sont des réseaux et
des paires en miroir (issus de feuilles répétées ou de blocs identiques), des chaînes, des groupes de résistances ou
de condensateurs et des rangées de connecteurs. La préparation des ébauches ne tient pas compte de la position
actuelle des composants. Elle ne peut pas connaître le pas de la grille (lattice) sans un pas de connecteurs donné par
l'intention approuvée : une personne ou le planificateur remplit donc `lattice`.

## Les motifs et leurs règles

| `kind` | Déclare | Règle | `apply_pattern` |
| --- | --- | --- | --- |
| `array` | des voies répétées | [SYM-CHANNEL](../rules/sym-channel.md) : chaque voie copie la référence. [PAT-GRID](../rules/pat-grid.md) : composants de tête sur la grille. [PAT-BLOCK](../rules/pat-block.md) : les voies ne s'imbriquent pas. [PAT-ORDER](../rules/pat-order.md) : voies dans l'ordre | place toutes les autres voies à leur point de la grille, disposées comme la référence ; exige un `lattice` |
| `mirror` | deux voies, dont une en miroir (`relation: mirror_x` ou `mirror_y`, `axis_mm` facultatif) | SYM-CHANNEL, PAT-BLOCK ; PAT-GRID avec `axis_mm` | reflète la voie de référence par rapport à l'axe, ou, sans axe, autour de la position actuelle du composant de tête de l'autre voie |
| `chain` | une daisy chain de broches | [CHAIN-HOP](../rules/chain-hop.md) : des sauts réguliers progressant dans un même sens | une chaîne avec son propre `lattice` ou `axis` est placée dans l'ordre des liaisons ; une chaîne liée à un `array` ne déplace rien (appliquez le réseau) |
| `flow` | les étages d'un trajet de signal et une `direction` | [FLOW](../rules/flow.md) : aucun étage en amont du précédent | déplace chaque étage en aval du précédent (`gap_mm`, par défaut 1.0 mm) |
| `bank` | des composants sur des broches consécutives d'un CI | [BANK-CROSS](../rules/bank-cross.md) : pas de liaisons croisées, ordre des broches | les dispose en rangée parallèle aux broches, au pas `pitch_mm` ou au pas des broches |
| `edge_rail` | des connecteurs le long d'un bord | [EDGE-PITCH](../rules/edge-pitch.md) : pas, alignement et rotation | les aligne sur le premier, avec la même orientation, au pas `pitch_mm` |
| `row` | des composants en ligne (`axis: x` ou `y`) | [ROW-ALIGN](../rules/row-align.md) | les aligne à partir du premier, avec la même orientation, au pas `pitch_mm` ou répartis uniformément jusqu'au dernier |
| `tidy` | des composants sur la grille de placement | [GRID-SNAP](../rules/grid-snap.md) | les accroche à la grille ; avec `rotation: same`, leur donne aussi la même orientation |
| `rooms` | un plan de blocs | aucune règle propre ; [CON-REGION](../rules/con-region.md) après approbation des zones | ne déplace rien ; ses notes contiennent une entrée keep-in par bloc, à compléter par une citation et à envoyer à `propose_intent` |
| `testpoints` | des points de test | [TESTPOINT](../rules/testpoint.md) : une seule face, un écart minimal (par défaut 2.54 mm) | garde ceux qui conviennent et déplace les autres vers des emplacements libres |

Les règles de motifs ont la priorité P3 par défaut ; `priorities` dans l'intention permet de la rehausser pour votre
carte. Leurs tolérances par défaut sont empiriques. Une [limite](intent.md) sur l'entrée modifie une tolérance pour ce
seul motif, lorsque la page de la règle le permet :

```yaml
limits:
  - id: adc_pose
    rule: SYM-CHANNEL
    param: max_pose_mm
    value: 0.2
    on: {group: layout_patterns/adc}
    provenance: {by: human}
    status: approved
```

## Appliquer un motif

`apply_pattern` est une action de l'outil MCP `apply_actions`. Placez d'abord la référence (la voie de référence, ou le
premier composant d'une chaîne, d'un groupe, d'une rangée), prévisualisez par une simulation, puis appliquez :

```json
{"actions": [{"tool": "apply_pattern", "args": {"entry": "adc"}}], "dry_run": true}
```

Le résultat contient un bloc `pattern` : le nombre de composants déplacés, ceux qui sont ignorés (`skipped`) et
pourquoi, et des notes. Sans `dry_run`, c'est une seule étape, donc une seule annulation dans KiCad, quel que soit le
nombre de composants déplacés. Un ensemble qui augmenterait le nombre de constats HARD est refusé, sauf si vous
l'autorisez, comme pour toute action.

- `channels` limite un réseau ou une paire en miroir aux voies indiquées.
- `conflict` : `skip` (par défaut) laisse un composant à sa place quand sa position cible enfreindrait une règle HARD
  ; `move` garde la cible et laisse le contrôle HARD de l'étape décider.
- Les composants verrouillés (locked), retenus (held) et ancrés (anchored) ne sont pas déplacés. Quand le composant de
  tête d'une voie d'un réseau ou d'une paire en miroir est verrouillé, la voie est disposée autour de lui.
- Un appel déplace au plus 2 000 composants.

À cause des composants ignorés, une voie peut n'être disposée qu'en partie. Consultez la liste `skipped` ; les règles
signalent ce qui diffère encore.

## Le placeur et les motifs

`run_placer` et `copperlint place` acceptent `patterns: rigid` (par défaut) ou `off` (`--patterns`). Avec `rigid`, un
réseau approuvé, ou une paire en miroir approuvée, dont les voies concordent déjà (aucun constat SYM-CHANNEL) se
déplace d'un seul bloc : le placeur peut déplacer l'ensemble, pas les composants à l'intérieur. Les notes indiquent
les entrées laissées libres.

En [assemblage par étapes](assembly.md), un cluster copié par une étape mirror, qui indique `pattern` (une entrée de
réseau) et `channel`, est placé au point de la grille de cette voie, disposé comme la voie de référence.

« Concorder » signifie que chaque voie est une copie de la référence. La grille n'est pas vérifiée : des voies
identiques mais inégalement espacées sont conservées telles quelles. Appliquez le motif avant de lancer le placeur.

## Ce qui n'est pas fait automatiquement

- Rien ne s'applique tout seul. Un constat propose `apply_pattern` ; c'est à vous ou à votre agent de l'exécuter.
- Aucun changement de face. Un composant sur la face opposée à celle de sa référence est ignoré ; retournez-le dans
  KiCad. Une paire en miroir applique une symétrie aux positions d'une même face ; ce n'est pas un montage recto-verso
  (clamshell).
- Aucun placement n'est généré pour un réseau sans grille : rien n'indique où placer les voies. Il reste vérifié par
  SYM-CHANNEL et PAT-BLOCK, et par PAT-ORDER quand `order_from` donne une direction.
- La fonction *Repeat Layout* de KiCad n'est pas utilisée, et aucune zone de règles de placement n'est créée.
- Les pistes, vias, zones et textes de sérigraphie ne sont pas copiés.
- Le placeur ne cherche pas un meilleur pas, et les réseaux polaires ou à symétrie alternée ne sont pas pris en
  charge.
- Le champ `inset_mm` d'une rangée de connecteurs est accepté mais inutilisé : le premier connecteur reste à
  l'emplacement où vous l'avez placé.
