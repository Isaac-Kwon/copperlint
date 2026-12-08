---
translates: 61afa63023dd
---

# Pourquoi copperlint

## Le problème

Les agents de codage savent déjà dessiner un schéma, choisir des composants et les vérifier avec l'ERC, les netlists et SPICE. C'est au layout du PCB qui suit
qu'ils calent. Les jugements qui font qu'une carte fonctionne sont rarement écrits. Les ingénieurs les gardent en tête : placer ce condensateur de
découplage contre cette broche, garder la boucle chaude petite, tenir le courant de retour numérique loin de l'entrée du CAN, mettre la référence là où la carte
ne fléchit pas. Une IA à qui l'on demande de « faire le layout de la carte » n'a rien contre quoi vérifier son travail, pas plus que l'ingénieur qui doit le relire.

copperlint part d'une seule affirmation : **tout ce qu'un ingénieur juge en floorplanning et en routage peut devenir un critère vérifié par une machine.**
Une fois ces critères en place, le travail de layout peut être découpé, automatisé et relu.

## Principes

### 1. Le lint est l'unique source de vérité

Chaque règle de placement et de routage vit dans le lint, avec un identifiant stable, une valeur mesurée, une limite et la source de cette limite. Aucune règle
n'existe uniquement dans un solveur, un prompt ou le raisonnement d'un agent. Quel que soit ce qui place les composants (une personne, un agent ou le solveur), il est
jugé par le même rapport. Un jugement qu'une machine ne sait pas encore vérifier apparaît tout de même dans chaque rapport comme un élément MANUAL tant qu'une personne
ne l'a pas attesté : rien n'est donc omis en silence.

### 2. Planifier avec jugement, placer avec le lint

Décider *ce dont la carte a besoin* et *déplacer des composants jusqu'à ce qu'elle l'obtienne* sont deux tâches différentes, et copperlint les sépare :

| | Planificateur | Placeur |
| --- | --- | --- |
| Question | Qu'est-ce qui doit être vrai sur cette carte, et avec quelle rigueur ? | Où va chaque composant pour que ce soit vrai ? |
| Part de | Schéma, fiches techniques, notes d'application, objectifs de l'ingénieur | L'intention approuvée et le rapport du lint |
| Sortie | Intention de conception : groupes, ancres, limites, contraintes, chacun avec ses preuves | Déplacements, rotations, retournements, sous forme d'étapes annulables |
| Acteur typique | Un agent de codage performant avec l'ingénieur | Le placeur déterministe, un modèle moins coûteux ou local, un agent, une personne |
| Profil de coût | Peu d'appels, beaucoup de raisonnement | Nombreuses petites étapes, retour rapide |

C'est dans le planificateur que l'on lit les fiches techniques : la fiche d'un convertisseur peut exiger une distance de découplage plus stricte que la valeur
par défaut générale, et le planificateur l'enregistre comme limite propre à l'instance, avec une citation. Les valeurs par défaut couvrent le cas général ;
le planificateur les adapte aux composants réels.

Le placeur n'a besoin d'aucun jugement propre, car le jugement figure déjà dans l'intention approuvée et dans le lint.
C'est ce qui permet de faire le raisonnement coûteux une seule fois, de confier le travail répétitif à quelque chose de peu coûteux et
de prévisible, et d'échanger un placeur contre un autre en les comparant sur le même score.

### 3. L'ingénieur approuve ; les outils proposent

Les agents, les proposeurs et l'extracteur d'étiquettes ne font que *proposer* des entrées d'intention, chacune avec les preuves qui l'appuient. Une proposition
ne change aucun résultat du lint tant qu'une personne ne l'a pas approuvée, et un agent ne modifie jamais une entrée approuvée. Les modifications en direct dans KiCad
sont des commits annulables, une étape qui ajouterait une violation HARD est annulée, les empreintes verrouillées ne sont jamais déplacées,
et votre fichier de carte n'est jamais écrit directement : la sortie hors ligne va toujours dans une copie distincte.

### 4. Des chiffres honnêtes

Un constat dit ce qui a été mesuré, par rapport à quelle limite, et d'où vient cette limite. Un nombre sans source vérifiée est étiqueté
`(heuristic)` ou doit être fourni en entrée. Une vérification qui ne peut pas mesurer quelque chose signale un résultat inconnu au lieu de le laisser passer. Les rapports sont déterministes : les mêmes entrées donnent
un rapport identique à l'octet près, si bien qu'un changement dans le rapport signifie toujours un changement dans la carte ou dans les règles.

### 5. Visible dans KiCad, local à votre machine

La relecture se fait là où se trouve la carte : constats en superposition dans KiCad, tableau de bord sur un second écran, sélection
synchronisée dans les deux sens. Tout s'exécute sur votre machine ; les données de la carte ne vont nulle part, sauf vers un point de terminaison LLM que vous avez
configuré vous-même.

## Comment les éléments s'articulent avec les principes

```text
 datasheets, goals ──> Planner (agent + engineer) ──> design intent (proposed)
                                                          │  engineer approves
                                                          v
 board ──> facts ──> LINT  <── approved intent + fab profile
                      │  score, findings, fixes
                      v
              Placer (solver / agent / person) ──> undoable steps in KiCad, or a separate copy
```

- L'[intention de conception](guide/intent.md) est la sortie du planificateur et l'approbation de l'ingénieur ; l'[agent planificateur](guide/planner.md) est celui qui la propose.
- [Lint et rapports](guide/lint.md) est l'unique source de vérité.
- Le [placeur](guide/placer.md), l'[agent placeur](guide/placer-agent.md) et les [outils MCP](guide/daemon-mcp.md) sont des placeurs interchangeables.
- Le [plugin KiCad et le tableau de bord](guide/plugin-dashboard.md) sont l'endroit où l'ingénieur observe et relit.
- Pour l'essayer sur une carte, commencez par le [démarrage rapide dans KiCad](guide/quickstart-kicad.md).
