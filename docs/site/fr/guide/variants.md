---
translates: f5c2d10c88ff
---

# Variantes de placement

Une exécution donne un seul placement. Si vous voulez choisir, copperlint peut produire plusieurs candidats pour toute
la carte ou pour un groupe de composants (un sous-circuit), les classer et les montrer côte à côte. Vous comparez et
vous choisissez. Rien ne bouge avant que vous appuyiez sur **Apply**.

Les candidats et la carte de couleurs sont des aperçus. Ils sont calculés sur des copies et dessinés en fantômes sur
l'image de la carte. Seule une personne applique un candidat, dans la fenêtre. Un agent peut lancer un ensemble et le
lire, mais il ne peut pas en choisir un.

## Créer un ensemble

Ouvrez l'onglet **Variants**. En haut, écrivez le **Scope** (`board`, ou l'id d'un groupe) et le nombre de
**Candidates** (2 à 8), puis appuyez sur **Run candidates**. La carte ne change pas pendant la création. Un agent peut
demander la même chose avec `run_placer` et son argument `variants`, et lire le résultat avec `get_assembly`
(`kind: variants`) ; l'ensemble apparaît aussi dans cet onglet.

Les mêmes entrées donnent les mêmes candidats : un ensemble peut être refait avec le même résultat.

Pour toute la carte, chaque candidat retire tous les groupes de la carte et les replace tous, puis range les
composants isolés. Un groupe dont des composants sont tenus par des pistes n'est pas replacé, et l'ensemble le signale
comme conservé ; ses composants qu'aucune piste ne tient peuvent encore bouger un peu quand les composants isolés sont rangés. L'ensemble porte aussi la carte telle qu'elle est, comme référence de comparaison ; ce n'est pas un
candidat et on ne peut pas la choisir.

Un ensemble qui ne peut pas être créé le dit tout de suite, et aucun candidat n'est produit :

- il n'y a pas de plan d'assemblage (proposez-en un et approuvez-le d'abord) ;
- des pistes tiennent tous les composants qu'une exécution pourrait déplacer, ou un composant de chaque groupe placé
  (supprimez ces pistes dans KiCad) ;
- rien sur la carte n'a encore été placé par Assemble (lancez Assemble d'abord).

## Lire le tableau

Chaque ligne est un candidat : **Rank**, **Name**, **Strategy**, HARD, SOFT, **Moved** (composants), **Open (coarse)** et,
pour les candidats routés, **Routed** (taux), **Vias** et **Open**. Un clic sur une colonne trie selon elle. La première ligne, en italique, est la référence : la carte telle qu'elle est maintenant, notée de la même façon. C'est l'exécution par défaut à laquelle chaque candidat est comparé ; elle n'a pas de rang et ne peut pas être choisie. Au-dessus du tableau figurent les groupes laissés fixes (non replacés, avec la raison) ; tous les autres groupes du périmètre ont été variés.

Le classement place d'abord le moins de constats HARD, puis leur ampleur, puis le nombre approximatif de liaisons
ouvertes, puis SOFT. Ce nombre approximatif est une estimation. Un candidat routé sur une copie est reclassé parmi les
routés d'après le lint de cette copie. Les autres colonnes, comme la dispersion, ne servent qu'à la lecture. Un candidat
qui n'a pas abouti affiche **failed** et ne peut pas être choisi.

## En comparer deux

Deux images, **A** et **B**, sont côte à côte, avec le même zoom et un défilement commun. Sélectionnez une ligne pour A
et appuyez sur **Space** pour mettre une autre ligne en B. **X** les échange. Sous chaque image figurent ses chiffres :
taux de routage, vias et liaisons ouvertes, ou « Coarse only ».

Boutons d'affichage :

- **Ghost tracks (T)** : les pistes d'une copie routée, en traits pâles.
- **Heat tiles (C)** : où le câblage serait dense.
- **Open links (N)** : les liaisons encore non routées.
- **Differences (D)** : les composants déplacés par rapport à la carte.

**Route fully (R)** route le candidat choisi sur une copie pour que son image montre de vraies pistes. Le routage n'est
qu'un aperçu : les pistes ne sont jamais appliquées à votre carte et la copie n'est pas gardée à côté d'elle. La copie est faite à partir de la carte telle qu'elle est maintenant dans votre session, donc les déplacements et pistes non enregistrés comptent.

Si le routeur a fermé une connexion alors qu'une règle HARD est enfreinte, un avertissement sous l'image l'indique et
liste les cinq premières. Le document de routage d'un candidat énumère aussi, sous `needs_sim`, les tronçons couplés que `MS-DIG-AWAY`, `MS-CLK-ADC` et `NOISE-3W` laissent passer sans les juger (les mêmes entrées que le fichier de résultat de route ; les 50 premières, le reste est compté dans `needs_sim_more`). Vérifiez-les dans une simulation de circuit. La fenêtre affiche le nombre sous l'image, avec les premiers.

## Touches

Haut et Bas, ou J et K, choisissent une ligne. 1 à 9 sautent à une ligne. Space fixe B, X échange, T, C, N et D sont les
boutons ci-dessus, R route, Entrée affiche l'aperçu, Échap l'abandonne. Les touches agissent quand le panneau a le
focus, et chaque touche a aussi un bouton.

## Aperçu, puis Apply

**Entrée** (ou le bouton **Preview**) montre le candidat en fantômes et le nombre de HARD avant et après. Ensuite :

- **Apply** applique tous les déplacements à la carte en une seule étape. Dans KiCad, **Ctrl+Z** annule toute l'étape.
  Cela ne marche que sur la carte pour laquelle le candidat a été fait.
- **Discard** abandonne l'aperçu.

copperlint refuse le choix, sans rien changer, quand :

- il ferait monter le nombre de HARD, ou le contrôle du commit l'annulerait ;
- un de ses composants est verrouillé, retenu ou dans un groupe manuel, car un choix est tout ou rien ;
- la carte ou le plan ont changé depuis la création de l'ensemble (les lignes passent en gris et l'onglet demande de
  relancer).

Hors ligne, le choix va dans la copie séparée, jamais dans le fichier de la carte.

## Voir aussi

- L'[onglet Plan](plan-tab.md) et l'[assemblage par étapes](assembly.md), où les groupes sont préparés et placés.
- [Placer un groupe à la main](hand.md), avec la carte de couleurs **Where can it go?**.
- [Où une personne intervient](human-loop.md) pour les autres aperçus et la règle d'Apply.
- [Daemon et MCP](daemon-mcp.md) pour le côté agent.
