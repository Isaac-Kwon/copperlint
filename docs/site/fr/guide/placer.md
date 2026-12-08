---
translates: 7ec2dad76064
---

# Placeur

```bash
copperlint place BOARD -o COPY [--mode improve|readjust|scratch] [--seed SEED] [--budget N]
                 [--fab FAB] [--intent INTENT] [--anneal] [--move-routed] [--keep-routing]
                 [--result RESULT] [--moves MOVES] [--overwrite-copy]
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
| `--result` | Fichier de résultat (par défaut `<COPY>.place.json`, `schema: copperlint/place@0`). |
| `--moves` | Écrit le journal des déplacements acceptés au format JSON Lines. |

Les empreintes verrouillées dans KiCad ou par l'intention de conception ne sont jamais déplacées. La commande affiche un résumé et se termine avec le code `1` s'il reste des
violations HARD, `0` sinon, et `2` en cas d'erreur d'entrée.

Le mode scratch sur une carte routée invalide le routage ; dans la copie uniquement, il supprime donc les pistes, vias et remplissages
de zone (les contours de zone sont conservés) de chaque net dont un composant a été déplacé, et le fichier de résultat liste ce qui a été supprimé par net
(`body.routing`). Le lint de la copie correspond alors à ce que la recherche a évalué. `BOARD` n'est jamais modifié.
