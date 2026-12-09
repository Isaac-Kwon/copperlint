---
translates: ca899dc4bb08
---

# Du schéma à la carte placée

Votre schéma est terminé et vous voulez une carte placée. copperlint fait passer la carte par onze étapes, des composants du
schéma jusqu'à un placement qui passe le DRC de KiCad, et indique à chaque instant quelle étape vient ensuite et comment la
faire : dans KiCad, dans la fenêtre copperlint, en ligne de commande ou par un agent de codage. Chaque étape qui vous revient a un bouton dans la fenêtre copperlint : vous
n'avez jamais besoin d'un terminal. Les commandes sont là pour ceux qui en préfèrent un.

Vous pouvez commencer à n'importe quelle étape. Le statut d'une étape se lit dans ce qui existe (la carte, le
[fichier d'intention](intent.md), le magasin de documents, le dernier lint et le dernier DRC), jamais dans un journal de ce
qui a été exécuté. Un plan écrit par un autre planificateur, des composants placés à la main, un contour dessiné la semaine
dernière : tout cela compte autant qu'un travail fait ici.

## Les étapes

| # | Étape | Terminée quand | Qui la fait |
| --- | --- | --- | --- |
| 1 | Composants du schéma | la carte a des composants et des nets | vous, dans KiCad : Tools > Update PCB from Schematic (F8) |
| 2 | Contour de la carte | il y a un contour Edge.Cuts fermé | vous, dans KiCad |
| 3 | Profil de fabricant (facultatif) | le fichier d'intention indique `project.fab_profile` | vous : *Choose a fab profile* dans la fenêtre |
| 4 | Fiches techniques (facultatif) | chaque groupe de composants à CI a une fiche technique enregistrée | vous : *Add datasheets* dans la fenêtre |
| 5 | Plan | le fichier d'intention a des entrées | l'[agent planificateur](planner.md), ou un plan fait ailleurs |
| 6 | Approuver le plan | il ne reste aucune entrée proposée et le fichier n'a pas d'erreur | **vous seul** : *Review and approve the plan* dans la fenêtre |
| 7 | Assembler par étapes (grandes cartes) | chaque cluster du plan d'assemblage est placé ou ignoré (facultatif sous 80 composants mobiles) | un agent de code ou le chat, à partir d'un plan établi par un [planificateur LLM](planning.md) |
| 8 | Premier placement | chaque composant mobile est sur la carte, chaque connecteur de bord sur le bord prévu | le [placeur](placer.md) |
| 9 | Éliminer les violations HARD | le rapport de lint n'a aucune violation HARD | le placeur, l'[agent placeur](placer-agent.md), ou vous |
| 10 | Connecteurs de bord | le contour fait le tour de chaque languette de connecteur de bord | vous, dans KiCad (hors ligne : une copie placée) |
| 11 | Vérification DRC | le DRC de KiCad passe sur ce placement | copperlint lance `kicad-cli` |

Chaque statut est l'un de : *terminée*, *à faire*, *facultative* (utile, mais rien ne l'attend), *en attente* (une étape
antérieure dont elle a besoin n'est pas terminée ; le parcours dit laquelle) ou *passée*. L'étape **courante** est la
première qui est à faire ou en attente. Quand il n'en reste aucune, la carte est placée et vérifiée, et le routage dans
KiCad vient ensuite.

Après la mise à jour depuis le schéma, les nouveaux composants peuvent se trouver n'importe où à côté de la carte : le
premier placement les y met. Un connecteur de bord dont l'empreinte porte sa propre languette Edge.Cuts (un bord de carte
PCIe ou M.2) est placé au bord de la carte, languette vers l'extérieur.

## Grandes cartes : assembler par étapes

Une carte de 80 composants mobiles ou plus (seuil heuristique ; `params.assemble_min_parts` dans le plan d'assemblage le fixe) est trop pour un seul passage du placeur, et un petit modèle local n'y trouve aucune prise. L'étape *assembler* la construit donc par morceaux. Elle se place entre l'approbation et le premier placement, et reste *facultative* sur une petite carte (« Small board: place it directly »).

1. **Plan.** Un planificateur LLM (Claude Code via MCP, ou le chat IA dans le rôle *Planner*) lit les documents du projet et le graphe de la netlist, regroupe les composants par fonction, attribue leurs régions aux groupes et écrit le plan avec `propose_assembly` dans `copperlint/assembly.yaml`, à côté du fichier d'intention. copperlint ajoute ensuite aux groupes du planificateur les petits composants de soutien (condensateurs de découplage, composants de régulateur). [Planifier une grande carte](planning.md) détaille cette étape. Sans planificateur, la proposition automatique (`start: proposal`, ou *Make a plan from the proposal* dans l'onglet Assembly de la fenêtre) génère une ébauche. Le plan n'est pas une intention de conception et n'a pas besoin d'approbation ; son écriture ne modifie jamais le fichier de la carte.
2. **Revue (facultative).** Vous pouvez lire le plan et le marquer comme revu dans la fenêtre. Si vous dites à l'agent de continuer sans revue, il enregistre la revue comme *ignorée* sous son propre nom. Vous seul pouvez marquer le plan *revu*. L'exécution n'attend aucun des deux.
3. **Exécution.** Le prompt `assemble_board` (dans Claude Code : `/mcp__copperlint__assemble_board`) déroule le plan cluster par cluster (un cluster est un groupe de composants) : `get_assembly` montre l'étape en cours sous forme de petite fiche, `assembly_step` y répond (accepter, choisir un candidat, réessayer, scinder, fusionner avec un autre cluster ou ignorer ; `auto` applique la politique par défaut). Le rôle *Assembler* du chat et l'onglet Assembly de la fenêtre exécutent les mêmes étapes. Chaque étape appliquée est une opération KiCad annulable, vérifiée comme les autres par rapport au nombre de HARD. Les clusters sont construits à côté du contour de la carte, puis posés sur la carte.

L'étape est terminée quand chaque cluster est placé ou ignoré ; le premier placement n'a alors généralement plus rien à faire. Comme les étapes facultatives, elle peut être ignorée. La page [Assemblage par étapes](assembly.md) décrit le plan, les outils MCP et `copperlint assemble` en ligne de commande.

## Où le voir

**Dans la fenêtre copperlint.** L'onglet **Flow** liste les étapes avec leur statut ; l'étape courante est dépliée. Une
ligne sous l'en-tête indique l'étape suivante, quel que soit l'onglet. Des boutons font le travail de chaque étape que la
fenêtre sait faire : choisir un profil de fabricant, ajouter des fiches techniques, importer un plan, relire et approuver le
plan, lancer le placeur et lancer le DRC. Les étapes dans KiCad et dans un agent de codage sont décrites en mots (un prompt a
un bouton Copier) ; les commandes du terminal sont repliées sous *Other ways*. Saisissez une fois votre nom au-dessus de la
liste : il est enregistré avec chaque étape passée et chaque approbation.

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
d'intention et ne passe jamais d'étape. Le skill `copperlint-flow` enseigne la même chose. Pour connecter Claude Code, ouvrez
l'onglet **Agents** de la fenêtre et appuyez sur *Connect a coding agent* : un bouton ajoute copperlint à Claude Code, un
autre installe les skills (depuis un terminal : `claude mcp add` et `copperlint install-skills`, voir [planificateur](planner.md)).

## Commencer en cours de route

**Un plan venu d'un autre planificateur.** Tout outil qui écrit un fichier `copperlint/intent@0` peut faire le plan.
Importez-le sous forme d'entrées proposées, puis approuvez ce qui vous convient. Dans la fenêtre : *Import a plan file*, à
l'étape du plan, demande le fichier YAML, montre ce qui changerait et l'écrit quand vous appuyez sur *Bring the plan in* ;
ensuite *Review and approve the plan*. Depuis un terminal :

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

**Continuer sans une étape.** Le profil de fabricant, les fiches techniques, le plan, l'approbation, l'assemblage, les connecteurs de bord
et la vérification DRC peuvent être passés ; les composants, le contour, le placement et les violations HARD ne le peuvent
pas. Passer une étape est l'action d'une personne et enregistre qui et quand : appuyez sur *Skip this stage* dans la fenêtre, ou depuis un terminal :

```bash
copperlint flow BOARD.kicad_pcb --skip plan --by "VOTRE NOM" --note "les valeurs par défaut des règles suffisent ici"
copperlint flow BOARD.kicad_pcb --unskip plan
```

Les étapes passées sont gardées dans `copperlint/flow.yaml` à côté de la carte (schéma `copperlint/flow-state@0`). Une
session d'agent ne peut pas écrire ce fichier. Une étape terminée reste terminée, quoi que dise le fichier.

## Revoir et approuver dans la fenêtre

*Review and approve the plan* (étape 6) liste chaque entrée proposée avec la raison donnée par son auteur, les pages de
fiche technique qu'elle cite (avec le texte cité) et ce que la vérification du fichier a trouvé. Cochez les entrées qui vous
conviennent et appuyez sur *Approve selected*, ou appuyez deux fois sur *Approve all without errors*. Une entrée avec une
erreur ne peut pas être approuvée avant d'être corrigée ; une entrée qui ne vous convient pas peut rester proposée, où elle
n'a aucun effet. Chaque approbation enregistre votre nom et est ajoutée au journal des approbations à côté du fichier
d'intention (`design_intent.approvals.jsonl`), exactement comme le fait `copperlint intent approve`.

Approuver, choisir le profil de fabricant, importer un plan et ajouter des fiches techniques ne sont acceptés que depuis la
connexion propre à la fenêtre, jamais avec le jeton du démon. Un agent de codage qui passe par MCP ou par le jeton est
donc refusé, et le jeton ne donne aucune connexion de fenêtre : le démon ouvre lui-même les fenêtres. Cela n'arrête pas
tout à fait un programme qui tourne sous votre utilisateur, qui peut encore intervenir sur le navigateur ou le démon ;
chaque connexion apparaît dans la liste **Logins** de la fenêtre et dans le journal du démon (voir
[Sécurité](daemon-mcp.md#securite)).

*Add datasheets* liste les composants clés avec et sans fiche technique enregistrée. Téléchargez le PDF dans votre
navigateur, appuyez sur *Add its PDF* à côté du composant et choisissez le fichier : la référence du composant est
remplie. copperlint ne télécharge jamais rien lui-même.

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
