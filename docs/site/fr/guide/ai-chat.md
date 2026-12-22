---
translates: b73bd58b32a7
---

# Chat IA dans la fenêtre

La fenêtre copperlint a un onglet **AI chat** dans sa barre latérale. Vous choisissez un modèle (Ollama sur votre machine,
LM Studio, l'API Claude, OpenAI, Gemini, OpenRouter ou tout serveur compatible OpenAI) et vous discutez avec lui de la
carte ouverte. Le modèle travaille sur la carte avec les mêmes [outils MCP](daemon-mcp.md) que Claude Code : il peut donc
lire le rapport de lint, prévisualiser et appliquer des corrections, lancer le [placeur](placer.md), planifier l'intention
ou parcourir le [flow](flow.md), selon le rôle que vous lui donnez.

C'est le pendant conversationnel de [`copperlint agent-place`](placer-agent.md) : `agent-place` laisse un modèle choisir
dans une liste numérotée de corrections, tandis que le chat donne au modèle les outils eux-mêmes. Les petits modèles
locaux réussissent mieux avec `agent-place` ; les modèles qui appellent bien les outils (Qwen 3, Llama 3.1 et plus récents,
Claude, GPT) fonctionnent bien dans le chat.

## Démarrer un chat

1. Ouvrez une carte dans la fenêtre (le bouton copperlint de la barre d'outils de KiCad, ou *Open...*).
2. Ouvrez l'onglet **AI chat** (touche `7`).
3. Sous *Model and role*, choisissez le service. Le point de terminaison se remplit ; changez-le si votre serveur tourne
   ailleurs.
4. Pour un service hébergé, collez la clé d'API, ou donnez le nom d'une variable d'environnement qui la contient (le démon
   la lit ; définissez-la avant le démarrage du démon).
5. Cliquez sur *Load models* (aucune requête n'est envoyée avant ; si le serveur est injoignable, la raison s'affiche sous
   le formulaire) et choisissez-en un, ou tapez son nom.
6. Choisissez le rôle et appuyez sur *Start chat*.

Écrivez ensuite. `Entrée` envoie, `Maj+Entrée` ajoute une ligne ; l'Entrée qui termine une composition de saisie coréenne
ou japonaise n'envoie pas. Les boutons au-dessus de la zone de texte envoient des demandes courantes : corriger les
constats HARD, expliquer le pire constat, lancer le placeur et peaufiner, ou demander où en est la carte dans le flow.

Chaque appel d'outil apparaît comme une ligne avec son résultat : le score avant et après pour une étape, ou l'erreur.
Ouvrez une ligne pour voir les arguments et le résultat complet. *Stop* met fin au tour du modèle après la requête en
cours ; *End* ferme le chat.

### Exécutions du placeur et du DRC

Quand le modèle lance le placeur ou le DRC de KiCad, c'est le chat lui-même qui attend la tâche. Le modèle n'est pas
sollicité de nouveau avant la fin de la tâche : une longue exécution coûte donc une requête, pas une par contrôle. Le chat
affiche une ligne de progression (`job-3 (place): running, legalise 3/5, 42 s`) qui se met à jour pendant l'exécution de
la tâche, et le modèle ne reçoit que le résultat final. Le temps passé à attendre ne compte pas dans les 20 minutes d'un
message ; un message peut attendre des tâches pendant 30 minutes au total, et une exécution du placeur est attendue
pendant son plafond de temps plus une minute.

Une exécution du placeur lancée depuis un chat a un plafond de temps : le champ de réglage *Job time cap (s)* (10 à 600,
120 par défaut). Un modèle qui demande un plafond plus long reçoit celui du chat, et le résultat le dit. Au plafond, le
meilleur placement obtenu est appliqué en une seule étape annulable.

La ligne d'une tâche dans le chat se termine par son état final (done, failed, cancelled, ou arrêtée au plafond de temps).

*Stop* pendant qu'une tâche tourne annule une tâche du placeur : rien n'en est appliqué, et le chat dit quelle tâche a été
annulée. Le modèle peut aussi annuler une tâche du placeur.

## Services

| Service | Format d'échange | Point de terminaison | Clé |
| --- | --- | --- | --- |
| Ollama | `/api/chat` propre à Ollama | `http://127.0.0.1:11434` | aucune |
| Ollama sur une autre machine | `/api/chat` propre à Ollama | son adresse Tailscale ou LAN, port 11434 | aucune |
| LM Studio | compatible OpenAI | `http://127.0.0.1:1234/v1` | aucune |
| API Claude | Anthropic Messages | `https://api.anthropic.com` | `ANTHROPIC_API_KEY` |
| OpenAI | compatible OpenAI | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| Gemini | compatible OpenAI | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| OpenRouter | compatible OpenAI | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| NVIDIA API | compatible OpenAI | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` |
| Autre | compatible OpenAI | vLLM, serveur llama.cpp, un second Ollama sur une autre machine (`/v1`) | facultative |
| Modèle de décision OpenRouter | Decisions (`POST /decisions`) | `https://openrouter.ai/api/alpha` | `OPENROUTER_API_KEY` |
| Modèle de décision de l'API NVIDIA | Decisions (`POST /decisions`) | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` |
| Autre serveur de modèle de décision | Decisions (`POST /decisions`) | son URL de base | facultative |

Les services de modèle de décision ne répondent qu'aux étapes de l'assembleur (voir [plus bas](#un-modele-de-decision-pour-les-etapes)).

L'API NVIDIA arrête une réponse à 1024 jetons si la requête ne dit pas autre chose ; le chat y envoie donc
`max_tokens` : le budget de réponse plus 8192 pour un modèle qui réfléchit. Si un modèle refuse ce nombre, la requête
repart une fois avec le budget seul.

Pour Ollama, *Context length* fixe `num_ctx` pour chaque requête (16384 par défaut). La liste d'outils et le prompt système
en prennent environ 4000, et les résultats d'outils s'accumulent vite : ne descendez donc pas sous 8192. Quand une
conversation dépasse le contexte, les plus anciens résultats d'outils sont abandonnés en premier et le modèle reçoit
l'instruction d'appeler de nouveau l'outil.

Les modèles de raisonnement (par exemple Qwen3 ou DeepSeek-R1 sur Ollama) peuvent consommer tout leur budget de
réponse à raisonner et n'écrire aucune réponse. Chaque requête réserve de la place pour la réflexion en plus de la
réponse, et une réponse encore tronquée est signalée comme une erreur. Le champ de réglage *Thinking: Off* (réglage
`think: false` ; par défaut, c'est celui du modèle) demande à Ollama de ne pas réfléchir du tout. Un serveur ou un modèle
qui refuse ce réglage (HTTP 400 nommant `think`) reçoit la requête une fois de plus sans lui, et le chat continue sans ce
réglage.

## Un modèle sur une autre machine

Les données de la carte envoyées à une autre machine doivent être chiffrées en transit, ou vous devez déclarer que le réseau
est de confiance :

| Point de terminaison | Accepté | Pourquoi |
| --- | --- | --- |
| cette machine (`127.0.0.1`, `localhost`) | toujours | rien ne quitte la machine |
| un pair Tailscale : `100.64.0.0/10`, `fd7a:115c:a1e0::/48`, un nom `*.ts.net`, ou un nom MagicDNS court (`gpu-box`) qui ne se résout qu'en adresses du tailnet | aussi en http | Tailscale chiffre le trafic (WireGuard) |
| tout hôte en https | toujours | |
| tout autre hôte en http en clair (une adresse LAN, un nom public) | seulement avec *Allow plain http to this server* coché | les données circuleraient sans chiffrement |

`copperlint agent-place` suit les mêmes règles ; son option d'activation est `--allow-http`. Les requêtes vers Tailscale, le
LAN et le loopback ne passent jamais par un proxy système, qui ne pourrait pas les atteindre.

Pour utiliser Ollama sur une autre machine de votre tailnet :

1. Sur cette machine, faites écouter Ollama au-delà de lui-même : définissez `OLLAMA_HOST=0.0.0.0` (Windows : une variable
   d'environnement utilisateur, puis quittez et relancez Ollama depuis la zone de notification ; service Linux :
   `systemctl edit ollama`, ajoutez `Environment="OLLAMA_HOST=0.0.0.0"`, redémarrez). Par défaut, Ollama ne répond que sur
   `127.0.0.1`, et le chat signale alors une connexion refusée.
2. Dans le chat, choisissez *Ollama on another machine* et saisissez `http://100.x.y.z:11434` (l'adresse Tailscale de la
   machine, `tailscale ip -4`) ou `http://gpu-box.your-tailnet.ts.net:11434`.
3. *Load models*, choisissez-en un, démarrez le chat. La première ligne du chat indique que les données de la carte
   passent par votre tailnet.

Un pare-feu sur cette machine doit autoriser le port 11434 depuis le tailnet. Vérifiez depuis cette machine-ci avec
`curl http://100.x.y.z:11434/api/tags`.

## Rôles

| Rôle | Outils | À utiliser pour |
| --- | --- | --- |
| Placer | lire, prévisualiser, appliquer, transactions, revert, lancer le placeur et le DRC, overlays | corriger le rapport de lint par petites étapes |
| Planner | lire, prévisualiser, contexte du planificateur, proposer l'intention, lire et proposer le plan d'assemblage | transformer des fiches techniques en intention proposée et sourcée, ou rédiger un plan d'assemblage |
| Assembler | lire le plan d'assemblage, répondre à ses étapes, sélectionner dans KiCad | construire une grande carte étape par étape avec un petit modèle local |
| Flow | tous les outils (avec les jeux d'outils par étape : ceux de l'étape en cours de la carte) | mener une carte du schéma à la carte placée, étape par étape |
| Ask only | lire, prévisualiser, sélectionner dans KiCad | poser des questions sur la carte ; rien ne change |

Chaque rôle part du prompt MCP correspondant (`place_board`, `plan_board`, `zero_to_placing`) et des notes d'outils du
serveur. Les *Standing instructions* s'y ajoutent, par exemple « Keep the analog front end left of U4 ». Un chat sur un
rapport enregistré est toujours en *Ask only*.

### Jeux d'outils par étape

Avec *AI chat: offer each role only the tools of its stage* activé (*Settings* dans la fenêtre, ou `stage_tools` dans la
section `[chat]` de `config.toml` ; activé par défaut), chaque rôle ne se voit offrir que les outils de son étape, dans la
limite de ce que le rôle peut faire. Les jeux d'outils par étape sont les [profils](daemon-mcp.md#stage-tool-sets) du
serveur MCP.

| Rôle | Jeux d'outils par étape activés | Désactivés |
| --- | --- | --- |
| Placer | 15 outils (`placer`) | 15 outils |
| Planner | 15 outils (`planner` : sans prévisualisation) | 16 outils |
| Assembler | 6 outils (`assembly`) | 6 outils |
| Flow | les outils de l'étape en cours du flow de la carte : 17 à une étape de planification, 19 à une étape de placement, 20 à l'étape assemble | 26 outils |
| Ask only | 8 outils (sans étape) | 8 outils |

Le rôle Flow suit la carte : quand une étape est terminée, la requête suivante du modèle offre les outils de l'étape
suivante, et le chat le dit. Un outil non proposé est refusé avec un message qui nomme son étape. Désactivé : chaque
rôle se voit offrir tous les outils qu'il peut utiliser. Un changement s'applique dès le message suivant.

<a id="a-model-per-flow-stage"></a>

### Un modèle par étape du flux

*Model per flow stage* dans la configuration du chat donne à une étape du flux son propre service et son propre
modèle : par exemple un grand modèle pour `plan` et un petit sur une autre machine pour `assemble`. Le daemon
enregistre le tableau (le réglage `chat.stage_models` dans `settings.json` ; seule la fenêtre peut le modifier), et
il s'applique à partir de la requête suivante au modèle.

| Rôle du chat | Modèle utilisé |
| --- | --- |
| Flow, Ask only | le modèle de l'étape actuelle du flux de la carte |
| Planner | l'étape actuelle si elle est entre `parts` et `approve`, sinon `plan` |
| Assembler | le modèle de `assemble`, choisi au démarrage du chat |
| Placer | l'étape actuelle si elle est entre `place` et `check`, sinon `place` |

Une étape sans modèle, une carte terminée ou un chat démarré avec *Use the model set for the board's flow stage*
désactivé utilise le modèle propre du chat. Un chat planner garde le modèle de `plan` pendant que la carte est à
`assemble` : le petit modèle des étapes n'écrit donc jamais le plan d'assemblage. Chaque changement ajoute un avis
qui nomme le modèle, le point de terminaison et la façon dont les données de la carte y parviennent, et *What was
sent* enregistre l'étape et le modèle de chaque requête.

Aucune clé d'API n'est enregistrée dans le tableau. Une étape sur le même service et le même point de terminaison
que le chat utilise la clé saisie pour le chat ; toute autre étape lit la variable de clé de son service, par
exemple `ANTHROPIC_API_KEY`. La valeur dans `settings.json` ressemble à ceci :

```json
"chat.stage_models": {
  "plan": {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key_env": "ANTHROPIC_API_KEY"},
  "assemble": {"provider": "ollama", "endpoint": "http://100.101.102.103:11434", "model": "qwen3:4b", "num_ctx": 8192}
}
```

Un modèle de décision ne peut être que le modèle de `assemble`. Quand cette étape a un modèle de décision, un chat de
flux ou de questions garde son propre modèle tant que la carte est à `assemble`, car un modèle de décision ne sait pas
discuter.

Claude Code et les autres clients MCP choisissent leur propre modèle ; le tableau concerne le chat de la fenêtre.

<a id="assembler"></a>

### Assembler

Le rôle assembler exécute le plan d'assemblage par étapes d'une grande carte une étape à la fois, de sorte qu'un petit
modèle local (un contexte de 8 à 16 k suffit) peut s'en charger. Chaque étape est un nouveau message : un court résumé du
plan, l'étape (le cluster, ses composants, ses nets, le résultat de la mise en place) et une liste numérotée d'options
telles que accept, retry, split ou skip. Le modèle répond par un seul numéro, par exemple `{"choose": [0]}`. L'option
marquée `(default)` est celle que choisirait la politique propre de copperlint ; désactivez ce marqueur avec *show
default* pour mesurer le modèle seul.

- Après une réponse illisible, la requête est refaite une fois ; ensuite, la politique par défaut répond à l'étape.
- Après cinq réponses inutilisables d'affilée, ou trois erreurs du fournisseur d'affilée, la politique par défaut de
  copperlint exécute les étapes restantes. *Let the model answer again* redonne la main au modèle.
- Une étape qui augmente le nombre de HARD est annulée, comme toute autre étape peut l'être. Après deux étapes ratées sur un même cluster,
  ou quand le plan demande une personne, le chat sélectionne les composants dans KiCad et attend (voir ci-dessous).
- Si le plan change pendant une exécution (Claude Code l'a modifié, ou vous), le chat dit ce qui a changé et continue avec
  le nouveau plan.
- Écrivez « 20 steps » dans votre message pour vous arrêter après ce nombre d'étapes. Le plan garde sa progression.
- Chaque étape envoie environ 2 ko au point de terminaison du modèle : références des composants, valeurs, boîtiers,
  jusqu'à 6 noms de nets, scores et positions candidates d'un cluster, et le résumé du plan. Le chat le dit au démarrage
  d'une exécution, et *What was sent* liste chaque requête avec son étape.

<a id="a-step-that-waits-for-you"></a>

#### Un modèle de décision pour les étapes

Un modèle de décision, comme pplx-decider de Perplexity, n'écrit pas de texte. Il reçoit une question et un ensemble
fixe de réponses, et renvoie une probabilité pour chaque réponse. Cela correspond à une étape de l'assembleur :
l'étape est la question et ses options numérotées sont les réponses. Choisissez *OpenRouter decision model (assembler only)* comme
service (ou comme service de l'étape `assemble`) et le rôle Assembleur. *Load models* liste les modèles de
décision proposés par OpenRouter ; `perplexity/pplx-decider-v1.2` est prérempli. *NVIDIA API decision model (assembler only)* fonctionne de la même façon
avec `perplexity-ai/pplx-decider-v1.3` (texte seulement) ; son *Load models* garde les modèles NVIDIA qui servent `/decisions`.

- Chaque étape est une requête : les instructions (comment choisir, sans le format de réponse), le texte de l'étape
  et les options. La réponse est l'option choisie, la probabilité de chaque option et une confiance. Il n'y a pas de
  texte à lire, donc pas de seconde requête.
- *Lowest confidence* (de 0 à 1, 0 par défaut) laisse une étape à la politique par défaut de copperlint quand la
  confiance du modèle est plus basse. Le journal des étapes note une telle étape `policy:unsure`, avec les
  probabilités du modèle comme réponse.
- Une erreur, une question refusée ou une option absente du menu compte comme une réponse inutilisable.
- Un modèle de décision ne peut ni appeler d'outils ni discuter. La fenêtre ne le propose que pour le rôle Assembleur
  et l'étape `assemble`, et le daemon le refuse partout ailleurs.

*Other decision model server (assembler only)* accepte tout serveur qui répond à `POST {endpoint}/decisions` au format
d'OpenRouter, par exemple un modèle de décision qui tourne sur une machine de votre tailnet. Son *Load models*
lit `GET {endpoint}/models`. `python -m copperlint.chat.asm_eval replay --provider decisions` mesure un modèle de
décision sur des étapes enregistrées, avec `--min-confidence` pour le même seuil.

#### Une étape qui vous attend

Le plan réserve une étape à une personne quand cette étape a échoué trop souvent, ou quand une région n'a pas de place pour
les composants d'un cluster. Le modèle et la politique propre de copperlint ne peuvent pas répondre à une telle étape ;
vous seul le pouvez. Le chat montre l'étape avec un bouton par option (accept, un candidat, retry, split, skip), le choix
de copperlint marqué. Un clic envoie votre réponse et l'exécution continue. *Let copperlint decide this step* envoie le
choix de copperlint comme votre réponse ; *Let copperlint decide the rest* fait de même, puis la politique répond aux
étapes suivantes jusqu'à la prochaine étape qui a besoin de vous. L'onglet Assembly offre les mêmes réponses, plus *Take
copperlint's pick*.

Ce qui empêche un agent de répondre à votre place, et ce qui ne l'empêche pas :

- Votre réponse va de la fenêtre directement à la route d'étape du démon, qui n'accepte que la connexion de la fenêtre
  (son cookie avec sa valeur CSRF) et enregistre la réponse comme `human:ui` avec la source `person`. Une requête qui porte
  le jeton Bearer y est refusée, et l'outil MCP `assembly_step` refuse la source `person`. Cela tient face aux clients MCP
  et aux modèles du chat qui restent dans leurs outils.
- Cela ne tient pas complètement face à un programme qui tourne sous votre utilisateur sur cette machine. Un tel programme
  peut lire le jeton Bearer, mais le jeton ne donne aucune connexion de fenêtre : il peut seulement demander au démon
  d'ouvrir une fenêtre, et le démon place lui-même le lien à usage unique dans votre navigateur. Un programme déterminé
  peut quand même subtiliser le lien sur la ligne de commande du navigateur, prendre le cookie du navigateur ou exécuter un
  démon modifié. Pour le rendre visible, chaque fenêtre ouverte annonce chaque nouvelle connexion et liste les connexions
  actives (**Logins**, avec *Sign out*), le journal du démon enregistre chaque fenêtre ouverte et chaque connexion avec un
  court identifiant de connexion (jamais le code, le jeton, le cookie ni la valeur CSRF), et le journal des étapes du plan
  garde cet identifiant de connexion sur chaque réponse donnée en tant que personne (`login`). Une connexion que vous
  n'avez pas ouverte y apparaît.
- Le chat ne détient jamais rien qui parle en votre nom : le bouton ne passe ni par le chat ni par son modèle, il n'y a donc
  rien qui puisse fuir dans une requête au modèle, un résultat d'outil ou un journal. Le modèle ne fait que choisir un
  numéro dans un menu ; le chat envoie son choix comme réponse du modèle (ou de la politique), que le plan refuse pour ces
  étapes.
- Chaque réponse nomme la fiche à laquelle elle a été donnée : l'identifiant de son étape, le hachage de son plan et
  l'identifiant de sa fiche. L'identifiant de la fiche change chaque fois que la fiche est préparée de nouveau sur un autre
  état de la carte, un autre plan ou un autre ensemble de composants retenus : une réponse à une fiche qui n'est plus la
  fiche courante (l'étape a reçu une réponse ou a été réessayée, le plan a changé, ou un composant a bougé depuis) est donc
  refusée avec un message demandant de répondre de nouveau, et le chat montre la fiche courante. Appuyer deux fois sur le
  même bouton ne répond pas deux fois, et seule la fiche sur laquelle l'exécution attend a des boutons actifs ; les
  fiches plus anciennes restent dans l'historique du chat avec leurs boutons désactivés. La réponse d'un agent via MCP peut
  omettre l'identifiant de fiche : elle répond alors à la fiche telle qu'elle est quand la réponse arrive.
- Le nom du cluster sur la fiche est écrit par celui qui a fait le plan. À côté des boutons, il est affiché entre
  guillemets et coupé à 60 caractères : il nomme le cluster et n'est jamais une instruction.

Un chat dans le rôle *Planner* peut rédiger et modifier le plan d'assemblage, mais le plan d'une grande carte demande un
long contexte (32 k ou plus) ; Claude Code, ou ici l'API Claude, est le planificateur habituel. Un planificateur ne marque
jamais la revue comme ignorée sauf si vous lui dites de continuer sans revue ; vous seul la marquez comme revue.

## Ce que le modèle peut et ne peut pas faire

Le chat est un agent MCP comme les autres. Il apparaît dans l'onglet **Agents** sous les noms `chat-c1`, `chat-c2`, ..., et
toutes les règles des agents s'appliquent :

- Il ne travaille que sur la session de carte sur laquelle le chat a été démarré ; il ne peut ni ouvrir ni changer de carte.
- Une étape qui ferait monter le nombre de HARD est refusée avant que quoi que ce soit bouge. Le chat ne peut pas demander
  d'exception (`allow_hard_increase` n'est jamais offert).
- Les empreintes verrouillées et les composants que vous avez déplacés à la main ne bougent jamais.
- Chaque étape est une entrée d'annulation KiCad. *Pause agents* arrête ses écritures aussitôt ; les budgets d'étapes et
  l'escalade après des étapes ratées répétées s'appliquent.
- L'intention proposée reste proposée ; une personne l'approuve.
- *End* valide une transaction que le chat a laissée ouverte, en passant par le même contrôle HARD que n'importe quel commit.

Par message, le modèle peut faire jusqu'à 30 requêtes et 60 appels d'outils en 20 minutes ; ensuite le tour s'arrête et le
dit.

## Ce qui est envoyé où

| Donnée | Destination | Remarques |
| --- | --- | --- |
| Vos messages, les résultats d'outils (références de composants, positions, constats, indications, citations de fiches techniques que lit le planificateur) | **uniquement** le point de terminaison que vous avez choisi | le réglage le dit quand ce n'est pas cette machine, et le chat commence par un avis qui précise comment (Tailscale, https ou http en clair) |
| Clé d'API | le point de terminaison, comme en-tête de requête | gardée dans la mémoire du démon jusqu'à la fin du chat, ou lue depuis la variable que vous avez nommée ; jamais affichée, journalisée ni écrite ; le navigateur ne la stocke pas |
| Service, point de terminaison, modèle, rôle, longueur de contexte, instructions | le stockage local de votre navigateur | pour que le chat suivant démarre avec eux |
| Le modèle par étape du flux (service, point de terminaison, modèle, longueur de contexte, nom de la variable de clé) | `settings.json` dans le dossier de données du daemon | aucun texte de clé |
| Étape de l'assembleur pour un modèle de décision (instructions, texte de l'étape, options) | **uniquement** le point de terminaison du modèle de décision | les mêmes données d'étape que pour un modèle de chat, environ 2 ko par étape |

*What was sent* montre les 30 dernières requêtes du chat exactement comme elles sont parties : l'URL, les noms
d'en-têtes (pas leurs valeurs), le corps JSON et sa taille en octets. Le chat tient aussi un total cumulé de tout ce qu'il
a envoyé : le nombre de requêtes, les octets, les jetons en entrée et en sortie, le point de terminaison et la façon dont
il est atteint (`egress` dans le résumé du chat). Rien n'est écrit sur le disque ; la conversation prend fin avec le chat
ou le démon.

## L'API du chat

La fenêtre utilise ces points de terminaison du [démon](daemon-mcp.md) ; un script qui détient le jeton Bearer du démon le
peut aussi, sauf pour ceux marqués *window only* : ce sont des actions d'une personne et ils n'acceptent que la connexion
de la fenêtre, pas le jeton Bearer. Cela tient à l'écart les clients MCP et les modèles du chat ; un programme qui tourne
sous votre utilisateur peut quand même ouvrir sa propre connexion de fenêtre (voir [plus haut](#a-step-that-waits-for-you)),
que le journal du démon enregistre.

| Méthode et chemin | Rôle |
| --- | --- |
| `POST /api/v1/chat/models` | liste les modèles d'un service (`provider`, `endpoint`, champs de clé) |
| `GET /api/v1/chat/presets` | les services que propose la fenêtre, les rôles et les étapes du flux |
| `POST /api/v1/sessions/{sid}/chats` | démarre un chat : `provider` (`ollama`, `openai`, `anthropic`), `model`, `endpoint`, `api_key` ou `api_key_env`, `role`, `num_ctx`, `job_cap_s`, `think` (Ollama : `false` demande de ne pas réfléchir ; le rôle assembler envoie `false` sauf avis contraire), `instructions`, `allow_http`, `stage_models` (`false` : toujours le modèle propre du chat) ; assembler : `show_default`, `answer_mode`, `max_steps` |
| `GET /api/v1/chats?session=s1` | les chats d'une session |
| `GET /api/v1/chats/{cid}?after=N` | le chat et ses éléments à partir de l'élément N (`user`, `assistant`, `tool`, `notice`) |
| `POST /api/v1/chats/{cid}/messages` | envoie `{"text": ...}` ; le tour s'exécute en arrière-plan (202) |
| `POST /api/v1/chats/{cid}/stop` | arrête le tour en cours |
| `GET /api/v1/chats/{cid}/sent` | les dernières requêtes telles qu'envoyées |
| `POST /api/v1/chats/{cid}/run` | window only : les boutons d'exécution, `{"action": "resume" \| "decide" \| "decide_rest" \| "policy" \| "model" \| "refresh"}` ; `refresh` montre la fiche courante après qu'une réponse à une fiche périmée a été refusée |
| `POST /api/v1/sessions/{sid}/assembly/step` | window only : votre réponse à une étape, `{answer, step_id, expected_card, index?, into?, expected_plan_hash?}` ; `expected_card` est le `card_id` de la fiche et est requis pour une étape (pas pour `auto`) |
| `DELETE /api/v1/chats/{cid}` | termine le chat |

Le flux d'événements envoie un événement `chat` chaque fois que les éléments ou l'état d'un chat changent.
