---
translates: 6b9ed9cec591
---

# Où une personne intervient

copperlint décide beaucoup de choses seul : il classe les nets et les condensateurs, choisit les limites, lance le placeur
et laisse les agents travailler sur la carte. La fenêtre offre un endroit où voir chacune de ces décisions et la
contredire. Cette page liste ces endroits. Chacun écrit votre réponse, avec votre nom et une raison, dans le fichier du
plan (l'intention de conception). Aucun ne écrit dans le fichier de la carte : les modifications de la carte passent par
KiCad en une seule étape annulable, ou vont dans une copie séparée quand vous travaillez hors ligne.

La plupart des boîtes de dialogue demandent **Your name**. Le nom est enregistré avec la réponse, et la fenêtre s'en
souvient.

## Corriger un fait

Dans l'onglet Flow, la première étape (l'étape des composants) a un panneau **What copperlint classified**. Il liste ce
que copperlint a lu sur la carte, chaque élément avec la raison de cette lecture : le type d'un net, le net de plan d'un
domaine de masse, si un condensateur est un découplage, un bulk ou autre, le rôle d'un composant, son boîtier et sa
hauteur. Quand une hauteur est inconnue, le panneau indique d'où vient une valeur connue.

**Override...** sur une ligne ouvre une boîte de dialogue avec le champ, la nouvelle **Value**, **Why** et **Your name** ;
**Save correction** l'écrit. La correction est appliquée après le passage propre de copperlint et apparaît dans le
rapport, donc les règles qui dépendent du fait (proximité des découplages, règles de masse) utilisent votre valeur.
**Remove** retire une correction.

## Modifier ou rejeter une proposition

Les propositions du planificateur ou d'une skill sont listées dans la revue du plan (**Plan review and approval** dans
les outils). Chaque ligne a :

- **Edit, then approve...** : changez une valeur (par exemple 2.0 mm en 1.5 mm) et **Approve my version**. Votre version
  devient une entrée approuvée à votre nom, et la proposition est marquée comme remplacée par elle.
- **Reject...** : choisissez une raison (*It is wrong*, *Not on this board*, *Maybe later* ou votre propre texte) et une
  note facultative. Une entrée rejetée n'a aucun effet sur les règles, et un agent ne peut pas proposer à nouveau la même
  entrée tant que vous ne l'avez pas **Un-reject**. Les entrées rejetées ont leur propre filtre à côté de *Proposed*,
  *Approved*, *Approved by policy* et *All*.
- **I checked this** : marque une page ou une citation comme lue par vous. Les citations que personne n'a vérifiées sont
  listées sur la page de signature.

Il n'existe pas encore de bouton pour révoquer une entrée qu'une personne a approuvée. Pour la modifier ou la retirer,
éditez-la ou rejetez-la dans cette revue.

## Politique d'approbation et priorités

Dans la même revue, **Approval policy...** définit les types d'entrées qui peuvent être approuvés sans vous (ou
**Approve nothing automatically**). Les corrections de faits, les cas HARD autorisés et les priorités restent toujours
de votre ressort : la politique ne peut pas les approuver. Une entrée approuvée par la politique affiche le nom de la
politique et a **Revoke**, qui la remet en proposition.

**Rule priorities...** règle P1, P2 ou P3 pour chaque règle, ou désactive une règle pour cette carte. Dans le coût SOFT,
P1 pèse 9, P2 pèse 3 et P3 pèse 1, et une règle désactivée ne s'exécute pas.

## Aperçu avant application

Une exécution du placeur, une étape d'assemblage et une correction proposée dans la liste montrent d'abord un aperçu,
dessiné en fantômes sur l'image de la carte, avec la liste des composants qui bougeraient, leurs distances et la variation
du score. Ensuite :

- **Apply** applique le résultat à la carte en une seule étape ; **Ctrl+Z** dans KiCad le reprend. Il est désactivé si
  l'aperçu ajouterait des constats HARD.
- **Discard** abandonne l'aperçu.

Si la carte a changé depuis l'aperçu, rien n'est appliqué et il faut relancer. Le détail d'un constat a **Preview this
fix** pour la correction qu'il liste.

## Le menu du composant

Faites un clic droit sur un composant dans l'image de la carte. Le menu propose **Lock**, **Keep ... near here**, **Keep
... at this rotation**, **Keep ... on this side** et **Keep ... next to another part...**. Un maintien (hold) est tout ou
rien ; ces choix expriment ce que vous voulez entre les deux. Chaque choix sauf Lock écrit tout de suite une entrée
approuvée à votre nom, et un toast en nomme l'entrée. Un composant verrouillé reste verrouillé.

## Dispenser un constat SOFT, autoriser un HARD par spécification

Ouvrez un constat dans l'onglet Detail.

- **Waive...** (constats SOFT) : fixe la limite que le constat mesure à la valeur mesurée, arrondie vers l'extérieur, pour
  que le constat disparaisse. Vous donnez une raison et votre nom ; l'entrée est approuvée à votre nom.
- **Allow by specification...** (constats HARD de règles qui peuvent être autorisées) : un constat HARD n'est pas dispensé,
  parce qu'une dispense dirait seulement « j'accepte ceci ». Une autorisation dit que la spécification rend le cas
  légitime. Vous choisissez une **Basis** : *Fab process (cited)*, *Datasheet (cited)*, *Mechanical (a note)* ou
  *Engineering judgment (a note)*. Une base citée demande une **Source** et une **Quote from the source** ; les autres
  demandent une note d'au moins 12 caractères. Vous choisissez ce qu'elle **Applies to** (cette broche, cette paire de
  composants ou ce composant), vous pouvez ajouter le procédé nécessaire et un surcoût, puis **Check and show the entry**
  et **Confirm: allow this**. La boîte de dialogue affiche le nombre de HARD avant et après. Le constat passe dans la liste
  *allowed* du rapport avec sa base ; il n'est pas caché. Un agent peut proposer une autorisation mais ne peut pas
  l'approuver, et la politique non plus. Les règles sans autorisation (un pad trop court, par exemple) le signalent.

**Why this limit** dans le détail indique quelle couche a fixé la limite (une entrée d'intention, un réglage de la carte,
le jeu de règles, le profil de fabrication ou la valeur par défaut de la règle), sa valeur, et l'entrée et les citations
qui la sous-tendent.

## Les commits d'agent qui attendent votre accord

Dans l'onglet Agents, **I approve agent commits (this session)** fait attendre chaque commit d'agent sous forme de carte
en attente : les composants déplacés, la variation du score et la note de l'agent. **Accept** le garde ; **Reject and
undo** l'annule, avec une raison facultative transmise à l'agent. La règle HARD s'applique toujours lorsque vous acceptez.

**Agent limits** définit, pour chaque agent, les étapes sur la carte, les secondes depuis sa première écriture, les
caractères d'outils par connexion, les étapes sans HARD en baisse, les commits d'affilée sans meilleur score et les
retours arrière d'affilée. 0 signifie aucune limite. Quand un agent atteint une limite, l'onglet indique laquelle, et
**Resume agents** la lève.

## Éléments DRC

Après une exécution DRC, **DRC items** (sur la page de signature) liste les éléments importés et ceux que l'import a
écartés, comme le bruit de connexions non routées sur une carte non routée. Vous pouvez **Exclude** un élément avec une
raison, et **Take back** plus tard. L'exclusion est stockée à côté de l'état du flux, pas dans la carte. Si le DRC n'a pas
été lancé dans cette session, ou a été lancé avant le dernier changement, la liste l'indique.

## Signature

L'étape qui suit la vérification DRC ouvre la page **Sign-off** : le hachage de l'état, les constats HARD restants, les
constats SOFT les plus coûteux, les éléments manuels à attester (**Attest** avec *Pass*, *Fail* ou *Waived*), les
dispenses, les constats HARD autorisés avec leurs conséquences, les citations que personne n'a vérifiées, les valeurs par
défaut heuristiques utilisées, et les fichiers et éléments créés dans KiCad. **Sign off this state** enregistre votre nom,
l'heure et le hachage de l'état. La signature devient périmée quand la carte ou l'intention change.

## Pourquoi avez-vous déplacé ça ? (onglet Log)

Quand vous déplacez un composant dans KiCad, ou appliquez un placement manuel, et qu'un constat sur lui ou à proximité
s'aggrave, apparaît ou revient, l'onglet **Action log** liste le déplacement sous **Moves that went against a finding**.
Chaque ligne a un seul clic :

- **Rule wrong here** : pour un constat SOFT, écrit une dispense comme ci-dessus. Pour un constat HARD, rien n'est écrit ;
  la fenêtre ouvre la boîte d'autorisation si la règle en permet une.
- **Special case** : garde le composant déplacé à moins de 5 mm de sa position actuelle.
- **Later** : enregistre la réponse et ne change rien.

Les lignes sont marquées **guess** : le déplacement et le constat sont proches, mais leur lien n'est pas prouvé. Un tableau
au-dessus d'elles compte, par règle, combien de fois un déplacement est allé contre elle. Tout reste sur cette machine,
dans les données de session. Rien n'est envoyé à un modèle ni exporté.
