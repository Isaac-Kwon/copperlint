---
translates: b127d9bed565
---

# Règles personnalisées KiCad (`.kicad_dru`)

```bash
copperlint dru BOARD [--intent INTENT] [--fab FAB] [--copper-oz OZ] [--delta-t C]
                [--write | --in-place | --out OUT] [--force-block] [--check] [--quiet]
```

Compile l'intention approuvée et le profil de fabrication en règles de conception personnalisées pour KiCad, afin que le DRC intégré de KiCad fasse respecter ce que
l'ingénieur a approuvé. Par défaut, le bloc géré est affiché.

- `--write` écrit `<board stem>.copperlint.kicad_dru` à côté du fichier de la carte.
- `--in-place` modifie `<board stem>.kicad_dru` entre les marqueurs copperlint, après avoir créé une sauvegarde. Le texte en dehors des marqueurs
  n'est jamais modifié ; un bloc modifié manuellement est conservé, sauf si vous passez `--force-block`.
- `--out OUT` écrit un fichier de règles ailleurs (fusionné à l'aide des marqueurs s'il existe déjà).
- `--check` exécute `kicad-cli pcb drc` sur une copie temporaire avec les règles et une règle sentinelle, et indique si KiCad
  a chargé le fichier en entier (`kicad-cli` ignore silencieusement un fichier de règles contenant une erreur de syntaxe).

Lorsqu'une classe de réseaux approuvée indique une `voltage_v`, le bloc contient aussi des isolements entre réseaux selon la tension, tirés du tableau d'espacement IPC-2221B : couches internes, et couches externes sans revêtement ou avec le revêtement fixé dans les paramètres approuvés de la règle `HV-SPACE`. La règle de lint HV-SPACE utilise le même tableau. Il s'agit d'espacements fonctionnels, pas de lignes de fuite ni de distances d'isolement de sécurité.

`--copper-oz` et `--delta-t` définissent l'épaisseur de cuivre et l'élévation de température utilisées pour les largeurs de piste calculées à partir du courant.
Les fichiers `.kicad_pcb` et `.kicad_pro` ne sont jamais modifiés. Codes de sortie : `0` succès, `1` la vérification a détecté que les règles n'ont pas été
chargées, `2` erreur d'utilisation ou d'entrée.
