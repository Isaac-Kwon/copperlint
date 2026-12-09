---
translates: 1fd5b023467e
---

# Plugin KiCad et tableau de bord

## Visionneuse de rapports

`copperlint view REPORT.json` ouvre un rapport enregistré dans la fenêtre copperlint. La même visionneuse fonctionne dans votre navigateur
sans aucun démon : ouvrez-la et déposez-y un rapport. La [démo](../demo/index.md) la montre sur les cartes d'exemple incluses dans le dépôt.
La visionneuse liste les constats avec des filtres (niveau, règle, priorité, référence) et permet de les parcourir au clavier.

## Tableau de bord en direct

`copperlint app [file]` ouvre la fenêtre connectée au démon copperlint. Avec un fichier `.kicad_pcb`, la commande ouvre cette carte hors ligne
(avec, en option, `--intent` et `--fab`) ; avec une instance de KiCad en cours d'exécution, elle affiche une session en direct (score, constats, historique des étapes, superpositions, verrous et transactions).
Le démon ouvre lui-même la page dans votre navigateur, par un lien à usage unique valable une fois, pendant une
vingtaine de secondes : ni un secret à longue durée de vie ni le lien n'arrivent dans la sortie de la commande. Pour
connecter un autre navigateur, utilisez **Logins**, *Link for another browser* dans une fenêtre ouverte, ou lancez le démon
avec `copperlint serve --launch-url-on-console` (voir [Sécurité](daemon-mcp.md#securite)).

## Plugin KiCad

```bash
copperlint install-plugin [--dest DEST] [--kicad-version VERSION] [--print-dir]
```

copie le plugin dans le dossier de plugins utilisateur de KiCad et enregistre comment lancer copperlint. Le plugin ajoute des
actions à la barre d'outils de l'éditeur de PCB :

| Action | Effet |
| --- | --- |
| copperlint: start session | Rattache copperlint à cette instance de KiCad et ouvre la fenêtre copperlint. |
| copperlint: lint now | Relit la carte et exécute toutes les règles de placement. |
| show window | Ouvre la fenêtre copperlint de la session en cours. |
| clear overlays | Retire de la carte les formes de repérage de copperlint. |

Les superpositions sont dessinées via l'API IPC sur une couche de votre choix (sans choix de votre part, la fenêtre propose la première couche `User.N` activée, ou
`Eco1.User`, et indique laquelle elle a utilisée) ; elles peuvent être retirées à tout moment et copperlint n'active, ne désactive ni ne renomme jamais de couches.
Ce sont des éléments ordinaires de la carte et ils sont enregistrés avec elle : tant qu'il en existe, la fenêtre affiche un avertissement, et *start session* et
*show window* ouvrent une boîte d'avertissement ; retirez-les donc avant d'enregistrer. La fenêtre relance le lint d'elle-même après des modifications des composants, pistes,
vias, zones, du contour et des nets tant qu'elle est visible ; les superpositions affichées ne sont redessinées après vos modifications que si vous activez *Redraw
overlays after my edits* dans l'onglet Controls (une entrée d'annulation est ajoutée à chaque redessin). L'onglet Flow montre où en est la carte entre le schéma et la carte placée ([du schéma à la carte placée](flow.md)), et une ligne sous l'en-tête nomme l'étape suivante. Ses boutons font sans terminal les étapes qui vous reviennent : choisir un profil de fabricant, ajouter des fiches techniques, importer un plan, puis le relire et l'approuver. L'onglet Agents connecte Claude Code à copperlint et installe les skills. Les modifications apportées à la carte sont des commits KiCad, donc la commande Annuler fonctionne comme d'habitude, et une étape qui
ferait augmenter le nombre de violations HARD est annulée.
