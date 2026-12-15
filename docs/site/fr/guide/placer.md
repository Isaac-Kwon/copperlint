---
translates: ee70551df8df
---

# Placeur

```bash
copperlint place BOARD -o COPY [--mode improve|readjust|scratch] [--seed SEED] [--budget N]
                 [--fab FAB] [--intent INTENT] [--anneal] [--move-routed] [--keep-routing]
                 [--split-edge-tabs] [--result RESULT] [--moves MOVES] [--overwrite-copy]
```

Le placeur est déterministe pour une graine donnée. Il optimise exactement les grandeurs que renvoie le lint (la magnitude
HARD et le coût SOFT pondéré), avec le même évaluateur que les règles. Il ne modifie jamais `BOARD` : le résultat est écrit
dans le fichier distinct `COPY`, qui est refusé s'il s'agit du fichier d'entrée ou s'il existe déjà (sauf avec `--overwrite-copy`).

| Option | Signification |
| --- | --- |
| `--mode` | `improve` (par défaut), `readjust` ou `scratch` ; voir `copperlint place --help`. |
| `--seed` | Graine aléatoire. Les mêmes entrées et la même graine donnent le même résultat. |
| `--budget` | Nombre maximal d'évaluations de candidats (2000000 par défaut). |
| `--anneal` | Ajoute une étape de recuit simulé (désactivée par défaut). |
| `--move-routed` | Déplace aussi les composants auxquels du cuivre est rattaché. Désactivé par défaut (le mode scratch l'implique). |
| `--keep-routing` | Mode scratch sur une carte routée : conserve dans la copie les pistes, vias et remplissages de zone d'origine. Nécessite `--move-routed`. |
| `--split-edge-tabs` | Dans la copie seulement : coupe le bord de la carte entre les deux extrémités de chaque languette de bord posée dessus, pour que la languette ferme le contour dans KiCad. `body.edge_splits` liste ce qui a été coupé. |
| `--result` | Fichier de résultat (par défaut `<COPY>.place.json`, `schema: copperlint/place@0`). |
| `--moves` | Écrit le journal des déplacements acceptés au format JSON Lines. |

Les empreintes verrouillées dans KiCad ou par l'intention de conception ne sont jamais déplacées. La commande affiche un résumé et se termine avec le code `1` s'il reste des
violations HARD, `0` sinon, et `2` en cas d'erreur d'entrée.

Le mode scratch sur une carte routée invalide le routage ; dans la copie uniquement, il supprime donc les pistes, vias et remplissages
de zone (les contours de zone sont conservés) de chaque net dont un composant a été déplacé, et le fichier de résultat liste ce qui a été supprimé par net
(`body.routing`). Le lint de la copie correspond alors à ce que la recherche a évalué. `BOARD` n'est jamais modifié.

Connecteurs de bord : une empreinte qui porte sa propre chaîne Edge.Cuts ouverte (la languette à contacts d'un
connecteur de carte, ou un jack autour duquel le bord de la carte forme une encoche) est lue comme la languette de bord
de ce composant, et non comme un contour ouvert ; une carte dont les composants ne sont pas encore placés se lit donc
quand même. HARD-EDGE-TAB demande les deux extrémités de la chaîne sur le bord de la carte et la languette tournée vers
l'extérieur (une encoche, chaîne sans pastille à l'intérieur, est tournée vers l'intérieur). Avant les autres étapes,
le placeur pose chacun de ces composants hors du bord sur le bord droit le plus proche qui convient, dans le bon sens,
et l'y laisse. KiCad a aussi besoin que le bord soit coupé entre les extrémités de la languette : `--split-edge-tabs`
le fait dans la copie. En session live, copperlint ne modifie pas le contour ; coupez le bord dans KiCad.

## Ce que la recherche chiffre

Sur une carte qui n'a pas encore de cuivre, le placeur chiffre aussi les règles de routage : ses choix tiennent donc compte du coût de routage des nets qu'il place, en plus des règles de placement comme HPWL (la longueur de demi-périmètre pondérée des nets hors plans) et PLACE-SPREAD (les composants placés restent compacts, quelle que soit la taille du contour). Sur une carte avec des pistes, le cuivre est déjà là et rien ne change. Après la recherche, une étape de compactage rapproche les composants placés : elle déplace un composant, ou un groupe lié, vers les autres seulement si aucun constat HARD n'est ajouté et que le coût baisse, et laisse en place les composants verrouillés, retenus et routés. Elle est déterministe comme le reste du placeur. Ni le chiffrage ni le compactage ne garantissent que HPWL ou PLACE-SPREAD soit propre ; le rapport de lint dit ce qui reste.
