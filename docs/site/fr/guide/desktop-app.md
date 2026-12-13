---
translates: 0bdd392c87b9
---

# Application de bureau (Windows)

copperlint desktop est une application Windows qui affiche la fenêtre de copperlint dans son propre cadre au lieu d'un
onglet de navigateur. Elle embarque sa propre copie de copperlint, y compris le programme d'arrière-plan (le démon) :
Python n'est donc pas nécessaire. Les boîtes de dialogue et les boutons de l'application et de KiCad sont en anglais et
sont cités tels quels ici.

!!! warning "Pas encore publiée"
    La première version de bureau n'est pas encore publiée. L'application sera sur la
    [page Releases de GitHub](https://github.com/Isaac-Kwon/copperlint/releases) ; tant qu'aucune release n'y propose
    d'installateur, utilisez le [plugin KiCad](quickstart-kicad.md) ou un clone du dépôt. La partie KiCad de
    l'application (le relais vers l'application et le bouton d'état) n'est pas non plus dans le paquet de plugin 0.1.1 ;
    elle arrive avec la prochaine release.

## Installation

1. Depuis la [page Releases](https://github.com/Isaac-Kwon/copperlint/releases), téléchargez
   `copperlint_<version>_x64-setup.exe`.
2. Exécutez-le. L'installateur n'a pas de signature de code : Windows SmartScreen affiche *Windows a protégé votre
   ordinateur*. Choisissez **Informations complémentaires** (More info), puis **Exécuter quand même** (Run anyway). Ne
   le faites que pour un fichier téléchargé depuis cette page.
3. L'application s'installe pour votre compte seulement et ne demande pas de droits d'administrateur. Elle apparaît dans
   le menu Démarrer sous le nom **copperlint desktop**.

L'application utilise le runtime WebView2 de Microsoft, inclus dans Windows 11. S'il manque, l'installateur le
télécharge.

L'application n'ajoute pas le bouton dans KiCad. Pour cela, installez aussi le [plugin](quickstart-kicad.md).

## Qui exécute le programme d'arrière-plan

Un seul démon sert la fenêtre de copperlint, le bouton de KiCad et les agents de programmation (MCP). Vous choisissez
quelle copie de copperlint le démarre :

| Choix | Le démon est démarré depuis | L'application |
| --- | --- | --- |
| **Application de bureau** (recommandé) | la copie installée avec l'application | le démarre et affiche sa fenêtre |
| **Plugin KiCad** | l'environnement Python du plugin dans KiCad | affiche seulement sa fenêtre |

La question n'est posée qu'une fois : par l'application à son premier démarrage ou, si l'application est installée, à
votre premier appui sur un bouton copperlint dans KiCad. Vous pouvez changer ce choix à tout moment :

- dans la fenêtre copperlint : **Settings**, section *copperlint daemon*. Si le démon en cours ne correspond pas à votre
  nouveau choix, appuyez sur **Stop now** ;
- dans KiCad : le bouton **copperlint: status** (ci-dessous).

Un démon qui travaille sur une carte n'est jamais arrêté pour un changement : copperlint indique qu'il est occupé, et
vous réessayez quand il a terminé.

Avec **Application de bureau**, les boutons de KiCad (sauf **copperlint: status**) passent la main à l'application, qui
ouvre la fenêtre ; il n'apparaît ni onglet de navigateur ni page de progression. Avec **Plugin KiCad**, ou sans
l'application, les boutons
fonctionnent comme décrit dans le [démarrage rapide](quickstart-kicad.md).

### Agents de programmation (MCP)

Les clients MCP continuent de se connecter à `copperlint mcp-stdio`. Il utilise le démon en cours, quel qu'il soit, et
s'il n'y en a aucun il démarre celui que vous avez choisi : un client configuré auparavant n'a pas besoin d'être modifié
après un changement (une exception est décrite plus bas). (Un copperlint plus ancien que l'application de bureau ignore
ce choix et démarre son propre démon
quand aucun ne tourne.)

Sans installation de Python, enregistrez le programme livré avec l'application. La configuration des agents dans la
fenêtre le fait lorsque le démon de l'application tourne. À la main, pour Claude Code :

```powershell
claude mcp add copperlint -- "$env:LOCALAPPDATA\copperlint desktop\copperlint\copperlint.exe" mcp-stdio
```

Avec le choix **Plugin KiCad**, ce programme embarqué ne démarre pas de démon : démarrez d'abord copperlint depuis
KiCad. Pour les outils et les autres clients, voir [Démon et MCP](daemon-mcp.md).

## Fenêtre d'état dans KiCad

Le bouton **copperlint: status** de la barre d'outils de l'éditeur de PCB ouvre une petite page dans votre navigateur.
Elle indique si le démon tourne, qui l'a démarré, son programme, son port et sa version, les versions du plugin et de
l'application, si ce KiCad est connecté, combien il y a de sessions de carte, de clients MCP et de connexions de
fenêtre, ainsi que votre choix. Ses boutons permettent d'ouvrir la fenêtre copperlint, de choisir ou changer qui exécute
le démon, d'arrêter un démon inactif et de fermer la page. La page se ferme d'elle-même après environ 10 minutes sans
être consultée.

La même page s'ouvre toute seule quand un appui sur un bouton exige d'abord une réponse : aucun choix n'a encore été
fait, le démon en cours n'est pas celui que vous avez choisi, ou vous avez choisi l'application de bureau et elle n'est
pas installée.

## Quand les versions ou les choix ne concordent pas

L'application n'utilise jamais sans vous le demander un démon qui ne correspond pas à votre choix. Elle demande :

| Situation | Boutons |
| --- | --- |
| Vous avez choisi l'application de bureau, mais un démon d'une autre origine ou d'une autre version tourne | **Switch: stop it and start the app's**, **Open it in the browser**, **Quit** |
| Vous avez choisi le plugin KiCad, et son démon a une version différente de celle de l'application | **Open in this app anyway**, **Open in the browser**, **Quit** |
| Vous avez choisi le plugin KiCad, mais le démon de l'application tourne | **Open it anyway**, **Stop it**, **Quit** |
| Vous avez choisi le plugin KiCad, et aucun démon ne tourne | **Switch to the desktop app**, **Quit** (puis démarrez copperlint depuis KiCad) |

Un démon occupé n'est pas arrêté. Un démon plus ancien que cette fonction ne peut pas dire s'il est occupé :
l'application demande donc avant de l'arrêter. Une fenêtre qui affiche un démon qui ne correspond pas indique sa version
et son
origine dans la barre de titre.

Fermer la dernière fenêtre quitte l'application. Le démon continue de tourner jusqu'à la fin de son délai d'inactivité
habituel. Le menu **copperlint** de l'application contient *Open in the browser*.

## Mises à jour

- Au démarrage, l'application demande à GitHub s'il existe une version plus récente. Désactivez cela avec
  *Check for updates on start* dans le menu **copperlint** ; *Check for updates...*, au même endroit, vérifie quand vous
  le voulez.
- Rien n'est installé sans demander : vous choisissez **Install now** ou **Later**. Si copperlint est en cours
  d'utilisation, vous pouvez choisir **Update on next start**.
  À ce démarrage, l'application l'installe avant de lancer le démon. Si un démon tourne déjà, elle demande d'abord
  (**Install now** ou **Later**). Un démon occupé n'est jamais arrêté.
- Les mises à jour sont signées, et l'application refuse un téléchargement dont la signature ne correspond pas. Une
  build sans clé de mise à jour a les mises à jour désactivées.
- La vérification et le téléchargement des mises à jour sont les seules requêtes sortantes de l'application, en dehors
  du point d'accès LLM que vous configurez vous-même. Elles ne contiennent aucune donnée de carte.
- Si un outil de programmation avec IA est connecté à copperlint (MCP), l'application indique ce qu'elle doit
  fermer et demande d'abord. **Oui** ferme ces connexions, et vous reconnectez ensuite l'outil ; **Non** ne change
  rien. Une exécution silencieuse de l'installateur ne ferme rien et s'arrête.

L'application ne met à jour qu'elle-même. Le plugin KiCad se met à jour dans le Plugin and Content Manager de KiCad.

## Emplacements et désinstallation

| Dossier | Contenu |
| --- | --- |
| `%LOCALAPPDATA%\copperlint desktop` | l'application installée et sa copie de copperlint |
| `%LOCALAPPDATA%\copperlint` | vos données : réglages, choix de qui exécute le démon, journaux (`run\desktop.log` pour l'application) |
| `%LOCALAPPDATA%\dev.isaack.copperlint.desktop` | les données de navigation de la fenêtre de l'application |

Désinstallez **copperlint desktop** dans les *Paramètres* de Windows, *Applications*. L'application et son
enregistrement sont supprimés ; votre dossier de données copperlint et vos cartes sont conservés. Si le démon de
l'application est occupé, le désinstallateur vous propose de réessayer ou d'annuler.
Si un outil de programmation avec IA est connecté à copperlint (MCP), le désinstallateur, comme une installation
par-dessus une version antérieure, demande avant de fermer cette connexion.

Ensuite, si vous aviez choisi **Application de bureau**, le bouton de KiCad ouvre la fenêtre d'état ; appuyez sur
**Use the KiCad plugin**. Enregistrez de nouveau les agents de programmation s'ils pointaient vers le programme situé
dans le dossier de l'application.

## Une limite à connaître

Pour ouvrir une fenêtre, le démon démarre l'application (ou votre navigateur) avec un lien de connexion à usage unique
sur sa ligne de commande, valable environ 20 secondes. Un autre programme exécuté sous votre compte pourrait l'y lire.
Une telle connexion apparaît sous **Logins** dans la fenêtre ; voir
[comment une fenêtre se connecte](daemon-mcp.md#comment-une-fenetre-se-connecte).
