---
translates: 900b4d1e9b1f
---

# Router une copie

`copperlint route` route une carte avec des pistes, des vias et des plans de masse. Il fonctionne hors ligne : il lit la
carte et écrit une copie séparée. Aucune commande n'applique le routage à une carte ouverte dans KiCad.

```bash
copperlint route BOARD.kicad_pcb -o build/routed.kicad_pcb --lint --verify-drc
```

Les pistes, vias et zones existants sont conservés ; le routeur n'ajoute que des éléments. Le remplissage d'une zone qui sert de plan interne est recalculé quand la copie est remplie à nouveau. Les zones de plan d'une exécution antérieure de copperlint sont réutilisées, pas ajoutées deux fois. La même carte, les
mêmes options et la même intention donnent les mêmes éléments avec les mêmes identifiants.

## Ce qu'il écrit

| Fichier | Contenu |
| --- | --- |
| la copie (`-o`) | la carte avec les nouvelles zones, pistes et vias |
| `<copie>.route.json` | le résultat, au format [`copperlint/route@0`](../schemas/route.schema.json) ; `--result` désigne un autre fichier |
| `<radical de la copie>.kicad_dru` | règles de conception pour les pads qui se raccordent à leur plan de masse autrement que le réglage propre de la zone ; écrit seulement si nécessaire |

La commande refuse d'écrire la carte d'entrée, de remplacer une copie existante sans `--overwrite-copy`, ou de donner à la
copie un nom qui partagerait le `.kicad_dru` de l'entrée. Le fichier de résultat ne peut pas être un fichier du projet de
la carte d'entrée. Le `.kicad_dru` et le fichier de projet de l'entrée ne sont pas copiés à côté de la copie.

## Quels nets, et comment

Seuls les nets ayant au moins deux pads sont routés. Le périmètre est, dans cet ordre :

1. `--nets`, une liste de noms de nets ou `all` ;
2. sinon, les nets nommés par les entrées `routing` approuvées de l'[intention de conception](intent.md) ;
3. sinon, en l'absence de telle entrée, tous les nets.

Un net est soit relié par des **pistes**, soit traité en **plan de masse**. Les nets de masse sont traités en plan de masse, et `--pour` désigne d'autres nets. Sur une carte à quatre couches de cuivre ou plus, le routeur cherche d'abord des plans internes : une entrée `routing.planes` approuvée, les grandes zones de couche interne de la carte elle-même, ou l'empilement par défaut signal/masse/alimentation/signal. Les nets de masse et d'alimentation qui ont un plan passent par ce plan, chaque pad reçoit un via de dégagement, et le fichier de résultats les liste sous `planes`. Quand un net de masse n'a pas de plan, il est routé avec des pistes, sauf si `--pour` ou `--pour-layers` le désigne. Une entrée de routage peut fixer la méthode d'un net (`trace`, `pour` ou
`auto`). Avec `auto`, un net d'alimentation est aussi traité en plan de masse sur une carte à quatre couches de cuivre
ou plus, lorsque l'entrée lui affecte des couches. Une couche de cuivre ne porte le plan de masse que d'un seul net ;
un net qui ne trouve pas de couche libre pour son plan est routé avec des pistes, et une note le signale. La couche de
plan par défaut est la dernière couche de cuivre ; `--pour-layers` ou le champ `layers` de l'entrée en choisissent
d'autres.

Les pistes suivent des angles de 0 et 90 degrés et des diagonales, sur une grille déduite des règles. Leur largeur est
celle de la classe de nets, ou le `width_mm` de l'entrée de routage, et elle est élargie lorsque l'intention donne à la
classe de nets un courant maximal (IPC-2221). Les vias prennent la taille de la classe de nets, dans le diamètre de
perçage minimal et l'anneau annulaire minimal du profil de fabrication. Les paires différentielles ne sont pas routées
en tant que paires, et les longueurs ne sont pas égalisées.

## Raccordements des pads

Chaque pad d'un net en plan de masse, sur une couche de plan, reçoit une isolation thermique. Un pad exposé est raccordé
en plein. Une entrée de routage peut demander un autre raccordement pour un net (`thermal` ou `solid`) ou pour un pad
(`thermal`, `solid` ou `none`), avec une largeur de branche si besoin. Un pad sans cuivre sur une couche de plan est
raccordé par une piste, et rejoint le plan par un via. Un raccordement plein venant d'une entrée n'est utilisé que si
l'entrée est approuvée.

Pour les petits composants à deux pads, le routeur prédit le cuivre aux deux pads. Lorsque les deux côtés diffèrent trop,
il élargit la piste fine au niveau du pad ou réduit les branches de ce composant, pour limiter le risque de tombstoning.
Le fichier de résultat et le résumé affiché indiquent ce qui a été fait.

## Entrées de routage dans l'intention de conception

```yaml
routing:
  - id: main
    status: approved
    rationale: Ground on the bottom layer, supply tracks wider.
    scope: {nets: all, exclude_nets: [NC_TEST]}
    layers: [F.Cu, B.Cu]          # track layers
    nets:
      - {net: GND, method: pour}
      - {net: VIN, width_mm: 0.6, critical: true}
    joins:
      - {pad: J1.4, join: solid, reason: carries the return current}
    params: {grid_pitch_mm: 0.1}
```

Les nets critiques, ainsi que les classes de nets d'horloge et critiques, sont routés avant les autres. `params` accepte
aussi `via_cost`, `iterations` et `budget`. Deux entrées approuvées qui donnent à un même net une méthode ou des couches
différentes sont une erreur. `--include-proposed` utilise aussi les entrées proposées, mais n'en tire jamais un
raccordement plein. Le [schéma de l'intention](../schemas/intent.schema.json) décrit tous les champs.

## Zones de partition

Avec des `partitions` approuvées dans l'intention de conception, le routeur peut tenir chaque net hors des partitions
qui lui sont étrangères, lues comme le lint les lit : la région que mesure `PART-AD`, et les corps des convertisseurs,
des références et des composants analogiques de frontière que protège `AN-DIG-UNDER`.

- `--zones wall` ferme ces cellules aux nets étrangers. Quand une connexion n'a pas d'autre chemin, ou que sa recherche
  épuise sa limite par recherche, elle est routée une fois de plus à travers le mur : une connexion murée sans chemin
  de contournement est donc routée sans ses murs. Un budget d'unités épuisé peut encore en laisser une ouverte,
  comme sans zones, et rarement un via d'un chemin antérieur du même net peut bloquer l'emplacement de via d'une
  connexion ultérieure, comme tout terme de coût. Le résultat la compte dans
  `stats.zone_relaxed` et la liste avec son net sous `partition_zones.relaxed`.
- `--zones cost` ajoute plutôt un prix à chaque pas vers une telle cellule (`zone_mult` dans les `params` de routage, en
  millièmes d'un pas de base).
- `--zones off` route sans zones. Sans l'option, le paramètre de routage `zone_mode` décide ; sa valeur par défaut est
  `off`.

Quand le chemin d'une connexion a payé un prix de zone (y compris pour les paires qui n'ont un prix qu'en mode `wall`) ou un prix de trou dans le plan de référence, et que la région à prix dépasse la fenêtre de recherche, la connexion est cherchée une fois de plus dans une fenêtre plus large qui contient ces zones et les cellules du trou, afin de contourner une région à prix quand cela coûte moins. Le nouveau chemin n'est gardé que s'il est strictement moins cher.

Certaines paires reçoivent un prix même en mode `wall`, par exemple un net qui a un pad dans la partition. Le résultat
les liste avec la raison sous `partition_zones.cost_only`, et le résumé les affiche. Les nets traités en plan de masse
ne reçoivent ni mur ni prix, et les zones ne couvrent que les couches de pistes. Un net dont le `max_under_mm` propre
pour un corps protégé diffère de celui du corps (une entrée `limits` approuvée) ne reçoit ni mur ni prix sur ce corps,
car la zone ne porte qu'une tolérance ; une note du résultat le nomme. Une entrée de routage peut désactiver avec
`terms` les murs et les prix d'une règle pour les nets de sa portée (par exemple `terms: {PART-CROSS: off}`) : cela
vaut pour `PART-AD`, `AN-DIG-UNDER`, `PART-CROSS` et les règles de plan de référence `RET-PATH`, `RET-VIA` et
`STACK-REF`, et le contrôle d'intention avertit d'un interrupteur pour toute autre règle. Une carte sans partitions ne construit
aucune zone : son résultat est le même qu'avec `--zones off`. Quand une carte a des partitions mais qu'aucune zone
n'est construite (par exemple `PART-AD` est désactivée), une note du
résultat dit pourquoi.

Tant que `PART-CROSS` s'exécute, les nets que la règle juge sont aussi tenus hors de la bande de frontière en dehors
des fenêtres de traversée : les nets qui doivent traverser une frontière de partition (pistes de signal,
d'alimentation et de masse ; les nets coulés en sont exclus), les nets qui restent sur une partition au contour
`region_mm` dessiné ou à masse séparée, et, sur une partition analogique, les nets de signal des composants hors de
toute partition, qui n'y ont aucune fenêtre. Sur une partition à masse séparée sans `region_mm`, la bande suit le
contour de la zone de cuivre, là où la règle mesure. La bande est découpée avec la géométrie de la règle
elle-même et ne s'ouvre que là où une piste quitte la région dans une fenêtre de cette partition. Un net muré sans
connexion sous `partition_zones.relaxed` ne fait donc aucune traversée que la règle signale hors des fenêtres (la
recherche voit les axes des pistes entre les points de la grille, pas la courte liaison de la grille à une pastille).
Là où deux partitions partagent un contour, une traversée y compte une fois. Un net que les deux partitions jugent
peut traverser le tronçon commun à une fenêtre de l'une ou l'autre partition, car la règle y accepte les deux : sa
bande figure sous `<id de partition>:shared` et s'ouvre aux fenêtres des deux partitions là où les deux contours
suivent une même droite avec les régions de part et d'autre. Une partition qui a plusieurs voisines de ce genre
reçoit une bande par ensemble de voisines qui jugent les mêmes nets, sous
`<id de partition>:shared:<ids des voisines reliés par +>` ; chacune ne s'ouvre qu'aux fenêtres de la partition
elle-même et à celles de ces voisines. Un net que seule l'une des deux partitions juge s'en
tient aux fenêtres de cette partition. La recherche compte les
traversées comme la règle (une courte excursion de moins de `min_excursion_mm` ne compte pas), sur tout le cuivre d'un
net pris ensemble, et laisse de côté un endroit qu'elle ne peut pas juger avec certitude (près d'une fenêtre, à un
coin du contour qu'une piste coupe, près d'une courte extrémité de chemin) : elle n'en compte donc jamais plus que la
règle n'en signalerait pour le même cuivre. La bande elle-même reste fermée là où une
courte excursion ne compterait pas. Les traversées dans les fenêtres au-delà de `max_crossings` n'ont pas de prix.
`zone_wall_min_speed` ne touche pas ces nets : les nets qui traversent et les nets propres d'une partition sont murés
quelle que soit leur vitesse, et seuls les nets étrangers et les nets des composants hors de toute partition reçoivent
un prix à la place en dessous de ce seuil. Un net qui traverse et dont la fenêtre la plus proche est loin de son
chemin (le chemin par elle plus de trois fois plus long que le chemin droit entre ses pastilles dedans et dehors, et plus
long de plus de 10 mm) reçoit un prix sur la bande à la place, et le résultat l'indique avec la raison `far_window`.
Une zone dont aucune fenêtre n'ouvre la bande donne un prix à ses nets qui traversent, avec la raison `no_window`. Un
net muré que la première passe laisse ouvert est d'abord cherché une fois de plus, seul, avec ses zones. Une connexion qui ne peut traverser qu'à une fenêtre est cherchée vers les
fenêtres, et avec des zones une itération de négociation ne cherche à nouveau que les nets qui tiennent un conflit ou
dont un autre net a quitté la zone de recherche.

### Qui cède le passage

Là où les zones laissent encore deux nets vouloir les mêmes cellules, `--yield` (ou le paramètre de routage
`yield_by_speed`) dit lequel cède, selon le rang de vitesse de chaque net (quiet, slow, medium, fast) :

- `analog_first` (par défaut) : les nets calmes ne cèdent jamais. Ce sont les nets analogiques, de référence, hi-Z,
  de garde, de masse et d'alimentation, les nets entre un quartz et son circuit intégré, et tout net que le plan
  marque analogique (une chaîne de capteur, une paire symétrique, une broche analogique ou de référence d'un
  convertisseur, une classe de nets analog ou sensitive), quelle que soit leur vitesse. Les nets numériques cèdent,
  le plus lent d'abord, si bien qu'un net rapide est le moins dévié.
- `faster` : le net rapide cède d'abord ; les nets calmes jamais.
- `slower` : le net calme cède d'abord ; les nets rapides jamais.
- `off` : aucun n'est privilégié.

Un net qui ne cède jamais n'est jamais choisi pour céder ses murs à un autre net. S'il n'a aucun détour, la
nouvelle recherche assouplie ou le routage sans zones le fait quand même passer à travers ses murs, et les notes du
routage le disent. Ailleurs il est privilégié, sans
que le chemin le plus court lui soit promis : une cellule partagée lui coûte moins qu'aux autres, une ronde de
rip-up le route avant les nets en échec qui peuvent céder, et s'il reste ouvert la recherche le prend en premier.
Quand l'autre net n'a pas de détour, il peut quand même bouger. Les nets sont validés dans l'ordre du plan ; le
paramètre de routage `yield_commit_order: quiet_first` valide d'abord, dans leur groupe, les nets qui ne cèdent
jamais.

Avec `--zones wall`, quand les cellules surutilisées cessent de diminuer, un net muré qui peut céder et dont le
chemin a occupé des cellules surutilisées sur son mur ou à côté pendant plus de trois itérations de suite est routé
à travers ses murs (celui placé en tête de l'ordre ; à égalité, le plus
tardif dans le plan).
Une fois que le prix d'une cellule partagée a atteint son plafond, la négociation s'arrête après six itérations à ce
prix où les cellules surutilisées n'ont pas diminué et où aucun net n'a cédé, sauf si un net muré qui peut céder a
occupé des cellules surutilisées sur son mur ou à côté pendant une à trois itérations de suite, car il peut encore
céder. La passe qui suit la négociation, et qui route chaque net à l'écart de ceux qui le précèdent, règle les
cellules encore partagées.
Un net muré resté avec une connexion ouverte est routé une fois de plus sans ses zones, sauf si l'ordre de priorité est désactivé (`--yield off` ou `yield_by_speed: off` ; cette étape relève du passage de priorité ; la
recherche avec ses zones, décrite plus haut, s'exécute quel que soit `--yield`). Le
résultat liste ces connexions sous `partition_zones.relaxed` avec la cause `yield` ou `unzoned`, et
`partition_zones.per_net` les compte par net avec le rang du net, son facteur et la raison de ce rang ;
`params.costs` contient le facteur de chaque rang. L'ordre n'agit que lorsqu'une zone est construite.

### Des détours qui gardent leur plan de référence

Un net envoyé autour d'une zone peut perdre ce qui rendait son ancien chemin bon : le plan sous lui, un via de
retour près de son changement de couche. Quand une zone est construite, `--detour-reference on` (par défaut ;
aussi le paramètre de routage `detour_reference`) fait payer aux nets rapides et moyens ce prix dans la
recherche, à hauteur de ce que le lint signalerait :

- une piste au-dessus d'un trou ou d'une coupure dans le plan d'une couche voisine, pour les nets que `RET-PATH`
  juge. Le plan est le contour des zones des nets de plan sur la couche voisine de la piste (celles de la carte et
  celles du routeur), compté quand il couvre au moins `min_ref_coverage` de la carte ; la frontière entre deux nets
  de plan compte comme un trou. Comme dans la règle, un trou entre deux morceaux séparés du plan est une coupure et
  coûte toujours ; un vide dans un seul morceau ne coûte qu'à partir de `min_void_run_mm`, et la longueur à moins
  de `escape_mm` des extrémités et des vias de la piste n'est pas comptée.
- un via entre deux couches qui ont chacune une référence et n'en partagent aucune, loin d'un via de retour d'un
  net de masse ou de plan (`max_return_via_mm`, `min_return_vias`), pour les nets que `RET-VIA` juge. Les vias
  traversants et les pastilles traversantes de ces nets comptent comme retours, de même que les vias de plan du
  routeur.
- un via vers une couche de pistes sans plan de référence, pour les nets que `STACK-REF` juge. Ce n'est qu'un
  prix : la règle signale un coût par couche, pas par net. Quand aucune couche de pistes n'a de plan, il n'est pas
  construit.

Le poids et les paramètres de chaque règle s'appliquent comme dans le lint, et une règle désactivée n'ajoute
rien. Rien n'est muré : un net prend encore le trou quand tout autre chemin coûte plus. Les nets lents et calmes,
les nets coulés et un net qui a sa propre limite pour l'une de ces règles n'ont pas ce prix. Le résultat liste les
nets taxés par terme sous `partition_zones.detour_reference`. Les prix estiment ce que le lint signalerait : le
contour n'est pas le remplissage, donc les antipads, l'espace autour des pastilles et les pistes de la couche de
plan qui coupent son remplissage ne sont pas vus. Vérifiez le lint de la copie remplie. `--detour-reference off`
route comme avant.

## Zones et `kicad-cli`

Le routeur prévoit les zones des plans de masse mais ne les remplit pas. Lorsque `kicad-cli` est trouvé, les zones de la
copie sont remplies de nouveau (sur une copie temporaire de celle de copperlint), un net traité en plan de masse sur
deux couches ou plus reçoit des vias de couture, les pistes et vias pendants nouveaux sont supprimés, et les connexions
de chaque net sont comptées sur la carte remplie.

Sans `kicad-cli`, ou avec `--no-refill`, les zones sont écrites non remplies et les nets en plan de masse sont signalés
comme `poured_unverified` : remplissez la copie dans KiCad (touche B) et vérifiez-la.

## Lire le résultat

La commande indique le nombre de connexions routées, les raccordements des pads, chaque net qui n'est pas complet et, pour
chaque connexion ouverte, les deux broches et une raison (par exemple `blocked: no path on the grid`, `no drop via within
2 mm` ou `budget`). Lisez aussi les notes en fin de sortie.

- `--lint` vérifie l'entrée et la copie et affiche les constats HARD et le coût SOFT pour les deux, avec le nombre de
  `ROUTE-OPEN`, `ROUTE-VIA` et `TOMBSTONE`.
- `--verify-drc` lance le DRC de KiCad sur les deux et signale les nouveaux constats. Il a besoin de `kicad-cli`.

Le code de sortie est 2 pour une erreur d'utilisation ou d'entrée, 1 lorsque `--verify-drc` trouve de nouveaux constats
DRC, et 0 sinon. **Un code de sortie 0 ne signifie pas que tous les nets sont routés** : vérifiez le résumé ou le fichier
de résultat.

Le routeur peut fermer une connexion même si cela enfreint une règle HARD, par exemple un chemin plus long que la limite de longueur. Chaque constat HARD fermé ainsi figure sous `force_closed` dans le fichier de résultat, une entrée par constat et par net routé avec le nombre de ses connexions, et s'affiche comme `FORCE-CLOSED` dans le résumé ; `counts.force_closed` et l'onglet **Variants** comptent ces entrées. Le rapport de lint de la copie contient le constat.

Le fichier de résultat liste aussi, sous `needs_sim`, les tronçons couplés que `MS-DIG-AWAY`, `MS-CLK-ADC` et `NOISE-3W` laissent passer parce qu'ils restent dans leur tolérance, mais près de celle-ci (à `sim_margin_ratio` au plus en dessous, 20 % par défaut), ou, sur un réseau dont l'enregistrement `net_signals` approuvé marque la victime comme intolérante, parce qu'ils atteignent `sim_margin_ratio` (20 % par défaut) de la tolérance. Un tronçon couplé en dessous de cette part n'est pas listé, même sur un réseau sensible. Le lint ne les juge pas : vérifiez-les dans une simulation de circuit. Le résumé les affiche sous `NEEDS SIMULATION`. La liste utilise les paramètres par défaut des règles (la commande route n'a pas de `--param`) : un lint avec des paramètres modifiés peut donc lister d'autres tronçons. Elle est purement informative et ne modifie jamais un constat ni un coût.

## Options

| Option | Signification |
| --- | --- |
| `-o`, `--out PATH` | la nouvelle copie de la carte (obligatoire) |
| `--nets all\|NET[,NET...]` | nets à router ; peut être répétée |
| `--pour NET[,NET...]` | traiter aussi ces nets en plan de masse |
| `--pour-layers LAYER[,...]` | couches de plan (par défaut : la dernière couche de cuivre) |
| `--layers LAYER[,...]` | couches de pistes (par défaut : les couches des entrées de routage, sinon toutes les couches de cuivre sauf les couches de plan interne, à moins que l'empilement ne marque une couche `mixed`) |
| `--include-proposed` | utiliser aussi les entrées de routage proposées |
| `--zones off\|cost\|wall` | zones de partition (par défaut : le `zone_mode` de l'intention, sinon `off`) |
| `--yield analog_first\|faster\|slower\|off` | qui cède là où les zones laissent un conflit (par défaut : le `yield_by_speed` de l'intention, sinon `analog_first`) |
| `--detour-reference on\|off` | avec des zones, les nets rapides et moyens paient les coûts de plan de référence de leur chemin (par défaut : le `detour_reference` de l'intention, sinon `on`) |
| `--refill`, `--no-refill` | remplir de nouveau les zones de la copie avec `kicad-cli` (par défaut : activé lorsqu'il est trouvé) |
| `--verify-drc` | comparer le DRC de l'entrée et de la copie |
| `--lint` | vérifier avant et après |
| `--pitch MM` | pas de grille, au moins 0.05 (par défaut : issu des règles) |
| `--lns` | cherche les nets ouverts par une recherche à grand voisinage et relance le noyau sur le cuivre que le contrôle exact refuse (par défaut : désactivé) |
| `--units N`, `--budget N` | plafond des unités de travail (expansions de recherche), réparti entre les étapes du routeur ; les deux noms désignent la même option (par défaut : aucun) |
| `--seed N` | graine de la recherche à grand voisinage, donc sans effet hors `--lns` ; noté aussi dans le résultat |
| `--fab NAME`, `--intent PATH` | profil de fabrication et intention de conception |
| `--result PATH` | fichier de résultat |
| `--overwrite-copy` | remplacer une copie de sortie existante |
