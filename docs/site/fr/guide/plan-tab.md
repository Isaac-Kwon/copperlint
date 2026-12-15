---
translates: 8d45f34bf622
---

# L'onglet Plan

L'onglet Plan de la fenêtre copperlint montre le plan de l'[assemblage par étapes](assembly.md) sous forme d'arbre de
groupes et de composants, et permet de le modifier. Le plan est le fichier `copperlint/assembly.yaml` ; le modifier ne
déplace rien sur la carte. L'onglet exige une session de carte, en direct depuis KiCad ou hors ligne. Avec un simple
rapport, il est vide. Le chiffre 9 l'ouvre.

## Démarrer un plan

Quand il n'y a pas de plan, choisissez comment commencer. Le plan est écrit aussitôt.

- **Start empty** : aucun groupe.
- **One group per schematic sheet** : les groupes s'imbriquent comme les feuilles. Avec *Let copperlint form small groups
  inside each sheet* (activé par défaut), les condensateurs de découplage, les composants du régulateur et similaires sont
  rassemblés sous leur circuit intégré.
- **Start from the automatic proposal** : le brouillon que copperlint établit à partir de la netlist et de l'intention de
  conception.
- **Ask the AI planner** ouvre le [chat IA](ai-chat.md), où le rôle de planificateur peut proposer les groupes.

## Lire l'arbre

La partie gauche est le plan. Une ligne de groupe indique qui l'a créé (planificateur IA, proposeur, personne ou
remplissage), son id, son libellé, son genre, son domaine et sa région (une région héritée est estompée), ses composants
propres et son total, son état (todo, staged, placed ou skipped) et les avertissements du contrôle du plan, comme *big
group*, *single part*, *nested deep* ou *parts that fit another group*. Ces avertissements sont des conseils et ne
bloquent rien.

Une ligne de composant indique la référence, la valeur, l'empreinte, la feuille et la raison pour laquelle le composant
est dans son groupe, ainsi que les marques *seed* (le composant autour duquel un groupe est construit), *held*, *locked* et
*left out on purpose*.

La partie droite, **Not in any group**, liste les autres composants, regroupés par feuille, genre, valeur ou boîtier.
Chaque côté a son propre filtre. *Collapse to groups* masque les composants, *Expand to parts* les affiche, et la ligne
au-dessus de l'arbre compte groupes et composants.

## Choisir des composants

Cliquez sur une ligne pour la choisir, Ctrl+clic pour en ajouter ou en retirer une, Maj+clic pour une plage. Un choix
simple d'un côté efface les choix de l'autre. **Clear** retire les choix. La ligne au-dessus de l'arbre indique d'où
viennent les choix : *Picked here*, ou *Selected in KiCad* avec l'heure à laquelle ils ont été pris. Avec une carte en
direct, un double-clic ou Entrée sur une ligne sélectionne dans KiCad le composant, ou tous les composants du groupe, et
zoome dessus ; voir la section « Le schéma KiCad » en bas de page.

## Modifier

| Action | Touche | Effet |
| --- | --- | --- |
| New group | `n` | crée un groupe avec les composants et groupes choisis, avec libellé, id, genre, domaine et groupe parent ; sans id, il en tire un du libellé ou du premier composant |
| Move to... | `m` | déplace les choix dans un groupe ; sans groupe cible, les composants vont au pool et les groupes au niveau supérieur |
| Edit | F2 | libellé, genre, domaine, région, marge et note d'un groupe |
| Merge into... | | fusionne un groupe dans un autre qui n'est pas en dessous |
| Dissolve | Suppr sur un groupe | supprime un groupe ; ses composants vont au groupe du dessus ou au pool (demande confirmation) |
| Up, Down | Alt+Haut, Alt+Bas | déplace un groupe parmi ses voisins ; cet ordre est l'ordre d'assemblage |
| To the pool | Suppr sur un composant | sort les composants de leur groupe |
| Leave out on purpose | | note que des composants n'appartiennent à aucun groupe, avec une raison facultative |
| Remove the mark | | annule ce qui précède |

On peut aussi glisser : des lignes sur un groupe, des groupes sur *Drop groups here for the top level*, et des composants
vers la partie droite pour les sortir. Un groupe dont le dernier composant et le dernier groupe enfant sont partis est
supprimé.

Dans un arbre, les flèches, Début et Fin déplacent, Droite et Gauche ouvrent et ferment un groupe, `*` ouvre tous les
groupes à côté du groupe courant, Espace choisit, Ctrl+A choisit tous les composants visibles et Échap efface les choix.

## Brouillon et Save

Les modifications sont d'abord conservées comme **brouillon** dans la fenêtre. L'arbre montre le plan tel que *Save* l'écrirait,
chaque étape est vérifiée sans écrire, et une étape qui donnerait un plan invalide est refusée avec la raison. La barre du
brouillon compte les modifications non enregistrées, et un point marque l'onglet.

- **Save** (Ctrl+S) écrit le brouillon. **Undo** (Ctrl+Z), **Redo** (Ctrl+Y ou Ctrl+Maj+Z) et **Discard** n'agissent que sur
  le brouillon ; les modifications déjà enregistrées ne s'annulent pas d'ici.
- Un brouillon contient jusqu'à 200 opérations de modification (une action peut en comporter plusieurs). À partir de 180,
  la barre demande d'enregistrer.
- Le brouillon survit au rechargement de la page. Quand vous changez de carte, on vous demande de le garder ou de
  l'abandonner.
- Si le plan avait été relu et que vos modifications le changent, la barre indique qu'enregistrer fait perdre la relecture.
- Si le plan enregistré change pendant que vous modifiez (un planificateur ou une autre fenêtre l'a écrit), le brouillon
  est appliqué au nouveau plan. On vous demande de garder ou d'abandonner les étapes qui ne s'appliquent plus ou qui
  concernent un groupe modifié. Une étape qui ne s'applique pas bloque *Save* tant que vous ne l'avez pas résolue ou
  annulée. Si le changement n'est découvert qu'au *Save*, rien n'est enregistré : vérifiez le brouillon et enregistrez de
  nouveau.

Un groupe que vous créez ou modifiez est marqué comme le vôtre. La modification du plan par un agent ne peut ni le
changer ni le supprimer, sauf si l'agent déclare que vous l'avez demandé.

## Remplacer le plan

**Replace the plan...** repart de zéro (vide, par feuille ou depuis la proposition). Les modifications non enregistrées
doivent d'abord être enregistrées ou abandonnées. *Keep the groups people made or edited* est activé par défaut. La boîte
de dialogue indique combien de groupes seraient ajoutés, supprimés et modifiés avant que rien ne soit écrit, et le bouton
demande une dernière confirmation.

## Le schéma KiCad

La fenêtre ne lit ni n'écrit jamais le schéma. Elle s'y relie par le cross-probing de KiCad : un composant choisi dans
l'éditeur de schéma est sélectionné sur la carte, et la fenêtre lit cette sélection de la carte ; un composant sélectionné
sur la carte est montré par KiCad dans l'éditeur de schéma. Le lien ne fonctionne donc que lorsque la carte est ouverte en
direct depuis KiCad, et les boutons ci-dessous n'apparaissent qu'alors. Avec une carte hors ligne ou un rapport, ils sont
absents, et un double-clic indique que la sélection exige une carte en direct.

Pour que le cross-probing fonctionne, ouvrez le schéma et la carte depuis le gestionnaire de projet de KiCad, et non comme
des programmes séparés, et laissez activées les préférences de cross-probing de KiCad. Un éditeur de schéma et un éditeur
de carte lancés séparément ne communiquent pas, et copperlint n'y peut rien. Une aide au-dessus de l'arbre le rappelle
jusqu'à ce que vous la fermiez, et s'affiche toujours tant qu'aucun schéma ouvert n'est détecté. La seule question que
copperlint pose à KiCad au sujet du schéma est de savoir s'il y en a un d'ouvert.

- **Take the KiCad selection** choisit dans la fenêtre les composants actuellement sélectionnés dans KiCad, ouvre les
  groupes qui les contiennent et vide les deux filtres. Si aucun composant sélectionné n'est dans le plan, rien ne change et
  un message l'indique.
- **Follow the KiCad selection** fait de même à chaque changement de la sélection KiCad, si bien qu'un clic dans le schéma
  montre le composant dans l'arbre. Ce choix est conservé pour la session du navigateur. Une sélection faite depuis la
  fenêtre elle-même est reconnue et ne revient pas en boucle. Follow ne voit pas une désélection : KiCad garde l'ancienne
  sélection de la carte quand vous cliquez dans le vide du schéma, donc les choix restent jusqu'au prochain choix dans
  KiCad ou *Clear*.
- **Une ligne de groupe** sélectionne tous ses composants dans KiCad, et l'éditeur de schéma les montre. Le schéma montre
  une feuille à la fois. Quand les composants sont sur plusieurs feuilles, un petit menu propose tous les composants (sur
  la carte) ou une feuille avec son nombre de composants ; le schéma ne montre que les composants de la feuille choisie.
  Choisir tous les composants les sélectionne sur la carte, mais le schéma ne montre toujours qu'une feuille.

Limites : la fenêtre ne distingue pas une sélection faite dans le schéma d'une faite sur la carte, et dit seulement
*Selected in KiCad*. Seuls les composants du plan sont repris ; fils, symboles d'alimentation et textes ne sont pas des
composants. copperlint ne peut ni poser directement une sélection dans l'éditeur de schéma ni en lire les groupes : l'éditeur
de schéma de la version de KiCad testée ne répond presque à rien par l'API, tout passe donc par la carte. Cela a été testé
avec KiCad 10 sous Linux ; les autres versions et Windows ne sont pas vérifiés. Modifier le plan n'exige pas KiCad du tout.
