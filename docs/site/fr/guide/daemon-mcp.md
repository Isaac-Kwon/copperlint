---
translates: 31d5d0b97b11
---

# Démon et MCP pour les agents de codage

Le démon est un processus unique par utilisateur. Il héberge les sessions de carte (en direct, hors ligne ou en mode rapport seul), surveille les fichiers,
exécute des tâches (DRC, points de contrôle humains) et expose à la fois le tableau de bord et le serveur MCP.

```bash
copperlint serve [--port PORT] [--detach] [--idle-exit MIN]
copperlint status      # shows the running daemon, never the token
copperlint stop
```

## Sécurité

Le démon écoute uniquement sur l'interface de bouclage (loopback). Les requêtes exigent un jeton Bearer propre à la session (ou un cookie de connexion obtenu
à partir d'un code de lancement à usage unique), et les en-têtes Host et Origin sont validés. Les données de la carte ne sont envoyées nulle part ; le
seul trafic sortant autorisé est destiné à un point de terminaison LLM que vous avez vous-même configuré.

## MCP

`copperlint mcp-stdio` communique en MCP sur stdio et relaie vers le démon (qu'il démarre sauf avec `--no-start`). Affichez la
configuration pour votre client avec :

```bash
copperlint mcp-config          # Claude Code command and generic JSON
copperlint mcp-config --http   # direct HTTP configuration with the current token
```

Pour Claude Code : `claude mcp add copperlint -- copperlint mcp-stdio`.

Le serveur propose 21 outils :

| Groupe | Outils |
| --- | --- |
| Sessions | `list_sessions`, `open_session`, `get_board_summary` |
| Lecture | `get_lint_report`, `get_violation`, `get_components`, `get_facts` |
| Modification | `preview_actions`, `apply_actions`, `apply_fix`, `begin`, `commit`, `rollback`, `revert_to` |
| KiCad | `render_overlays`, `clear_overlays`, `select_in_kicad`, `export_copy` |
| Tâches | `run_drc`, `get_job`, `request_human_checkpoint` |

Les agents n'optimisent que ce que le rapport mesure. `preview_actions` est un essai à blanc qui donne le score avant et après ;
`apply_actions` applique une étape (une entrée dans l'historique d'annulation de KiCad) et refuse un ensemble d'actions qui ferait augmenter le nombre de violations HARD, sauf
instruction contraire ; `commit` annule toute la transaction si le nombre de violations HARD a augmenté. Les empreintes verrouillées ou figées ne sont jamais
déplacées, et une session hors ligne n'écrit que dans un nouveau dossier via `export_copy`.
