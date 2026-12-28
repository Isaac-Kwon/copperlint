---
translates: f7e26d989bbe
---

# Assemblage par étapes des grandes cartes

Une carte comportant de nombreux composants dépasse les capacités d'une seule passe du placeur, et un petit modèle local ne peut pas
la traiter d'un coup. L'assemblage par étapes construit donc la carte par morceaux : on place d'abord de petits groupes de
composants, puis on assemble les groupes, puis ce qui reste.

## Comment cela fonctionne

- **Un plan, du plus petit au plus grand.** Le plan est une liste de *clusters*. Les plus petits sont les *feuilles* : un
  CI avec les composants qu'une règle de placement lui lie (ses condensateurs de découplage, ses condensateurs de charge,
  son condensateur d'entrée, son réseau de contre-réaction, ses composants ESD, ses filtres). Les niveaux supérieurs sont
  regroupés par fonction : un bloc régulateur, une voie analogique, une section d'alimentation. Les composants qu'aucune règle
  ne lie à un CI ne sont pas forcés dans une feuille : ils sont construits avec leur bloc, ou placés en dernier, dans une
  étape de remplissage.
- **Les clusters sont élastiques.** Un cluster d'une étape se déplace d'une seule pièce, mais ses composants peuvent
  s'écarter un peu de leur emplacement idéal. Ce jeu est réglé par cluster et grandit d'étape en étape. Ce n'est qu'une
  limite de recherche : c'est toujours le lint qui décide à partir de quelle distance c'est trop loin (par exemple la
  distance d'un condensateur de découplage). Un condensateur qui doit se trouver plus loin à cause d'un plan ou d'un via
  reçoit une limite par composant proposée, que vous approuvez.
- **Mise en place à côté du contour.** Un cluster est d'abord construit à côté du contour de la carte, où il y a de la
  place, puis posé sur la carte. L'exception est un cluster dont le composant principal est déjà sur la carte : il est
  construit autour de ce composant là où il se trouve, et ses autres composants déjà sur la carte restent où ils sont.
  Quand les composants de la carte y ont été posés au hasard, `placement: untrusted` dans le plan place de nouveau chaque
  composant mobile, et ne laisse en place que les composants verrouillés, retenus (held) et routés (voir
  [planification](planning.md#when-the-parts-sit-anywhere)).
- **Chaque étape est vérifiée.** Chaque étape est une modification annulable (une seule annulation dans KiCad). Si elle
  fait augmenter le nombre de constats HARD, elle est annulée. Les composants verrouillés et retenus ne sont jamais
  déplacés. Seul le total compte : une étape qui supprime plus de constats HARD qu'elle n'en ajoute s'applique donc quand
  même. La fiche nomme alors les constats qu'elle ajoute (`new_hard_refs`, aussi sur la ligne de chaque candidat de
  l'étape *floor*) et sa note en indique le nombre ; l'entrée du journal de l'étape porte `new_hard`, et le résumé compte
  ces étapes sous `new_hard`.
- **Compactage.** Après la dernière étape floor et avant le fill, une étape compact rapproche les corps placés (un cluster d'une étape se déplace d'un seul bloc). Chaque corps, en commençant par le plus éloigné du centre, essaie des pas alignés sur la grille vers le centre des composants de la carte et vers les corps avec lesquels il partage des broches ; un pas n'est gardé que si aucun compte ni aucune grandeur HARD n'augmente et que l'objectif du placeur baisse. Les composants verrouillés, retenus et routés et les autres corps fixes restent où ils sont, et chaque corps reste dans sa région. L'étape n'utilise aucun nombre aléatoire et a un budget de travail (`work.compact_budget`, 0 la désactive) : la même carte, le même plan et la même graine donnent donc toujours la même carte. Elle agit sur ce que mesure PLACE-SPREAD (l'aire de l'enveloppe autour des composants libres par rapport à l'aire dont ils ont besoin) ; elle ne promet pas que la règle soit respectée.
- **Les composants routés restent.** Un composant dont un pad porte l'extrémité d'une piste ou un via est retenu par son
  cuivre : aucune étape ne le déplace, car ses pistes ne suivraient pas. Seul compte le cuivre du net propre du pad,
  et une piste seulement sur la couche cuivre propre du pad (un via ou un pad traversant couvre toutes les couches). Du
  cuivre isolé, ou le cuivre d'un autre net, sous un pad ne retient rien : un composant qu'une étape pose dessus peut donc
  encore bouger aux étapes suivantes. Les pistes de ses propres nets ne le retiennent pas non plus quand c'est une étape
  qui a posé le composant dessus : c'est l'exécution qui a fait ce contact, donc les étapes suivantes peuvent encore le
  déplacer. Une piste que vous tracez ensuite vers un tel composant, ou son déplacement à la main, fait de nouveau retenir
  le composant par son cuivre. Le placeur autonome se comporte de la même façon (`--move-routed` est désactivé par
  défaut). La fiche de chaque étape liste les composants routés de cette étape, et le résumé les compte. Contrairement au
  placeur, l'assemblage par étapes ne dispose d'aucune option pour les déplacer : pour que l'exécution déplace un composant
  routé, supprimez d'abord ses pistes et ses vias dans KiCad.
- **Une carte entièrement routée s'arrête tôt.** Quand les pistes retiennent tous les composants que l'exécution pourrait
  déplacer (tout composant ayant un net, sauf les composants verrouillés, retenus et mécaniques), aucune étape n'a d'action à
  effectuer. L'exécution s'arrête avec `copper` au lieu de parcourir des étapes vides : la fiche dit *N parts stay where their
  tracks hold them; remove those tracks in KiCad to let them move*, `auto` et la ligne de commande indiquent
  `stopped: copper`, et une réponse à une étape est refusée. Sur une carte routée, c'est le cas habituel. Une étape
  d'ancrage qui a encore un composant à poser sur son ancre s'exécute d'abord.

Le plan est un fichier, `copperlint/assembly.yaml`, à côté de l'intention de conception. Ce n'est pas de l'intention de
conception et il n'a pas besoin d'approbation. Écrire le plan ne change rien sur la carte.

## Qui fait le plan

Le regroupement vient d'un planificateur, en général un LLM : Claude Code via MCP, ou le chat IA dans le rôle *Planner*. Il
lit les documents du projet et le graphe des nets, vérifie le regroupement entier (blocs, groupes fonctionnels, leurs
membres, l'ordre, les régions et les notes) puis l'écrit en un seul appel. [Planifier une grande carte](planning.md) le
déroule pas à pas. L'automatisation ne fait que les petites parties à l'intérieur des groupes du planificateur : elle
rassemble sous leur CI les condensateurs de découplage, les composants de régulateur et les composants sur des broches
dédiées. Elle ne sort jamais un composant du groupe où le planificateur l'a mis. Les composants qu'aucun groupe ne nomme
restent libres et sont listés comme *non assignés*, de sorte que rien n'est abandonné en silence.

Quand aucun planificateur n'est disponible (ligne de commande, tests), la proposition automatique fait tout le plan : une
feuille par CI avec les composants qu'une règle lui lie, des blocs tirés des entrées d'intention approuvées et des feuilles
du schéma. Un bloc issu d'une feuille de schéma trop grand pour être construit d'une pièce (trop de composants hors de ses
clusters feuilles, ou trop grand pour la carte) est découpé selon les CI qu'il contient ; chaque composant va avec le CI auquel il est le plus câblé,
et la note de chaque nouveau cluster dit pourquoi.

## Relire le plan (facultatif)

Vous pouvez lire le plan et le marquer comme *revu* dans la fenêtre copperlint. L'exécution n'attend jamais cette revue. Si
vous dites à un agent de codage de continuer sans revue, il enregistre la revue comme *ignorée* sous son propre nom. Vous
seul pouvez poser *revu*. Le plan montre lequel des deux s'applique.

## Avec Claude Code via MCP

Claude Code (ou tout client MCP) planifie et exécute l'assemblage avec quatre éléments :

- `get_assembly` lit le plan : la proposition, le plan, un cluster, l'étape en cours sous forme de petite *fiche*, un
  résumé.
- `propose_assembly` écrit le plan. `start: planner` avec `plan` prend en un appel tout le regroupement du planificateur
  (texte YAML ou objet ; membres par référence). `fill` (activé par défaut) laisse l'automatisation former les petites
  feuilles à l'intérieur de chaque groupe. La réponse liste les composants non assignés. `start: proposal` écrit à la
  place le brouillon automatique. Les opérations d'édition modifient un plan plus tard, jusqu'à 200 par appel, vérifiées
  comme une seule séquence : ajouter, retirer (les membres vont au bloc parent), déplacer des membres, fusionner dans un
  autre cluster, imbrication, ordre, régions, jeu, et une note sur la raison. Utilisez `dry_run` pour vérifier sans
  écrire. Passez `expected_doc_hash` pour qu'une modification faite entre-temps ne soit pas écrasée.
- `assembly_step` répond à la fiche en cours : accepter, choisir l'un des candidats, réessayer, scinder, fusionner dans un
  autre cluster, ou ignorer. `auto` exécute la politique par défaut pour un certain nombre d'étapes.
- Le prompt `assemble_board` (dans Claude Code : `/mcp__copperlint__assemble_board`) déroule le tout.

## Les étapes d'une exécution

Une exécution parcourt le plan dans un ordre fixe. Chaque étape présente une *fiche* : l'étape, ce que la recherche a
trouvé et les réponses qu'elle accepte.

| Étape | Action | Réponses |
| --- | --- | --- |
| anchor | pose les composants ancrés sur leurs ancres et les connecteurs de bord sur le bord de la carte | accept, skip |
| stage | construit un cluster d'une seule pièce à côté de la carte | accept, retry, split, merge into another cluster, skip |
| floor | propose des emplacements sur la carte pour cette pièce | choose a site, retry, split, skip |
| compact | rapproche les corps placés (une fois, après le dernier floor) | accept, skip |
| fill | place les composants libres | accept, retry, skip |
| refine | lance le placeur sur toute la carte pour la peaufiner | accept, retry, skip |

Stage et floor se répètent pour chaque cluster dans l'ordre du plan. *Retry* relance la recherche avec une autre graine,
*split* coupe une feuille en deux ou dissout un bloc en ses enfants, *skip* laisse le cluster au remplissage.

`auto` répond avec la politique par défaut, qui n'a besoin d'aucun modèle :

- anchor, compact et refine : accepter ;
- stage : accepter quand le cluster n'a aucun constat HARD ; sinon scinder un bloc ou un cluster de trois composants ou
  plus, et ignorer le reste ;
- floor : choisir le premier emplacement qui n'ajoute aucun constat HARD ; sans cela, réessayer une fois en repoussant les
  composants placés, puis scinder un bloc ou ignorer une feuille ;
- fill : accepter, ou réessayer une fois avec les clusters placés un peu plus lâches quand cela ajoute des constats HARD ;
  quand une région n'a pas de place pour ses composants, attendre que vous interveniez ;
- le stage d'une feuille ou un floor que son budget de travail ou son arrêt de sécurité a interrompu est réessayé ; après
  trois réponses ratées sur un cluster, la politique ne fait plus que scinder ou ignorer.

L'ordre dans lequel les étapes floor prennent les clusters est par défaut celui du plan (`place.floor_order: plan`). Avec `place.floor_order: connected` (paramètre du plan, facultatif), après les clusters à graine fixée ou à grand composant vient celui qui partage le plus de broches avec ce qui est déjà placé, ce qui tend à raccourcir les nets entre groupes (la règle HPWL). La valeur par défaut ne change pas et le paramètre n'entre dans le hash du plan que lorsqu'il est défini.

`auto` s'arrête quand le plan est terminé, après le nombre d'étapes que vous avez donné, ou quand une étape vous attend
(`stopped: needs_person`) ou que le cuivre retient tous les composants (`stopped: copper`).

## Régions

Une région du plan (un coin, une extrémité d'un bord, une bande le long d'un bord, ou un polygone quelconque) contient le
groupe qui la nomme et tous les groupes en dessous ([planification](planning.md#4-give-groups-a-region) montre comment en
écrire une). L'exécution garde le courtyard de chaque composant dans sa région à chaque étape ; pour un connecteur
qui déborde exprès du bord de la carte, seule la partie à l'intérieur de la boîte englobante de la carte est vérifiée.
Quand une région est trop petite pour ce qu'elle contient, l'étape le dit et le remplissage vous attend plutôt que de
placer un composant à l'extérieur. Le résumé liste les composants qui se trouvent hors de leurs régions.

## De la place pour les pistes entre les composants

Les étapes ne serrent pas les composants courtyard contre courtyard : elles visent, entre courtyards voisins, la
largeur d'une piste plus son isolation, pour qu'une piste passe entre les pastilles de deux composants au lieu de changer
de couche. Les deux valeurs viennent de la classe de nets Default du projet KiCad à côté de la carte ; sans projet,
l'espace est de 0,4 mm. C'est une préférence, pas une
limite : là où un condensateur de découplage doit rester près de sa broche, ou quand la carte est pleine, les composants
sont plus proches. La valeur est le paramètre de plan `place.part_gap_mm` (0 serre autant que les règles HARD le
permettent). Si votre intention fixe un `gap_mm` pour la règle DFA-SPACE, c'est lui qui est utilisé. Le
[placeur](placer.md) garde le même espace sur la carte assemblée et ne referme donc pas la place. Les rapports de lint
ne changent pas : DFA-SPACE elle-même ne demande toujours aucun espace supplémentaire par défaut.

## Mêmes entrées, même carte

Chaque étape a un *budget de travail* : le plus grand nombre de placements candidats que sa recherche peut essayer (mis à
l'échelle du nombre de composants pour le remplissage et le refine). Une recherche se termine quand elle a fini ou que son
budget est épuisé, pas quand un délai expire (sauf pour l'arrêt de sécurité ci-dessous). La même carte, le même plan et la
même graine donnent donc la même carte sur n'importe quelle machine et sous n'importe quelle charge ; une machine plus
rapide y arrive seulement plus tôt. Les budgets sont des paramètres du plan :

| Paramètre | Défaut | Signification |
| --- | --- | --- |
| `split.stage_budget` | 200000 | candidats que chaque passage du placeur d'un stage peut essayer |
| `place.settle_budget` | 50000 | candidats que chaque stabilisation (settle) d'un candidat floor peut essayer |
| `work.compact_budget` | 20000 | candidats que l'étape compact peut essayer ; 0 la désactive |
| `work.fill_budget` | 400000 | candidats que le remplissage peut essayer, au minimum |
| `work.refine_budget` | 1000000 | candidats que chaque passage du placeur du refine peut essayer, au minimum |
| `work.part_budget` | 4000 | les budgets du remplissage et du refine montent jusqu'à ce nombre de candidats par composant traité |
| `split.stage_time_cap_s` | 3600 | limite de temps de sécurité (temps réel) d'une étape stage ou floor, en secondes |

Derrière chaque étape se trouve un *limite de temps de sécurité* (temps réel), qui ne met fin qu'à une recherche partie à la dérive :
`split.stage_time_cap_s` pour une étape stage ou floor, une heure fixe pour chaque passage du placeur du remplissage et du
refine. Quand il se déclenche, l'étape applique quand même le meilleur résultat qu'elle a trouvé, mais ce résultat dépend
de la vitesse et de la charge de la machine : il n'est donc pas reproductible. Ce n'est jamais silencieux : la fiche dit
*stopped by time (not reproducible)* et porte `time_capped: true`, l'entrée du journal de l'étape est marquée,
`get_assembly view=summary` compte ces étapes sous `time_capped`, et `auto` les liste sous `time_capped`. Réessayez
l'étape ; si une étape stage ou floor atteint sans cesse l'arrêt de sécurité, augmentez `split.stage_time_cap_s`. Pour une
telle étape, l'identifiant de la fiche dépend aussi du résultat : si l'étape est préparée de nouveau (par exemple après
une annulation de votre part), la recherche peut se terminer autrement et la fiche reçoit un nouvel identifiant ; le chat
l'affiche alors comme une nouvelle fiche et refuse une réponse à l'ancienne.

Un fichier de plan écrit avant les budgets de travail porte `split.stage_time_cap_s: 30`, qui était alors l'arrêt normal
du stage : l'ancienne valeur par défaut, écrite dans chaque plan, pas un choix. Un plan avec exactement 30 et sans groupe
`work` est donc lu comme l'arrêt de sécurité de 3600 s, et `get_assembly view=summary` le dit sous `notes` (*old 30 s stage
limit read as the 3600 s safety stop*). Le fichier du plan n'est pas réécrit : il garde ses octets et son hachage de plan.
Pour garder volontairement un arrêt à 30 s, écrivez aussi le groupe `work` (même avec ses valeurs par défaut,
`{"op": "params", "params": {"work": {}}}` ; le plan le conserve alors) ou une autre valeur comme 31.

## Répondre aux étapes : le chat, la fenêtre et vous

Outre Claude Code, deux endroits exécutent les étapes :

- Le rôle **Assembler** du [chat IA](ai-chat.md#assembler) laisse un petit modèle local répondre à une fiche à la fois en
  choisissant un numéro dans un court menu.
- L'onglet **Assembly** de la fenêtre montre le plan, la fiche en cours et ses réponses, dessine les clusters sur l'image
  de la carte ou dans KiCad, et laisse copperlint décider d'un certain nombre d'étapes.

Une étape attend une personne quand un modèle y a échoué deux fois, ou quand une région n'a pas de place pour les
composants qu'elle contient. Ni un modèle ni la politique par défaut ne peuvent y répondre. Le chat et l'onglet Assembly
la montrent avec un bouton par réponse, le choix de copperlint marqué ; *Let copperlint decide the rest* envoie ce choix
comme votre réponse et laisse la politique continuer jusqu'à la prochaine étape qui a besoin de vous. Seule une personne
connectée à la fenêtre copperlint peut envoyer une telle réponse, jamais un client MCP ni le modèle du chat.

Chaque réponse nomme la fiche à laquelle elle a été donnée (`card_id`). L'identifiant de la fiche change quand la carte, le
plan ou les composants retenus changent : une réponse à une fiche qui n'est plus la fiche courante est donc refusée, et la
fiche courante est affichée à la place. Le [chat IA](ai-chat.md#a-step-that-waits-for-you) donne les détails, ce que cela
protège et ce que cela ne protège pas.

## En ligne de commande

```bash
copperlint assemble BOARD.kicad_pcb --out build/assembled
```

La commande travaille hors ligne sur une copie séparée. Elle ne modifie jamais la carte source, et elle refuse un dossier de
sortie qui est le dossier même de la carte. Elle fait un plan avec le proposeur quand il n'y en a pas (ou avec
`--propose`), exécute la politique par défaut et écrit dans le dossier de sortie :

- la copie placée de la carte ;
- le plan, `copperlint/assembly.yaml` ;
- un court rapport, `assembly-report.md` et `assembly-report.json` : étapes, clusters ignorés, constats HARD avant et
  après, et durée. `time_capped` vaut true quand `--time-cap` a arrêté l'exécution ou qu'un arrêt de sécurité d'étape l'a
  interrompue (`steps.time_capped` compte ces étapes) ; le résultat n'est alors pas reproductible.

| Option | Signification |
| --- | --- |
| `--plan PATH` | utiliser ce plan (par défaut : `copperlint/assembly.yaml` à côté de la carte, s'il y en a un) |
| `--propose` | ignorer tout fichier de plan et faire une nouvelle proposition |
| `--policy default` | la politique des étapes (la seule pour l'instant) |
| `--max-steps N` | s'arrêter après N étapes |
| `--seed N` | graine du plan ; la même graine donne le même résultat |
| `--time-cap S` | ne plus lancer de nouvelles étapes après S secondes (le résultat n'est alors pas reproductible) |
| `--intent PATH`, `--fab NAME` | intention de conception et profil de fabricant, comme pour `copperlint place` |
| `--candidates N` | assembler la carte de N façons (1 à 8), router chacune et garder celle qui se route le mieux (voir ci-dessous) |
| `--candidates-lns` | router les candidats avec la recherche à grand voisinage, comme `copperlint route --lns` |
| `--overwrite-copy` | remplacer une copie de sortie existante |

Le code de sortie est 0 quand aucun constat HARD ne concerne un composant mobile, 1 s'il en existe au moins un, et 2 en cas
d'erreur d'utilisation ou d'entrée.

### Plusieurs candidats

```bash
copperlint assemble BOARD.kicad_pcb --out build/assembled --candidates 4
```

Le premier candidat est l'assemblage tel qu'il s'exécute sans l'option. Pour chacun des suivants, copperlint prend les blocs
terminés du premier, les dispose à nouveau sur la carte pour obtenir des liaisons courtes (un petit plan d'implantation, avec
une graine différente à chaque fois) et assemble de nouveau en cherchant d'abord chaque bloc près de sa place dans ce plan. Un
bloc qui contient un composant verrouillé ou ancré, ou qui a une région, reste où il est ; un bloc qui ne trouve pas de site
propre près de sa place est placé comme d'habitude.

Chaque candidat est ensuite routé. Celui qui est gardé est le premier dans cet ordre : exécution terminée, moins de constats
HARD, moins de connexions ouvertes, coût SOFT le plus bas de la copie routée. L'assemblage ordinaire est l'un des candidats :
avec les mêmes options de routage, la carte gardée ne laisse donc jamais plus de connexions ouvertes que lui, sauf si elle
supprime un constat HARD. Le rapport les liste tous, et `candidates/0`, `candidates/1`, ... dans le dossier de sortie
contiennent la copie placée et la copie routée de chacun.

Cela prend plusieurs fois le temps d'un assemblage, car chaque candidat est assemblé et routé ; jusqu'à quatre s'exécutent en
même temps. Jugez avec `--candidates-lns` si vous routerez avec `--lns` : l'ordre peut différer.

## Dans le parcours et dans la fenêtre

L'étape *assembler* du [parcours](flow.md) se place entre l'approbation de l'intention de conception et le premier
placement. Elle est facultative sur les cartes de moins de 80 composants mobiles et *à faire* à partir de 80, jusqu'à ce
que chaque cluster soit placé ou ignoré. Quand beaucoup de composants changent d'un coup dans KiCad (par exemple après
*Update PCB from Schematic*), la fenêtre affiche un bandeau et copperlint ne les déplace pas avant que vous ayez choisi :
les retenir là où ils sont, ou les laisser mobiles.
