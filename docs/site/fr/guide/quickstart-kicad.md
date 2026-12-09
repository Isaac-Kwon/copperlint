---
translates: 1da386e0fe6e
---

# Démarrage rapide : utiliser copperlint dans KiCad

Cette page suit un seul parcours, d'une installation neuve à ceci : vous déplacez un composant dans KiCad et vous voyez le score copperlint
changer, puis vous laissez un agent de codage déplacer des composants sur la même carte ouverte, tout en gardant la possibilité d'annuler chaque étape.
Les autres pages décrivent les commandes une à une ; celle-ci les met dans l'ordre. Pour une nouvelle carte dont le
schéma est terminé, [du schéma à la carte placée](flow.md) liste les étapes, et l'onglet Flow de la fenêtre indique la
suivante.

## Ce qui est en direct et ce qui demande un bouton

| Quoi | Comportement |
| --- | --- |
| Déplacer, faire pivoter ou retourner un composant dans KiCad | **Automatique.** copperlint interroge KiCad (qui n'émet aucun événement de changement) et relance le lint une fois la modification stabilisée : environ une à deux secondes sur une petite carte, plus sur une grande. Pendant que vous faites glisser le composant, KiCad refuse les requêtes : rien n'est donc mis à jour avant que vous ne le déposiez. |
| Ajouter ou supprimer un composant, verrouiller un composant | **Automatique**, mais détecté seulement par une relecture complète plus lente (toutes les 10 secondes au plus). |
| Pistes, vias, zones, contour de la carte, nets | **Automatique**, un peu plus lent que les déplacements de composants : environ 3 à 5 secondes après la fin de votre édition sur une petite carte (la vérification s'exécute toutes les 2 secondes et attend que l'édition se stabilise), plus sur une grande. copperlint relit le modèle de la carte et relance le lint ; le score est affiché comme *provisional* jusqu'à la fin. copperlint n'effectue cette vérification que tant que la fenêtre copperlint est visible ou qu'un agent est actif, jamais pendant que KiCad est occupé (glisser-déposer, boîte de dialogue), et espace ses vérifications proportionnellement à leur coût (jusqu'à 30 secondes sur une très grande carte). |
| Modifications de pastilles, net renommé dans une empreinte | Non surveillés individuellement. Appuyez sur *Lint now* (touche `l`) ; le modèle de la carte est aussi relu en arrière-plan toutes les 30 secondes environ tant que la fenêtre est visible ou qu'un agent est actif. |
| Marqueurs de superposition dans KiCad | **Dessinés à la demande.** Après une étape d'agent, ils se rafraîchissent d'eux-mêmes s'ils étaient affichés. Après *vos* modifications, ils ne sont pas redessinés : la fenêtre les marque comme *stale* jusqu'à ce que vous appuyiez sur *Refresh overlays*. Une option de l'onglet Controls, *Redraw overlays after my edits*, les redessine pour vous (désactivée par défaut, voir l'étape 7). |
| Sélection | **Dans les deux sens.** De la fenêtre vers KiCad, c'est immédiat ; de KiCad vers la fenêtre, l'interrogation a lieu environ quatre fois par seconde tant que la fenêtre copperlint est visible. |
| Fichier d'intention de conception | Pris en compte environ deux secondes après son enregistrement. |
| Modifications d'un agent | **Immédiates** et annulables : chaque étape est un commit KiCad. |

copperlint lit la carte ouverte dans KiCad, et non le fichier sur le disque : il n'est donc pas nécessaire d'enregistrer pour voir les constats.

## Installer depuis le Plugin and Content Manager de KiCad

C'est le chemin le plus court : pas de terminal, pas de `uv`, pas de copie du dépôt. Il vous faut KiCad **10.0** et une connexion Internet pour la première installation.

1. Dans le gestionnaire de projets KiCad, ouvrez le **Plugin and Content Manager** (l'icône de paquet dans la barre d'outils du haut), puis cliquez sur
   **Manage...** (en haut à droite) pour modifier la liste des dépôts.
2. Ajoutez un dépôt : cliquez sur **+**, collez l'adresse ci-dessous et appuyez sur **Save**. Choisissez ensuite **copperlint** dans la liste déroulante des dépôts, en haut
   du gestionnaire.

    ```text
    https://isaac-kwon.github.io/copperlint/pcm/repository.json
    ```

3. Dans l'onglet **Plugins**, sélectionnez **copperlint**, appuyez sur **Install**, puis sur **Apply Pending Changes**.
4. Lorsque KiCad demande *« This plugin requires the KiCad API, which is currently disabled ... Would you like to enable it? »*, répondez
   **Yes**. (Si vous avez répondu No, cochez vous-même *Preferences > Plugins > Enable KiCad API*, comme à l'étape 2 ci-dessous.)
5. KiCad crée alors un environnement Python privé pour le plugin. Cela prend quelques secondes et n'affiche rien ; ensuite le bouton
   **copperlint: start session** apparaît dans la barre d'outils du haut de l'éditeur de PCB. S'il n'est pas encore là, patientez un
   instant et rouvrez l'éditeur de PCB.
6. Ouvrez votre carte dans l'éditeur de PCB et appuyez sur le bouton. Une page copperlint s'ouvre aussitôt dans votre navigateur et coche
   chaque étape à mesure qu'elle s'exécute. La première fois, elle télécharge copperlint et `kicad-python` dans l'environnement du plugin
   (environ 100 Mo de paquets Python, une minute ou deux) et affiche la progression de pip. Elle démarre ensuite le programme
   d'arrière-plan de copperlint et se connecte à cette instance de KiCad, puis la même page devient la fenêtre copperlint. Les appuis
   suivants sautent le téléchargement.

Si vous avez installé le plugin depuis un fichier `.zip` (*Install from File...* dans le gestionnaire), les étapes sont les mêmes à partir de l'étape 3.
Pour mettre à jour, ouvrez le gestionnaire et appuyez sur **Update** lorsqu'il affiche une nouvelle version. Si le bouton n'apparaît pas ou ne fait rien
après une mise à jour, faites un clic droit sur l'action copperlint dans *Preferences > PCB Editor > Plugins* et choisissez **Recreate Plugin
Environment**. Sous Linux, KiCad utilise le premier `python3` de votre `PATH` pour cet environnement (il lui faut le module `venv`) ; sous
Windows et macOS, KiCad utilise son propre Python.

Vous aviez la version 0.1.0 ? Désinstallez-la d'abord dans le gestionnaire, puis installez la nouvelle version : l'identifiant
du paquet a changé, KiCad y voit donc un autre paquet et ne fait pas de mise à jour sur place. La version 0.1.0 ne s'est
jamais chargée dans KiCad, vous ne perdez donc rien.

Utilisez soit cette installation, soit l'installation développeur ci-dessous, pas les deux : toutes deux enregistrent un plugin nommé `copperlint`.

## Parcours développeur : installer depuis une copie du dépôt

Les étapes 1 à 3 ci-dessous permettent d'installer copperlint depuis une copie du dépôt avec `uv`. Si vous avez utilisé le Plugin and Content Manager, passez à l'étape 4.

## 1. Installer copperlint

Il vous faut Python 3.11 ou plus récent et [uv](https://docs.astral.sh/uv/). Depuis une copie du dépôt :

```bash
uv sync
uv run copperlint --help
```

`uv sync` installe aussi `kicad-python`, le client de l'API IPC de KiCad. Laissez la copie du dépôt où elle est : l'étape 3 enregistre
le chemin de cet environnement Python afin que KiCad puisse démarrer copperlint plus tard.

## 2. Activer l'API dans KiCad

Il vous faut KiCad **10.0**. copperlint est testé avec 10.0.4 (Windows) et 10.0.8 (conteneur Linux) ; KiCad 9 n'est pas pris en charge.

1. Dans KiCad, ouvrez *Preferences > Preferences...* et sélectionnez la page **Plugins**.
2. Cochez **Enable KiCad API**.
3. Sur la même page, vérifiez qu'un **Python interpreter** est choisi (*Detect Automatically* en trouve un). Sans lui, KiCad
   affiche « external Python plugins will not be available » et le bouton copperlint de la barre d'outils n'apparaît jamais.
4. Redémarrez KiCad. Nous n'avons pas vérifié si KiCad démarre son serveur d'API sans redémarrage ; redémarrez par précaution.

Le réglage est enregistré sous `api.enable_server` dans `kicad_common.json` (sous Windows dans `%APPDATA%\kicad\10.0\`).

## 3. Installer le plugin

```bash
uv run copperlint install-plugin
```

La commande copie le plugin dans le dossier de plugins utilisateur de KiCad (uniquement un dossier nommé `copperlint`, et seulement s'il nous appartient),
écrit un `launcher.json` qui enregistre comment démarrer copperlint, et affiche le dossier. Pour voir le dossier sans installer le plugin :
`uv run copperlint install-plugin --print-dir`.

| Système | Dossier des plugins |
| --- | --- |
| Windows | `Documents\KiCad\10.0\plugins` (s'adapte si le dossier Documents a été déplacé) |
| macOS | `~/Documents/KiCad/10.0/plugins` |
| Linux | `$XDG_DATA_HOME/kicad/10.0/plugins`, sinon `~/.local/share/kicad/10.0/plugins` |

Pour un autre dossier (installation Flatpak, KiCad portable), utilisez `--dest FOLDER` ; pour une autre version de KiCad, `--kicad-version`.

KiCad analyse le dossier à son démarrage. Si KiCad était déjà lancé, redémarrez-le ou utilisez *Tools > External Plugins >
Refresh Plugins*. Dans l'**éditeur de PCB** (et non dans le gestionnaire de projets), un bouton **copperlint: start session** apparaît alors dans la
barre d'outils du haut. Le plugin enregistre aussi *lint now*, *show window* et *clear overlays*, mais sans boutons dans la barre d'outils ; les mêmes
fonctions se trouvent dans la fenêtre copperlint.

## 4. Ouvrir votre carte

Ouvrez le projet puis l'éditeur de PCB (`.kicad_pcb`). Rien d'autre n'est nécessaire : ni enregistrement, ni export. Laissez
la carte ouverte pendant tout le reste du parcours.

## 5. Démarrer la session

Cliquez sur **copperlint: start session**. Derrière le bouton :

1. KiCad démarre un petit script avec l'adresse de son propre socket d'API dans l'environnement.
2. Le script démarre le démon copperlint en arrière-plan s'il ne tourne pas (loopback uniquement, port aléatoire, jeton
   qui ne quitte jamais votre machine) et lui demande une session en direct sur ce KiCad.
3. Le démon se connecte, lit la carte, exécute le lint complet et ouvre la fenêtre copperlint dans votre navigateur via un lien
   à usage unique.

Le premier lint prend quelques secondes (plus sur les cartes de plusieurs centaines de composants). L'en-tête de la fenêtre affiche la
connexion (*Connected*), le score (nombre de HARD, magnitude HARD totale, coût SOFT) et une tendance.

!!! note "Pas de bouton, ou vous préférez un terminal"
    Exécutez `uv run copperlint app`. Dans la fenêtre, cliquez sur **Open...** : la boîte de dialogue liste les fenêtres KiCad en cours avec le nom de la carte ;
    cliquez sur **Attach**. Cela ne nécessite pas le plugin.

## 6. Lire les constats et les superpositions

La fenêtre affiche la liste des constats à gauche (filtres par niveau, règle, priorité et référence), l'image de la carte au milieu
et, à droite, des onglets pour le détail d'un constat, le journal des actions, l'historique, les commandes (Controls) et les agents.

- Appuyez sur `Enter` ou `s` sur un constat, cliquez sur *Select in KiCad*, ou cliquez sur un composant dans l'image de la carte : les composants du constat sont
  **sélectionnés dans KiCad et la vue zoome dessus**. La case *Follow row in KiCad* sélectionne au fil de la liste
  sans zoomer.
- Dans l'autre sens, sélectionnez des composants dans KiCad et la liste marque les constats qui les concernent ; *Only parts selected in KiCad*
  limite la liste à ces constats.

Pour voir des marqueurs sur la carte elle-même :

1. Dans KiCad, activez une couche utilisateur : *File > Board Setup > Board Editor Layers*, cochez par exemple `User.1`. copperlint n'active,
   ne désactive ni ne renomme jamais de couches, et une couche désactivée n'affiche rien, sans le dire.
2. Dans la fenêtre, ouvrez l'onglet **Controls**, saisissez la couche dans *Overlays > Layer* (la liste propose celles qui sont activées ;
   `User.N`, `Dwgs.User`, `Cmts.User`, `Eco1.User` et `Eco2.User` sont autorisées) et appuyez sur *Set layer*.
   Si vous sautez cette étape, copperlint propose la première couche `User.N` activée (ou `Eco1.User`) dans ce champ et l'utilise lorsque vous appuyez sur
   **Overlays** ; le message qui s'affiche nomme la couche utilisée. Si aucune de ces couches n'est activée, il vous demande d'en activer une dans KiCad.
   Un agent n'obtient jamais cette valeur par défaut : il a pour consigne de vous le demander.
3. Appuyez sur **Overlays** dans la barre de la carte (ou sur *Refresh overlays*).

KiCad affiche alors un cercle sur cette couche à chaque constat : rayon de 1,0 mm pour un constat HARD et de 0,6 mm pour un SOFT, trait de 0,1 mm,
au plus les 50 premiers constats. Ce sont des éléments graphiques ordinaires de la couche, créés en un seul commit KiCad annulable,
et ils sont **enregistrés avec la carte si vous l'enregistrez**. Tant qu'il existe des marqueurs, la fenêtre affiche un avis rouge au-dessus de l'image de la carte
pour le signaler, et les actions *start session* et *show window* du plugin ouvrent une boîte d'avertissement. Utilisez *Clear overlays* (un bouton de l'onglet
Controls, et le bouton **Overlays** de la barre de la carte lorsqu'ils sont affichés) avant d'enregistrer une carte que vous allez partager.

## 7. Corriger quelque chose et voir la mise à jour

Dans KiCad, faites glisser un composant qui a un constat vers un meilleur emplacement et déposez-le. Après un instant, l'en-tête affiche un score provisoire
(marqué *provisional*, calculé à partir du composant déplacé), puis le score exact ; la flèche de tendance change, et la liste des constats
et l'onglet d'historique se mettent à jour. Si les superpositions étaient affichées, elles sont marquées comme obsolètes (stale) : appuyez sur *Refresh overlays*.

Les modifications des pistes, vias, zones, du contour et des nets sont détectées de la même façon, quelques secondes après que vous vous êtes arrêté (le journal de la fenêtre indique
« you edited copper or the outline ») ; *Lint now* n'est pas nécessaire.

**Redraw overlays after my edits** (onglet Controls, désactivé par défaut) redessine les superpositions affichées dès que vous êtes resté inactif environ 3
secondes, au plus toutes les 10 secondes. Il est désactivé parce que chaque redessin ajoute une entrée à la liste d'annulation de KiCad : lorsqu'il est activé, `Ctrl+Z` après
une modification annule d'abord le redessin, pas votre modification, et le redessin vide la liste de rétablissement de KiCad. Ne l'activez que si vous l'acceptez.

À savoir :

- Les composants que vous déplacez vous-même sont **figés (held)** pour le reste de la session : copperlint ne les déplacera plus, et un agent non plus.
  *Release holds* les libère.
- Une boîte de dialogue modale ouverte dans KiCad (par exemple les propriétés d'une empreinte) fait que KiCad refuse lectures et écritures ; copperlint
  affiche *busy*, attend et met en file d'attente ce que vous avez demandé.
- Les modifications de pastilles ou de noms de nets à l'intérieur d'une empreinte ne sont pas surveillées ; appuyez sur *Lint now* après celles-ci.

## 8. Joindre l'intention de conception et un profil de fabrication

L'intention et le profil de fabrication sont joints **à la création de la session**, selon l'emplacement des fichiers, et non via la barre d'outils.

- **Intention :** copperlint lit `<dossier de la carte>/copperlint/design_intent.yaml`. Les changements sont vérifiés toutes les deux secondes : enregistrer
  le fichier relance donc le lint, et un fichier créé après le début de la session est lui aussi pris en compte. Seules les entrées avec `status: approved`
  changent le résultat ; un agent n'écrit jamais que des entrées `proposed`, et vous les approuvez (action d'une personne). Dans la fenêtre, ouvrez l'onglet **Flow** et appuyez sur *Review and
  approve the plan* : cochez les entrées qui vous conviennent et appuyez sur *Approve selected* (voir [relire et approuver
  dans la fenêtre](flow.md#revoir-et-approuver-dans-la-fenetre)). Depuis un terminal :

  ```bash
  uv run copperlint intent check   --intent path/to/copperlint/design_intent.yaml --board path/to/board.kicad_pcb
  uv run copperlint intent approve --intent path/to/copperlint/design_intent.yaml --board path/to/board.kicad_pcb --by "Your Name" --all-proposed
  ```

- **Profil de fabrication :** dans l'onglet **Flow**, appuyez sur *Choose a fab profile* et choisissez le procédé de votre
  fabricant de cartes ; copperlint l'écrit dans le fichier d'intention sous `project.fab_profile`. À la main, nommez-y un profil du
  dossier `fab_profiles/` (par exemple `jlcpcb_4l_standard`). Un agent peut aussi passer `fab` à `open_session` pour une session en direct qui n'est pas encore ouverte.

Voir [Intention de conception](intent.md) pour le fichier lui-même.

## 9. Laisser Claude Code travailler sur la carte ouverte

Enregistrez le serveur MCP une fois. Sans terminal : dans la fenêtre copperlint, ouvrez l'onglet **Agents** et appuyez sur
*Connect a coding agent*. *Add copperlint to Claude Code* lance pour vous le `claude mcp add` de Claude Code (pour tous les
projets, avec le chemin complet du Python qui exécute copperlint), et *Install the skills* copie les skills copperlint dans
`~/.claude/skills`. Démarrez ensuite une nouvelle session Claude Code. Claude Code doit être installé ; pour un autre client
MCP, la boîte de dialogue affiche la configuration à copier.

Depuis un terminal, lancez-le plutôt via `uv` pour qu'il trouve l'environnement de l'étape 1 (utilisez votre propre chemin) :

```bash
claude mcp add copperlint -- uv run --directory /path/to/copperlint copperlint mcp-stdio
```

`copperlint mcp-config` l'affiche pour vous : la forme courte `copperlint mcp-stdio` lorsque `copperlint` est dans votre `PATH`, sinon la
forme avec le chemin complet du Python qui l'exécute (`<python> -m copperlint mcp-stdio`), pour Claude Code et en JSON générique. Exécutez-le
dans l'environnement de l'étape 1 (`uv run copperlint mcp-config`) pour que le chemin soit celui du Python de cet environnement.
La commande stdio parle au même démon que celui démarré par le bouton de la barre d'outils, et le démarre si nécessaire.
Si votre terminal ne trouve pas `claude`, ou si vous voulez aussi les skills de copperlint dans Claude Code, voyez
[Démon et MCP](daemon-mcp.md) (sections *Quand la commande `claude` est introuvable* et *Prompts et skills*).

Démarrez d'abord la session dans KiCad (étape 5), puis demandez à Claude Code, par exemple :

> Use copperlint. Call `list_sessions` and work in the live session that is listed (do not open a new one). Get the lint
> report, fix the HARD findings first with `apply_actions` (a dry run first), and tell me what you changed.

Ce que vous voyez :

- Chaque `apply_actions` est **un commit KiCad nommé `copperlint: ...`** : les composants bougent à l'écran et Edit > Undo contient une
  entrée par étape. Les onglets du journal des actions et de l'historique de la fenêtre listent chaque étape avec le score obtenu ensuite.
- Une étape qui ferait augmenter le nombre de constats HARD est **refusée avant que quoi que ce soit ne bouge**. Si un agent regroupe des étapes dans
  une `transaction` (begin, puis commit) et que le nombre de HARD est plus élevé à la fin, copperlint annule tout le groupe par un commit
  compensatoire supplémentaire (ce retour arrière est donc lui-même une entrée d'annulation).
- Les empreintes verrouillées (dans KiCad ou par l'intention) et les composants que vous avez déplacés à la main ne sont jamais déplacés.
- Limites : 50 étapes par transaction et 1000 par session d'agent ; après 5 étapes sans amélioration ou 3 retours arrière, les écritures de l'agent
  s'arrêtent jusqu'à ce que vous appuyiez sur *Resume agents*.
- L'onglet **Controls** contient *Pause agents*, *Commit agent work* et *Roll back agent work* ; l'onglet Agents montre ses appels.

## 10. Annuler

Appuyez sur `Ctrl+Z` dans KiCad (cela annule la dernière étape, qui peut être celle de l'agent). copperlint remarque que la carte est revenue à un
état antérieur et le signale à l'agent lors de sa prochaine écriture (« revert detected ») ; l'agent doit alors relire la carte avant de
continuer. *Revert to checkpoint* dans l'onglet Controls revient en arrière de plusieurs étapes à la fois.

## 11. Arrêter

- *Clear overlays* (fenêtre, ou action de la barre d'outils si vous l'avez ajoutée) retire les marqueurs de la carte.
- Fermer l'onglet du navigateur n'arrête rien. *Close session* dans l'onglet Controls termine la session ; la carte reste telle quelle.
- *Stop copperlint* dans l'onglet Controls (appuyez deux fois) arrête le démon, tout comme `uv run copperlint stop`. Sinon, il se termine de lui-même après 60 minutes sans fenêtre ouverte, sans tâche en cours
  ni transaction ouverte. Si KiCad se ferme en premier, la session se reconnecte quand KiCad revient (avec 2 à 10 secondes d'attente entre les tentatives).
- `uv run copperlint status` indique si un démon tourne et quelles sont ses sessions.

## Dépannage

| Problème | Cause et solution |
| --- | --- |
| Aucun bouton **copperlint** après l'installation depuis le Plugin and Content Manager | KiCad construit encore l'environnement Python du plugin (quelques secondes), ou l'API est désactivée. Patientez, puis rouvrez l'éditeur de PCB ; si le bouton reste absent, utilisez *Recreate Plugin Environment* (voir plus haut). Sous Linux, `python3` avec le module `venv` doit être dans le `PATH`. |
| La page copperlint indique que l'installation a échoué | Pas de réseau, un proxy, ou GitHub injoignable. *Details* sur la page affiche la sortie de pip. Rétablissez la connexion et appuyez de nouveau sur le bouton : l'installation est relancée. |
| Aucun bouton **copperlint** dans l'éditeur de PCB (installation développeur) | Le dossier du plugin n'est pas celui que lit KiCad (vérifiez avec `install-plugin --print-dir`), KiCad n'a pas été redémarré ou actualisé (*Tools > External Plugins > Refresh Plugins*), aucun interpréteur Python n'est choisi dans *Preferences > Plugins*, ou vous êtes dans le gestionnaire de projets et non dans l'éditeur de PCB. |
| Le clic sur le bouton ne fait rien | Une page copperlint devrait s'ouvrir aussitôt dans le navigateur. Si aucune ne s'ouvre, la boîte d'erreur (Windows) ou la sortie stderr de KiCad nomme le problème. Cas fréquent : la copie du dépôt ou son `.venv` a été déplacée ou reconstruite après `install-plugin` ; exécutez de nouveau `install-plugin`. |
| « Cannot connect to KiCad » ou *No running KiCad ... found* dans la boîte de dialogue Open | L'API est désactivée (étape 2) ou KiCad n'a pas été redémarré après son activation. Un KiCad sans carte ouverte, ou encore en chargement, ne répond pas encore. Avec un KiCad Flatpak, le dossier des plugins et le socket se trouvent sous `~/.var/app/org.kicad.KiCad/` (utilisez `--dest` pour le dossier). |
| Plusieurs fenêtres KiCad | Le bouton de la barre d'outils utilise toujours le KiCad dans lequel on a cliqué. La boîte de dialogue **Open...** liste toutes les instances qu'elle peut atteindre. Sous **Windows, seul le premier KiCad démarré a un point d'accès d'API** ; les autres ne peuvent pas être rattachés. Sous Linux et macOS, chaque instance a son propre socket. |
| Les constats ne changent pas après une modification | Les déplacements, rotations, retournements de composants, les pistes, vias, zones, le contour et les listes de nets sont suivis automatiquement (le cuivre quelques secondes plus tard). Les modifications de pastilles ne le sont pas : appuyez sur *Lint now*. Le cuivre n'est vérifié que tant que la fenêtre copperlint est visible. Si le badge indique *busy*, une boîte de dialogue KiCad ou un glisser-déposer est en cours. |
| Les superpositions sont bloquées, obsolètes ou absentes | La couche de superposition n'est pas activée dans la configuration de la carte de KiCad, aucune couche n'a été définie dans Controls, ou les marqueurs sont obsolètes après des modifications : *Refresh overlays*. *Clear overlays* retire tous les marqueurs créés par copperlint ; ce sont de simples cercles, donc `Ctrl+Z` fonctionne aussi. |
| La fenêtre indique *Login expired* ou *Daemon stopped* | Le démon a redémarré ou s'est arrêté. Cliquez de nouveau sur le bouton de la barre d'outils ou exécutez `uv run copperlint app`. |
| Port utilisé ou « another process holds the daemon lock » | Par défaut, le démon prend n'importe quel port libre : un conflit n'a donc lieu qu'avec un `--port` fixe. Exécutez `uv run copperlint status` ; s'il montre un démon, `copperlint stop`. S'il n'en montre aucun mais que l'erreur persiste, terminez le processus Python `copperlint` résiduel dans le gestionnaire des tâches. |
| L'agent a ouvert une seconde session sur le même KiCad | Cela ne devrait pas arriver : `open_session` en direct sans socket renvoie la session ouverte par le plugin (ou l'unique session en direct, s'il n'y en a qu'une). Si vous exécutez plusieurs KiCad, l'agent doit passer `kicad_socket`. |

## Différences entre systèmes

| | Windows | macOS | Linux |
| --- | --- | --- | --- |
| Dossier des plugins | `Documents\KiCad\10.0\plugins` | `~/Documents/KiCad/10.0/plugins` | `~/.local/share/kicad/10.0/plugins` |
| Point d'accès de l'API KiCad | tube nommé, première instance seulement | socket Unix `/tmp/kicad/api.sock`, puis `api-<pid>.sock` | comme macOS (Flatpak : sous `~/.var/app/org.kicad.KiCad/`) |
| Erreur du bouton | boîte de message | stderr seulement | stderr seulement |
| Fichiers du démon | `%LOCALAPPDATA%\copperlint` | `~/.cache/copperlint/run`, `~/.local/share/copperlint` | `$XDG_RUNTIME_DIR/copperlint`, `~/.local/share/copperlint` |

## Ce qui a été vérifié

Le pont (étapes 5 à 7 et 9 : lecture, déplacement, une entrée d'annulation par étape, composants déplacés par l'utilisateur devenant figés (holds), détection de l'annulation) est testé avec
KiCad 10.0.8 dans un conteneur. Les scripts du plugin et le traitement par le démon des actions de la barre d'outils sont couverts par des tests avec un
KiCad simulé. Le bouton de la barre d'outils lui-même, et l'installation depuis le Plugin and Content Manager, n'ont pas encore été confirmés sur un vrai KiCad de bureau, et rien n'a été exécuté sous macOS (ses chemins suivent la convention de KiCad) : s'il n'apparaît pas, utilisez
`copperlint app` et **Attach**, et signalez-le s'il vous plaît.
