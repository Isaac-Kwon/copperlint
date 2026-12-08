---
translates: eec151c5d451
---

# Du schéma à la carte placée

Votre schéma est terminé et vous voulez une carte placée. copperlint fait passer la carte par dix étapes, des composants du
schéma jusqu'à un placement qui passe le DRC de KiCad, et indique à chaque instant quelle étape vient ensuite et comment la
faire : dans KiCad, dans la fenêtre copperlint, en ligne de commande ou par un agent de codage.

Vous pouvez commencer à n'importe quelle étape. Le statut d'une étape se lit dans ce qui existe (la carte, le
[fichier d'intention](intent.md), le magasin de documents, le dernier lint et le dernier DRC), jamais dans un journal de ce
qui a été exécuté. Un plan écrit par un autre planificateur, des composants placés à la main, un contour dessiné la semaine
dernière : tout cela compte autant qu'un travail fait ici.

## Les étapes

| # | Étape | Terminée quand | Qui la fait |
| --- | --- | --- | --- |
| 1 | Composants du schéma | la carte a des composants et des nets | vous, dans KiCad : Tools > Update PCB from Schematic (F8) |
| 2 | Contour de la carte | il y a un contour Edge.Cuts fermé | vous, dans KiCad |
| 3 | Profil de fabricant (facultatif) | le fichier d'intention indique `project.fab_profile` | vous |
| 4 | Fiches techniques (facultatif) | chaque groupe de composants à CI a une fiche technique enregistrée | vous : `copperlint documents add` |
| 5 | Plan | le fichier d'intention a des entrées | l'[agent planificateur](planner.md), ou un plan fait ailleurs |
| 6 | Approuver le plan | il ne reste aucune entrée proposée et le fichier n'a pas d'erreur | **vous seul** : `copperlint intent approve` |
| 7 | Premier placement | chaque composant mobile est sur la carte, chaque connecteur de bord sur son bord | le [placeur](placer.md) |
| 8 | Éliminer les violations HARD | le rapport de lint n'a aucune violation HARD | le placeur, l'[agent placeur](placer-agent.md), ou vous |
| 9 | Connecteurs de bord | le contour fait le tour de chaque languette de connecteur de bord | vous, dans KiCad (hors ligne : une copie placée) |
| 10 | Vérification DRC | le DRC de KiCad passe sur ce placement | copperlint lance `kicad-cli` |

Chaque statut est l'un de : *terminée*, *à faire*, *facultative* (utile, mais rien ne l'attend), *en attente* (une étape
antérieure dont elle a besoin n'est pas terminée ; le parcours dit laquelle) ou *passée*. L'étape **courante** est la
première qui est à faire ou en attente. Quand il n'en reste aucune, la carte est placée et vérifiée, et le routage dans
KiCad vient ensuite.

Après la mise à jour depuis le schéma, les nouveaux composants peuvent se trouver n'importe où à côté de la carte : le
premier placement les y met. Un connecteur de bord dont l'empreinte porte sa propre languette Edge.Cuts (un bord de carte
PCIe ou M.2) est placé au bord de la carte, languette vers l'extérieur.

## Où le voir

**Dans la fenêtre copperlint.** L'onglet **Flow** liste les étapes avec leur statut ; l'étape courante est dépliée. Une
ligne sous l'en-tête indique l'étape suivante, quel que soit l'onglet. Des boutons exécutent ce que la fenêtre sait faire
elle-même (le placeur, le DRC) ; le reste est donné avec sa commande ou son prompt et un bouton Copier. Saisissez une fois
votre nom au-dessus de la liste pour activer **Skip this stage** (passer cette étape).

**En ligne de commande.**

```bash
copperlint flow BOARD.kicad_pcb            # où en est la carte et comment faire l'étape suivante
copperlint flow BOARD.kicad_pcb --drc      # lance aussi le DRC de KiCad pour la dernière étape
copperlint flow BOARD.kicad_pcb --json     # la même chose en JSON (schéma copperlint/flow@0)
```

```text
  [done]  1. Parts from the schematic
              41 parts, 27 nets.
  [done]  2. Board outline
              The board has a closed Edge.Cuts outline.
  [opt ]  3. Fab profile
              No fab profile: the rule defaults are used for clearances.
  ...
> [todo]  5. Plan (design intent)
              No design intent yet: the placer would follow the rule defaults only.
  [wait]  6. Approve the plan
              Nothing to approve yet.
  ...
Next: Plan (design intent)
  - Plan with a coding agent:
      In Claude Code: /mcp__copperlint__plan_board (the copperlint-planner skill). It writes
      proposed entries only.
  - Import a plan made elsewhere:
      copperlint intent propose-merge --intent copperlint/design_intent.yaml --board BOARD.kicad_pcb
        --from PLAN.yaml --write
  - or skip it: copperlint flow BOARD.kicad_pcb --skip plan --by NAME
```

**Par un agent de codage.** L'outil MCP `get_flow` renvoie les mêmes étapes (sans les boutons de la fenêtre), et
`run_placer` lance le placeur. Le prompt `zero_to_placing` (dans Claude Code : `/mcp__copperlint__zero_to_placing`) mène un
agent à travers les étapes à partir de là où en est la carte, et s'arrête là où vous décidez : il n'approuve jamais
d'intention et ne passe jamais d'étape. Le skill `copperlint-flow` enseigne la même chose ; `copperlint install-skills` le
copie.

## Commencer en cours de route

**Un plan venu d'un autre planificateur.** Tout outil qui écrit un fichier `copperlint/intent@0` peut faire le plan.
Importez-le sous forme d'entrées proposées, puis approuvez ce qui vous convient :

```bash
copperlint intent propose-merge --board BOARD.kicad_pcb --from PLAN.yaml          # voir ce qui change
copperlint intent propose-merge --board BOARD.kicad_pcb --from PLAN.yaml --write  # fusionner
copperlint intent approve --board BOARD.kicad_pcb --by "VOTRE NOM" groups/BUCK anchors/J1
```

Rien n'est approuvé à l'entrée : la fusion prend les entrées marquées `status: proposed` et refuse, avec la raison, toute
entrée qui arrive approuvée ou qui modifierait une entrée approuvée. Le prompt `zero_to_placing` reçoit le chemin du plan
dans `plan_path` et fait la fusion à l'étape du plan.

**Une carte placée à la main.** Le premier placement est terminé dès que chaque composant mobile est sur la carte ; le
parcours continue avec les violations HARD.

**Continuer sans une étape.** Le profil de fabricant, les fiches techniques, le plan, l'approbation, les connecteurs de bord
et la vérification DRC peuvent être passés ; les composants, le contour, le placement et les violations HARD ne le peuvent
pas. Passer une étape est l'action d'une personne et enregistre qui et quand :

```bash
copperlint flow BOARD.kicad_pcb --skip plan --by "VOTRE NOM" --note "les valeurs par défaut des règles suffisent ici"
copperlint flow BOARD.kicad_pcb --unskip plan
```

Les étapes passées sont gardées dans `copperlint/flow.yaml` à côté de la carte (schéma `copperlint/flow-state@0`). Une
session d'agent ne peut pas écrire ce fichier. Une étape terminée reste terminée, quoi que dise le fichier.

## Le placeur depuis la fenêtre ou un agent

**Run the placer** (onglet Flow, ou `run_placer` pour un agent) travaille sur la carte telle qu'elle est dans KiCad et envoie
le résultat en une seule étape : un commit KiCad, annulé d'un seul Ctrl+Z. Le mode *scratch* place à neuf chaque composant
mobile (le premier placement) ; *improve* garde le placement et en réduit le coût.

- Les composants verrouillés, les composants retenus (ceux que vous avez déplacés dans cette session) et les composants
  reliés à du cuivre restent où ils sont. Une carte routée a donc peu à déplacer ; le résultat de la tâche compte les
  composants gardés et la raison (`frozen`).
- Les composants que vous avez déposés à côté de la carte (comme après une mise à jour depuis le schéma) sont garés,
  pas retenus : le placeur les place, et ensuite un agent peut aussi les déplacer.
- L'étape est vérifiée comme toute autre : si elle augmentait le nombre de violations HARD, elle est annulée.
- Si la carte change pendant que le placeur tourne, rien n'est appliqué et la tâche le signale ; relancez-la.

En ligne de commande, `copperlint place BOARD -o COPY --mode scratch` écrit plutôt une copie placée ; voir
[placeur](placer.md).

## Connecteurs de bord

La languette d'un connecteur de bord de carte ajoute de la matière hors du contour : KiCad a donc besoin que le bord de la
carte soit coupé entre les deux extrémités de la languette. Une fois le connecteur au bord, l'étape des connecteurs de bord
donne ces extrémités en coordonnées de la carte : coupez-y la ligne Edge.Cuts dans KiCad et supprimez le tronçon entre les
deux. Hors ligne, `copperlint place ... --split-edge-tabs` le fait dans la copie placée.
