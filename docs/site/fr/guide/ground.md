---
translates: 5c81d978eb30
---

# Plans de masse : lint, pour et refill

Cinq règles de lint de l'étape de routage jugent le cuivre de masse d'une carte routée, une sixième les pistes qui
traversent le contour d'une partition, et deux commandes, `copperlint pour`
et `copperlint refill`, écrivent des remplissages de masse dans une copie séparée de la carte. Les règles et tous leurs
paramètres figurent dans la [référence des règles](../rules/index.md).

## Ce que les règles vérifient

Elles tournent dans l'exécution normale du [lint](lint.md) dès que la carte a du cuivre : des zones pour les règles de plan de masse, des pistes pour `PART-CROSS`. Sans lui, la règle signale « non applicable ». Déplacer des composants
ne déplace pas le cuivre : elles ne jugent donc que des cartes routées. Une zone hachurée ou sans remplissage est signalée
comme inconnue (« remplissez à nouveau les zones dans KiCad »), jamais comme propre : les règles ne remplissent rien elles-mêmes.

| Règle | Trouve |
| --- | --- |
| `ISLAND` | Du cuivre de remplissage sans pad de son net dans son morceau (cuivre mort), et de grands morceaux reliés à leur net par moins de deux pads, vias ou pistes (faibles). Les zones sans net sont ignorées. |
| `PLANE-FRAG` | Un plan de masse coupé en plusieurs morceaux sur une couche, et de longs tronçons de pistes d'autres nets dans un plan de masse sur sa propre couche. Reliez les morceaux ou déplacez la piste vers une couche de signal. |
| `STITCH` | Des remplissages de masse sur deux couches de cuivre qui se recouvrent sans être reliés par assez de vias. La règle donne le point le plus éloigné d'un via de liaison ou d'un pin traversant, et la surface au-delà de la limite. |
| `EMC-EDGE-STITCH` | Une clôture de vias manquante au bord de la carte, là où les remplissages de masse de deux couches l'atteignent. |
| `GND-POLICY` | Un plan de masse qui ne suit pas le `ground_policy` d'une partition approuvée (voir plus bas). |
| `PART-CROSS` | Une piste qui traverse le contour d'une partition analogique ou numérique approuvée hors de ses fenêtres de passage (voir plus bas). Les nets de signal, d'alimentation et de masse sont jugés, sauf les nets que les faits marquent comme nets de plan (un net de plan de masse relève de `GND-POLICY`) et les nets sans cuivre. |

`EMC-EDGE-STITCH` ne tourne que si la carte donne `max_freq_mhz` (le pas vaut alors un vingtième de la longueur d'onde sur
FR-4, `er` 4,2) ou `pitch_mm` ; sans l'un ni l'autre, elle indique « non applicable ». `GND-POLICY` demande une partition
approuvée avec un `ground_policy` et une région.

Les seuils sont des valeurs par défaut heuristiques, aucune norme ne les fixe. Exemples : `ISLAND` juge faible un morceau
d'au moins `weak_min_area_mm2` (20) qui a moins de `min_links` (2) liaisons ; `STITCH` juge contre une grille carrée de
`pitch_mm` (10) ; `PLANE-FRAG` tolère `max_cut_mm` (5) de piste étrangère et ne juge les remplissages des couches externes
qu'avec `judge_outer_cuts`. On les remplace comme tout paramètre : pour toute la carte avec `--param RULE.name=value` ou
`rules.<RULE-ID>.params`, pour un net avec une entrée `limits` approuvée, voir [Intention de conception](intent.md). Chaque
constat indique d'où vient sa limite.

## Remplir sur une copie

```bash
copperlint pour BOARD -o COPY --net GND [--layers F.Cu,B.Cu|all] [--policy auto|solid|split]
                [--intent INTENT] [--fab FAB] [--stitch-pitch-mm MM] [--no-stitch]
                [--edge-fence --max-freq-mhz F] [--fence-band-mm MM]
                [--split-gap-mm MM] [--bridge-margin-mm MM]
                [--replace] [--no-refill] [--result FILE] [--overwrite-copy]
```

La commande n'écrit jamais `BOARD`. `COPY` est refusée si c'est l'entrée, si elle existe déjà (sans `--overwrite-copy`) ou
si elle se trouve dans un dossier privé du dépôt. Dans la copie, la commande :

1. ajoute une zone par couche remplie sur tout le contour de la carte, nommée `copperlint:pour:<net>:<layer>` (couches par
   défaut `F.Cu` et `B.Cu`) ;
2. remplit à nouveau les zones avec `kicad-cli`, sur sa propre copie temporaire ;
3. place des vias de couture du net sur une grille (`--stitch-pitch-mm`, 10 par défaut) là où les deux couches ont un
   remplissage de masse avec assez de place, puis remplit de nouveau ;
4. avec `--edge-fence --max-freq-mhz F`, place aussi une rangée de vias le long du bord, espacés d'un vingtième de la longueur
   d'onde à cette fréquence (bande par défaut `--fence-band-mm` 2).

Une couche qui contient déjà une zone à vous avec la priorité 0 est ignorée, car KiCad exige des priorités différentes pour
des zones qui se recouvrent ; le résultat dit quelle couche et pourquoi. Vos zones ne sont jamais modifiées, les empreintes
verrouillées jamais déplacées. `--replace` retire d'abord les zones, les zones de séparation et les vias de couture d'une
exécution précédente (et rien d'autre) ; sans lui, une zone `copperlint:pour:*` existante est refusée. Les mêmes options
donnent une copie identique à l'octet près.

Sans `kicad-cli`, ou avec `--no-refill`, les zones sont écrites non remplies, aucun via n'est placé, et le résultat le dit.

```bash
copperlint pour board.kicad_pcb -o board.pour.kicad_pcb --net GND --intent board.intent.yaml \
    --edge-fence --max-freq-mhz 2450
copperlint lint board.pour.kicad_pcb --intent board.intent.yaml --summary
```

Ouvrez la copie dans KiCad, vérifiez-la et reprenez ce que vous voulez. Pour seulement remplir à nouveau les zones d'une
copie :

```bash
copperlint refill BOARD -o COPY [--overwrite-copy]
copperlint wire ... --refill
```

`refill` écrit une copie dont chaque zone a été remplie à nouveau par `kicad-cli pcb drc --refill-zones --save-board` ;
`wire --refill` fait de même pour la copie câblée, et la note du résultat nomme la version de `kicad-cli`.

Codes de sortie de `pour` : `0` correct, `1` la copie a de nouveaux constats DRC par rapport à l'entrée, `2` erreur d'usage
ou d'entrée. `refill` renvoie `0` ou `2`.

## Coupé ou continu : `ground_policy`

Une entrée `partitions` approuvée de l'[intention de conception](intent.md) peut dire comment la masse traite la limite de
la partition :

```yaml
partitions:
  - id: ADC_ZONE
    kind: analog
    components: [U_ADC, C_ADC1, C_ADC2]
    boundary_components: [U_ADC]
    ground_policy: split_at_boundary   # ou solid_partitioned
    status: approved
```

La région est le polygone `region_mm` de l'entrée ou, à défaut, l'enveloppe convexe des courtyards de ses `components`.

- `split_at_boundary` : le cuivre de masse ne peut franchir la limite que sous les `boundary_components` (un CAN, un
  isolateur), la fenêtre de pont. `GND-POLICY` signale plus de `max_bridge_mm` (0,5) de franchissement ailleurs.
- `solid_partitioned` : le plan sous la partition doit former un seul morceau avec le plan alentour, sans fente le long de la
  limite plus longue que `max_gap_mm` (5).

`pour --policy auto` (par défaut) coupe quand une partition approuvée demande `split_at_boundary`, et remplit en continu
sinon ; `--policy solid` ou `--policy split` impose le choix. La coupure se fait avec des zones d'interdiction de remplissage
nommées `copperlint:split:*`, larges de `--split-gap-mm` (1 par défaut), laissées ouvertes sur `--bridge-margin-mm` (1 par
défaut) autour du courtyard de chaque composant de limite. Si une entrée `ground_domains` approuvée a deux nets de masse,
nommez-les tous deux avec `--net` ; le net de masse propre à la partition reçoit alors sa propre zone sur la partition.

## Traverser le contour d'une partition : `PART-CROSS`

Les pistes ont les mêmes fenêtres que la masse. Un net qui a une broche dans une partition analogique ou numérique et une
broche hors d'elle ne peut traverser le contour de la partition qu'à moins de `bridge_margin_mm` (1 mm) du courtyard d'un
composant de `boundary_components` ou, sur une partition `solid_partitioned`, d'un composant de pont d'une entrée
`ground_domains` approuvée. Sur une partition `split_at_boundary`, le remplissage ne s'ouvre qu'aux composants de limite :
eux seuls ouvrent une fenêtre, et le contour est celui le long duquel le remplissage est coupé. `PART-CROSS` signale :

- chaque traversée hors des fenêtres (coût : le nombre) ;
- plus de `max_crossings` (2) traversées d'un net dans les fenêtres, une limite réglable par net ou par partition ;
- sur une partition analogique, un net de signal que l'intention ne marque pas comme analogique et dont toutes les broches sont sur des composants hors de toute partition, quand son cuivre entre dans la partition : chaque traversée compte, les fenêtres ne l'excusent pas (les nets d'alimentation de tels composants ne sont pas jugés) ;
- sur un contour `region_mm` dessiné ou une partition `split_at_boundary`, un net dont toutes les broches sont sur les composants de la partition (membres ou composants de limite) mais dont le cuivre sort du contour et y revient : ces traversées doivent aussi passer par une fenêtre ;
- sur une partition `split_at_boundary` sans `region_mm`, un net que PART-AD traite comme étranger à la partition (une broche sur les composants de l'autre type et aucune sur ceux de celle-ci, par exemple un net numérique qui passe entre les composants analogiques), quand son cuivre traverse le contour le long duquel le remplissage est coupé : chaque traversée compte, les fenêtres ne l'excusent pas.

Une piste qui traverse et revient en moins de `min_excursion_mm` (0,5) de cuivre, comme un coin rogné, ne compte pas. Quand
deux partitions partagent un contour, une traversée à cet endroit est jugée une seule fois, par rapport aux fenêtres des
deux, et signalée une seule fois sous les deux identifiants. Quand le net est étranger à l'une des deux (le dernier cas
ci-dessus), la traversée est signalée une seule fois comme cette traversée étrangère, sous le seul identifiant de la
partition coupée : aucune fenêtre de l'autre partition ne l'excuse.

Partout ailleurs, un net étranger à la partition est laissé à PART-AD, qui le signale s'il court sur plus de
`min_net_inside_mm` dans la région de PART-AD : le polygone `region_mm` ou, sans lui, l'enveloppe de chaque groupe de
composants de la partition. Sur une partition coupée sans `region_mm`, le remplissage est coupé le long d'une seule
enveloppe autour de tous les composants, plus large que les enveloppes des groupes. Une piste étrangère entre deux
groupes se trouve donc à l'intérieur du contour de coupe et hors de la région de PART-AD ; c'est pourquoi `PART-CROSS`
y compte les traversées du contour de coupe. Un net étranger qui passe en plus dans l'enveloppe d'un groupe reçoit un
signalement de chaque règle : PART-AD pour la longueur dans l'enveloppe, `PART-CROSS` pour les traversées du contour de
coupe.

Un net étranger qui se termine sur un composant placé à l'intérieur du contour de coupe (un composant numérique entre
les composants analogiques) ne peut pas le contourner. Le signalement nomme alors le composant, et la correction est de
déplacer le composant hors du contour ou d'en faire un composant de la partition ; un nouveau routage seul ne le
supprime pas. Un composant verrouillé est indiqué comme verrouillé, et c'est à vous de le déplacer.

Listez le convertisseur, les isolateurs et les composants du filtre d'alimentation comme `boundary_components` des deux
partitions qu'ils relient : chaque ligne qui doit traverser a alors une fenêtre de chaque côté, et un remplissage coupé s'y
ouvre aussi. Une partition sans aucune fenêtre mais traversée est signalée une fois comme inconnue.

## Le fichier de résultats

À côté de la copie, `COPY.pour.json` (ou `--result FILE`) porte `schema: copperlint/pour@0`. Il liste chaque zone, chaque
zone d'interdiction et chaque via ajoutés, la politique demandée et celle utilisée, l'état du remplissage et de la couture
(avec la raison et les vias candidats rejetés), ainsi que le lint des plans de masse avant et après (constats et inconnues
par règle). Il contient aussi la variation du DRC KiCad par rapport à l'entrée remplie de la même façon, et des notes. La
commande affiche la même chose en résumé court. Les endroits que l'outil n'atteint pas, par exemple un pad de composant
qui gêne un via de couture, restent des constats de lint à corriger. Voir les [schémas](../schemas/index.md).

## Limites

- Les remplissages ne sont écrits que dans une copie séparée. Il n'y a pas de validation en direct des remplissages dans
  KiCad ; la carte ouverte n'est pas touchée.
- Les zones existantes restent telles quelles. Une couche avec votre zone de priorité 0 n'est pas remplie.
- `PART-CROSS` mesure une partition sans `region_mm` (et sans masse coupée) par rapport à la région de PART-AD : les
  enveloppes des groupes de ses composants. Une piste qui passe entre deux groupes traverse aussi ce contour, et un net
  étranger qui passe entre deux groupes sans entrer dans une enveloppe est hors de cette région : aucune des deux règles
  ne le signale. Dessinez `region_mm` pour une partition dont les traversées comptent.
- Sur une partition `split_at_boundary` sans `region_mm`, `PART-CROSS` ne signale un net étranger que là où son cuivre
  traverse le contour de coupe. Le cuivre de l'autre type qui se trouve entièrement à l'intérieur de ce contour et hors
  de toute enveloppe de groupe (les deux extrémités sur des composants placés entre les groupes) ne traverse rien, et
  PART-AD ne signale pas un composant de l'autre type placé là : aucune des deux règles ne les signale. Dessinez
  `region_mm` pour une telle partition : PART-AD mesure alors le cuivre et les composants étrangers par rapport au
  contour dessiné.
- Les seuils et les pas de grille et de clôture sont des valeurs heuristiques par défaut. C'est un point de départ à remplacer
  par carte ou par net, pas une validation.
- Le remplissage et la couture demandent `kicad-cli` : définissez `COPPERLINT_KICAD_CLI`, mettez-le dans le `PATH`
  ou laissez KiCad dans son dossier d'installation par défaut.
