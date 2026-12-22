---
translates: 41f5c09ec00b
---

# Intention de conception

La netlist indique ce qui est connecté. Le fichier d'*intention de conception* précise ce que l'ingénieur souhaite au-delà : quels composants
vont ensemble, quel connecteur se trouve sur quel bord, à quelle distance maximale de sa broche un condensateur de découplage doit être placé. L'emplacement
par défaut est `<board folder>/copperlint/design_intent.yaml` ; indiquez un autre fichier avec `--intent`.
Le format du fichier est `schema: copperlint/intent@0`, voir le [schéma d'intention](../schemas/index.md) et son exemple.

## Approbation

Chaque entrée comporte une `provenance` (qui ou quoi l'a produite, et sur la base de quelle preuve) et un `status` :

- `proposed` : écrite par un agent, un skill ou l'extracteur d'étiquettes. **Ignorée par les règles.**
- `approved` : une personne l'a acceptée. Seules les entrées approuvées modifient un résultat de lint.

Un agent ne modifie jamais une entrée approuvée ; il propose une nouvelle entrée ou un diff. L'approbation est une action humaine :

```bash
copperlint intent check   --intent design_intent.yaml --board board.kicad_pcb [--json] [--strict]
copperlint intent diff    old.yaml new.yaml
copperlint intent approve --intent design_intent.yaml --board board.kicad_pcb --by "Your Name" groups/BUCK
copperlint intent approve --all-proposed ...     # every proposed entry without errors
copperlint intent approve --auto ...             # apply the project's approval policy (needs --board)
copperlint intent propose-merge ...              # merge a draft or an agent proposal into the project intent
```

`intent approve --dry-run` montre ce qui changerait. Une *politique d'approbation* (`schema: copperlint/approval-policy@0`)
liste les types d'entrées qu'un agent peut proposer et les propositions qui peuvent être approuvées automatiquement, par exemple
les entrées de proximité pour le découplage extraites de la netlist et accompagnées de preuves.

## Limites

Les `limits` fixent un paramètre de règle pour un composant, une broche, un net, une paire ou une entrée d'intention, au lieu de l'ensemble de la carte :

```yaml
limits:
  - id: U_BUCK_VIN_CIN
    rule: PROX-DECAP
    param: max_distance_mm
    value: 2.0
    on: {pin: U_BUCK.VIN}
    provenance: {by: human, evidence: "datasheet layout guidance"}
    status: approved
```

Ordre de priorité, de la plus haute à la plus basse : une entrée `limits` approuvée propre à une instance, les `rules.<RULE-ID>.params` au niveau de la carte, l'option
`--param` en ligne de commande, le profil de fabrication, la valeur par défaut de la règle. Chaque constat indique l'origine de sa limite
(`limit_source`), et le rapport liste chaque surcharge utilisée. Les entrées qui désignent un composant comportent un hachage `bound` et
deviennent obsolètes (et ne sont plus appliquées) lorsque le composant change.

Les paramètres qui acceptent une valeur par instance, et le sens dans lequel une valeur devient « plus stricte », sont indiqués sur chaque
[page de règle](../rules/index.md).

## Contraintes

Lorsqu'aucune règle nommée ne convient, les `constraints` énoncent une exigence générique. Chaque `kind` est une règle SOFT qui n'évalue que les entrées
approuvées :

| `kind` | Définit |
| --- | --- |
| `CON-DIST` | une distance minimale ou maximale entre deux composants ou broches |
| `CON-REGION` | une zone d'inclusion ou d'exclusion (elle peut suivre un composant) |
| `CON-SIDE` | la face de la carte où se trouve un composant, ou la même face qu'un autre composant |
| `CON-ORIENT` | les rotations autorisées, ou une rotation relative à un autre composant |
| `CON-SPREAD` | l'étendue maximale d'un ensemble de composants |
| `CON-NET-LEN` | la longueur maximale d'un net ou d'un chemin |
| `CON-NET-VIAS` | le nombre maximal de vias sur un net |

Les contraintes et les limites peuvent comporter des `citations` (hachage du document, page, extrait) afin qu'une valeur puisse être rattachée à sa source.

## Signaux des nets

`net_signals` contient des faits de vitesse et de bruit par net, afin que les contrôles ultérieurs et le routeur sachent
à quelle vitesse un net commute et quel bruit il tolère. Chaque enregistrement nomme des `nets` (noms ou motifs glob) et
donne certains des champs suivants, tous entiers :

| Champ | Unité | Signification |
| --- | --- | --- |
| `role` | | `aggressor` (génère des fronts rapides), `victim` (exige un chemin silencieux) ou `both` |
| `edge_rise_ps` | ps | front 10-90 % le plus rapide du net, avec sa charge et son alimentation |
| `toggle_khz` | kHz | fréquence maximale d'horloge, de bit ou de basculement ; 0 signifie statique |
| `bandwidth_khz` | kHz | victime : la bande de signal qui doit rester propre |
| `swing_mv` | mV | agresseur : l'amplitude d'un front |
| `noise_tolerance_uv` | uV | victime : le bruit couplé maximal que le net tolère ; pour une entrée de convertisseur, un demi-LSB |

Un champ omis est inconnu, jamais nul. Chaque nombre exige une `basis` (`datasheet`, `intent` ou `heuristic`), et
`datasheet` comme `intent` exigent aussi une `cite` : la fiche technique avec page ou tableau, ou l'identifiant de
l'entrée d'intention dont vient le nombre. Les `bandwidth_khz` et `noise_tolerance_uv` d'une victime viennent
uniquement d'une fiche technique et ne sont jamais devinés ; une victime qui n'en a pas est considérée comme
intolérante. Le planificateur propose des enregistrements avec des valeurs par défaut approximatives par catégorie,
marquées `heuristic` ; une personne les approuve comme toute autre entrée, et seuls les enregistrements approuvés sont
lus. Un enregistrement qui contredit une classe de net (une victime sur un net `clock`, un agresseur rapide sur un net
`analog`) est un avertissement du contrôle d'intention. Aucune règle ne lit encore ces enregistrements : ils modifient
le hachage de l'intention et rien d'autre dans le rapport de lint.

## Autres sections

`groups`, `anchors`, `partitions`, `proximity_rules`, `hot_loops`, `net_classes`, `matched_groups`, `diff_pairs`,
`current_paths`, `kelvin`, `decap`, `thermal_pairs` et `locks` alimentent les règles et le placeur. Les composants sont désignés
par des alias résolus via la table `components` : chemin du symbole d'abord, UUID de l'empreinte pour les éléments présents uniquement sur la carte,
désignateur de référence en dernier (avec un avertissement). Le schéma documente chaque champ.

`layout_patterns` déclare des placements répétés ou ordonnés, comme des réseaux de voies, des daisy chains et des
rangées de connecteurs ; voir les [motifs de placement](patterns.md).
