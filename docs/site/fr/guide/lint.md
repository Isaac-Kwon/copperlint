---
translates: ef6d5548cdaf
---

# Lint et rapports

```bash
copperlint lint BOARD [--fab FAB] [--intent INTENT] [--drc] [--no-project-exclusions]
                      [--param RULE.name=value] [-o OUTPUT] [--summary]
```

| Option | Signification |
| --- | --- |
| `--fab FAB` | Profil de fabrication, par nom (du dossier `fab_profiles/`) ou sous forme de chemin vers un fichier de profil. |
| `--intent INTENT` | Fichier YAML d'intention de conception, voir [Intention de conception](intent.md). |
| `--drc` | Exécute aussi le DRC de `kicad-cli` sur une copie temporaire et fusionne ses constats. Nécessite `kicad-cli`. |
| `--no-project-exclusions` | Ignore les exclusions DRC enregistrées dans le fichier `.kicad_pro` situé dans le même dossier que la carte. |
| `--param RULE.name=value` | Surcharge un paramètre de règle pour cette exécution, par exemple `HARD-OVERLAP.min_gap_mm=0.1`. Peut être répétée. |
| `-o OUTPUT` | Écrit le rapport JSON complet dans ce fichier. |
| `--summary` | Affiche le résumé textuel au lieu du JSON. |

Codes de sortie : `0` aucune violation HARD, `1` au moins une violation HARD, `2` erreur d'utilisation ou d'entrée.

Le fichier de la carte est ouvert en lecture seule. Profils de fabrication fournis avec le dépôt : `jlcpcb_2l_standard`, `jlcpcb_4l_standard`,
`jlcpcb_pcba_standard`, `pcbway_2l_standard`.

## Contenu d'un rapport

Un rapport est un document JSON avec `schema: copperlint/report@0`, une `envelope` (horodatage, version de l'outil, hachage du corps) et un
`body`. Le corps contient :

- le **score** : le nombre de violations HARD avec leur magnitude totale, et le coût SOFT cumulé ;
- chaque **violation** : règle, niveau, références concernées, valeur mesurée et unité, limite et origine de
  cette limite (valeur par défaut de la règle, jeu de règles, carte, profil de fabrication ou entrée par instance), une indication et des corrections suggérées ;
- le **jeu de règles** exécuté, avec chaque valeur de paramètre utilisée et son origine ;
- les éléments **MANUAL** et si une personne les a attestés ou non ;
- les hachages des entrées (carte, intention, profil de fabrication), afin qu'un rapport puisse être rattaché à l'état qu'il a évalué.

Les mêmes entrées donnent un corps identique à l'octet près sur toutes les machines. Seule l'enveloppe dépend de l'horodatage. Le format est décrit
par le [schéma du rapport](../schemas/index.md).

## Lecture du résumé

`--summary` affiche le nombre et la magnitude des violations HARD, le coût SOFT, le hachage d'état, une ligne par règle exécutée, et les
principaux constats. La dernière ligne indique la couverture : combien de lignes du catalogue ont été vérifiées par une règle implémentée et combien
d'éléments sont laissés à une personne.

Une règle qui ne peut pas évaluer une carte (par exemple une règle de routage sur une carte sans pistes) est signalée comme non applicable,
avec la raison ; elle n'est jamais ignorée silencieusement. Chaque règle et ses paramètres sont listés dans la
[référence des règles](../rules/index.md).

## Rendu

```bash
copperlint render BOARD [--report REPORT] [--focus VIOLATION_ID] [--side top|bottom|both]
                        [-o OUTPUT.svg|.png] [--highlight REF] [--crop X0,Y0,X1,Y1]
```

Dessine la carte, ainsi que les constats d'un rapport, en SVG (ou PNG). `--focus` recadre sur une seule violation. `--kicad` ajoute un
export `kicad-cli` comme couche d'arrière-plan.

## Autres commandes

- `copperlint pour` et `copperlint refill` écrivent des remplissages de masse dans une copie séparée de la carte, et les règles de plan de masse les jugent ; voir [Plans de masse](ground.md).
- `copperlint facts BOARD` affiche en JSON les faits dérivés de la carte (types de nets, rôles des composants, candidats de découplage).
- `copperlint view REPORT` et `copperlint app` ouvrent la [visionneuse de rapports et le tableau de bord](plugin-dashboard.md).
