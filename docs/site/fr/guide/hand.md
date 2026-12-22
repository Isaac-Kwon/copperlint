---
translates: a149de0ae1fd
---

# Placer un groupe à la main

Par défaut, l'[assemblage par étapes](assembly.md) place chaque groupe : le chat de l'assembleur ou la politique par défaut
s'en charge. Pour un groupe que vous voulez disposer vous-même, comme une référence délicate ou un étage d'entrée, vous
pouvez indiquer qu'une personne le place. L'exécution laisse alors ces pièces tranquilles et ne vous attend que là où
elle a besoin de votre résultat.

## Qui place un groupe

Chaque groupe du [plan](plan-tab.md) a un **placement** à trois valeurs. Un groupe sans valeur propre hérite de celle du
groupe au-dessus ; sans valeur nulle part, l'IA le place, comme avant.

| Valeur | Signification |
| --- | --- |
| AI | l'exécution place le groupe, comme toujours |
| person | vous disposez les pièces et posez le groupe sur la carte ; avec Done, les pièces sont verrouillées (held), donc aucun agent, politique ou placer ne les déplace |
| person, inside | vous disposez les pièces à l'intérieur du groupe ; l'exécution peut ensuite déplacer et tourner le groupe comme un corps rigide en l'ajustant sur la carte, et la forme que vous avez faite est conservée |

La valeur se règle à trois endroits, tous des modifications du plan (un plan révisé perd sa révision, comme avec toute
modification) :

- la colonne **Placement** de l'arbre dans les onglets Assembly, Plan et Hand placement ;
- l'**interrupteur de toute l'exécution** dans l'onglet Assembly : *AI places all* (par défaut), *I place all* ou
  *Per group*, qui laisse chaque groupe à la valeur de sa colonne ;
- **Take over** dans la vue d'un groupe IA : il passe à *person* et s'ouvre. Le résultat de l'IA sert de point de départ.

Vous pouvez régler n'importe quelle valeur. Un agent ne peut proposer le passage de AI à person que comme proposition dans
la liste de revue du plan, et ne reprend jamais un groupe que vous avez.

## Où se trouve l'éditeur

L'éditeur est un panneau à côté de l'arbre du plan ; il montre un groupe à la fois. Deux façons de le voir :

- **Onglet Hand placement** : le même arbre avec le panneau toujours actif. Les groupes à placer à la main viennent en
  premier et l'arbre n'a pas de modifications de groupement (elles restent dans l'onglet Plan). L'onglet affiche un
  compte et indique quel groupe l'exécution attend.
- **Onglet Plan** : cochez **Placement** dans la barre d'outils pour activer le panneau à côté de l'arbre. Le pool de
  pièces à droite passe derrière un commutateur, pour y revenir. Le choix est mémorisé par la fenêtre.

Il faut une session de carte, en direct depuis KiCad ou hors ligne. Hors ligne, tout ce que vous appliquez va dans la
copie de session de la carte, jamais dans votre fichier.

L'arbre a des colonnes en plus : **Placement**, **Placed** (placées sur le total), **HARD** (constats du groupe) et
**Hand** (to do, in progress, done). Cliquez une ligne de groupe, ou appuyez sur Entrée, pour l'ouvrir. Cliquer une ligne
de pièce la sélectionne dans le panneau. On peut ouvrir n'importe quel groupe, même un groupe IA, mais il reste en
lecture seule tant que vous ne le reprenez pas.

## La vue du groupe

L'image cadre la région du groupe. Ses pièces sont en couleur pleine, toutes les autres sont atténuées et en lecture
seule. On voit le contour, les keepouts, l'emplacement du groupe et les cadres pâles des autres groupes. De fines lignes
relient les pastilles d'un net à l'intérieur du groupe, et une flèche par net part vers la pastille la plus proche hors du
groupe, avec le nom de cette pièce. Les nets d'alimentation et de masse sont une marque sur la pastille, pas des lignes.
Les constats qui touchent les pièces du groupe sont dessinés comme ailleurs dans la fenêtre. Les pièces pas encore sur la
carte attendent dans le **bac à pièces** sous l'image ; glissez-les sur l'image.

Le panneau latéral montre le score du groupe (HARD et SOFT, par règle), son évolution depuis l'ouverture, les constats (un
clic les met en évidence), la pièce choisie (référence, valeur, rotation, face, nets, held, locked) et la note et les
avertissements du contrôle du plan. Seules des grandeurs du lint sont affichées.

## Édition, brouillon et Apply

- Glissez pour déplacer ; la grille se règle dans la barre (Alt coupe l'accrochage).
- R et Maj+R tournent les pièces choisies de 90 degrés, le champ Rotation accepte n'importe quel angle.
- Les flèches décalent d'un pas de grille, avec Maj de dix.
- Sélection par cadre ou Maj+clic pour ajouter des pièces ; alignement à gauche, à droite, en haut, en bas ou sur les
  centres, répartition régulière, et les outils Row et Column.
- Retourner une pièce de l'autre côté se fait dans KiCad ; la fenêtre l'explique quand vous appuyez sur F.

Les modifications sont gardées comme **brouillon**. L'image montre aussitôt le brouillon, et un aperçu discret après
chaque geste montre le nouveau score et les constats sans toucher à la carte. La barre du brouillon compte les
changements (« N changes not applied ») et propose **Preview**, **Apply**, **Undo**, **Redo** et **Discard** (Ctrl+Entrée
applique).

**Apply** envoie tout le brouillon comme un seul changement : une entrée d'annulation dans KiCad en direct, une écriture
dans la copie hors ligne. La règle de tout changement de carte s'applique : si le nombre de constats HARD devait
augmenter, rien n'est appliqué et la barre dit lesquels ont augmenté. Le brouillon étant appliqué en bloc, des pièces qui
se croisent en chemin n'ont pas d'importance.

Trois autres garde-fous : seules les pièces du groupe ouvert bougent ; une pièce verrouillée dans KiCad ne bouge jamais ;
et si la carte a changé entre-temps (une modification dans KiCad, une étape de l'exécution), Apply est refusé car l'état
est périmé. La fenêtre relit alors la carte et propose de nouveau le brouillon comme positions sur la nouvelle carte, en
listant les changements dont les pièces ont bougé. Les pièces déplacées deviennent held, comme quand vous les déplacez
dans KiCad. Avec un brouillon en attente, ouvrir un autre groupe ou quitter l'onglet demande s'il faut appliquer, jeter
ou rester.

<a id="where-can-it-go"></a>

## Where can it go?

Dans la vue du groupe, choisissez exactement un composant et appuyez sur **Where can it go?**. La grille autour du
composant est colorée selon la façon dont le score du lint changerait si le composant était là. C'est en lecture seule :
rien ne bouge, et la carte n'est pas un choix. Un clic sur une cellule y place le composant dans votre brouillon, et
Apply le vérifie comme d'habitude.

- Les couleurs froides (bleu) sont meilleures que la position actuelle, les chaudes (orange) pires. Une cellule non
  remplie veut dire aucun changement. La légende donne l'échelle et la variation SOFT aux extrémités.
- Les cellules **verified** (pleines, avec un contour) ont été notées avec le lint complet. Les cellules **predicted**
  (pâles) sont des estimations rapides. L'infobulle dit laquelle c'est, avec la variation de HARD et de SOFT.
- Une cellule **hachurée** ferait monter HARD, donc Hand la refuserait. Une petite coche signifie que HARD baisserait.
- **Copper not re-priced** liste les règles qui lisent les pistes. Le cuivre ne bouge pas avec le composant : la carte
  laisse ces règles de côté au lieu de deviner.
- Si la carte ou le brouillon changent, la carte s'estompe et le dit. **Refresh** la refait ; elle ne se relance jamais
  seule.

## L'aide de copperlint

Les deux boutons n'agissent que sur demande, sans appel à l'IA, et mettent leur résultat dans le brouillon, pas sur la
carte.

- **Suggest** lance le placer sur ce seul groupe et montre le résultat en contours fantômes avec la différence de score.
  Utilisez-le en entier ou cliquez les fantômes un par un.
- **Tidy** supprime les chevauchements entre les pièces du groupe avec les plus petits déplacements.
- **Stage beside the board** dispose les pièces du groupe à côté du contour comme point de départ.

Ils laissent les pièces verrouillées tranquilles, et aussi vos pièces held, sauf si vous cochez **May move my held parts**.

## Éditer plutôt dans KiCad

**Edit in KiCad** sélectionne les empreintes du groupe dans KiCad et y zoome. Le panneau continue d'afficher le groupe et
se redessine à chaque relecture, de sorte que vous voyez le score pendant que vous déplacez les pièces là-bas. Les
déplacements dans KiCad sont les vôtres et ne sont pas contrôlés par la règle HARD ; les pièces deviennent held. **Show
the slot in KiCad** dessine à la demande l'emplacement du groupe sur la couche de superposition.

## Done

Appuyez sur **Done** quand le groupe est terminé. Il faut que toutes les pièces soient sur la carte (pour *person,
inside*, à l'intérieur de la zone du groupe) et qu'aucun constat HARD ne touche le groupe. Avec des constats HARD, vous
pouvez choisir **Done anyway** : les constats restent dans le rapport et l'exécution est informée que le groupe est
terminé avec eux. C'est votre décision, comme dans KiCad. Un brouillon doit d'abord être appliqué ou jeté. Done n'écrit
que le plan, jamais la carte : le groupe est marqué placed (ou staged, pour *person, inside*, tant que l'exécution ne l'a
pas ajusté sur la carte) et comme fait par vous, et les pièces sont held. **Reopen** annule.

**Let the AI place this group** rend le groupe à l'IA après confirmation. Vos verrouillages sur ses pièces restent ;
relâchez-les dans l'onglet Controls si l'IA doit les déplacer.

## Ce que fait l'exécution

L'exécution continue avec les groupes qui ne dépendent pas d'un groupe à la main et n'attend que si l'étape suivante en
a besoin : l'étape de pose du parent, ou quand il ne reste rien d'autre. L'étape d'un groupe à la main exige vous ; le
chat de l'assembleur et la politique ne peuvent pas répondre et l'ignorer est aussi refusé. Seules les réponses de la
fenêtre comptent. Pendant l'attente, l'onglet Hand placement et un message nomment les groupes encore ouverts. Les agents
ne peuvent pas déplacer les pièces d'un groupe à la main ouvert.
