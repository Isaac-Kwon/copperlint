---
translates: dda3d5719095
---

# copperlint

copperlint transforme les règles de placement que les ingénieurs PCB ont en tête en contrôles qu'une machine peut exécuter.
Il analyse une carte KiCad, signale chaque constat avec la valeur mesurée et la limite à laquelle elle a été comparée,
et fournit les outils associés : un placeur déterministe, un pont KiCad avec superpositions en direct, et un serveur MCP
qui permet aux agents de codage de lire le rapport et de proposer des modifications selon les mêmes règles.

## Intégration avec KiCad

```text
 KiCad board (.kicad_pcb)  --read-only-->  copperlint lint  -->  report (JSON)  -->  viewer / dashboard
        ^                                        |
        | undoable IPC commits                   +--> placer: writes a separate copy of the board
        |                                        +--> .kicad_dru export: managed block of custom rules
 copperlint daemon  <---- MCP (stdio) ---- coding agents
```

- **Lint** lit un fichier `.kicad_pcb` et ne l'écrit jamais. Le rapport est déterministe : les mêmes entrées donnent
  un corps de rapport identique à l'octet près.
- Les **règles** sont HARD (un défaut qui doit être corrigé) ou SOFT (un coût à réduire), auxquelles s'ajoutent des points MANUAL qui demandent
  le jugement d'une personne et apparaissent dans chaque rapport avec le statut attesté ou non attesté. Voir la [référence des règles](rules/index.md).
- L'**intention de conception** est un fichier YAML dans lequel l'ingénieur (ou un agent, sous forme de proposition) consigne ce que la
  carte doit faire : groupes, ancres, limites, contraintes. Seules les entrées approuvées par une personne sont utilisées. Voir
  [Intention de conception](guide/intent.md).
- Les **modifications en direct** d'une carte ouverte passent par l'API IPC de KiCad sous forme de commits, de sorte que chaque étape correspond à une entrée dans l'historique d'annulation.
  La sortie hors ligne est toujours écrite dans une copie distincte. Les empreintes verrouillées dans KiCad ou par l'intention de conception ne sont jamais déplacées.
- **Tout reste sur votre machine.** Le démon et le tableau de bord écoutent uniquement sur l'interface de bouclage (loopback) et exigent un
  jeton propre à chaque session.

## Installation

copperlint requiert Python 3.11 ou plus récent et est géré avec [uv](https://docs.astral.sh/uv/). Depuis une copie locale
du dépôt :

```bash
uv sync
uv run copperlint --help
```

La commande `lint` n'a besoin que du fichier de la carte. `lint --drc` nécessite en plus `kicad-cli` dans le `PATH`.
Le pont en direct nécessite une instance de KiCad en cours d'exécution avec l'API IPC activée (le groupe de dépendances `live`, installé par défaut).

Sous Windows, il y aura aussi une [application de bureau](guide/desktop-app.md) avec un installateur ; sa première
version n'est pas encore publiée.

## Démarrage rapide

```bash
uv run copperlint lint path/to/board.kicad_pcb --summary
```

Cette commande affiche le score, les constats par règle et les principaux constats, puis se termine avec le code `0` s'il n'y a aucune
violation HARD, `1` s'il y en a une, et `2` en cas d'erreur d'utilisation ou d'entrée. Sans `--summary`, le rapport JSON complet est
affiché ; `-o report.json` l'écrit dans un fichier que vous pouvez ouvrir dans la [visionneuse de rapports](demo/index.md).

Pour l'utiliser dans KiCad (constats en direct, superpositions, un agent de codage sur la carte ouverte) : [Démarrage rapide : utiliser copperlint dans KiCad](guide/quickstart-kicad.md).

Étapes suivantes : [Lint et rapports](guide/lint.md), puis [Intention de conception](guide/intent.md).
