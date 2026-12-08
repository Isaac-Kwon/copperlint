---
translates: 99e7c0675a2f
---

# Performances et module natif

copperlint est du Python pur et n'a besoin de rien d'autre. Un module Rust facultatif, `copperlint-native`, exécute plus vite les boucles critiques. Chaque noyau conserve son code Python comme référence : avec le module, sans lui, ou avec `COPPERLINT_NO_NATIVE=1`, le rapport de lint est identique à l'octet près et le placeur effectue les mêmes déplacements.

## Ce qui tourne en Rust

| Noyau | Utilisé par | Ce qu'il remplace |
| --- | --- | --- |
| Analyseur de S-expressions | toute commande qui lit un `.kicad_pcb` | le tokeniseur à expressions régulières |
| Filtre de boîtes des sites | la recherche de légalisation du placeur | un test de boîte numpy par pose candidate, désormais un appel par anneau de poses |
| Requêtes de contour | règles du graphe de cuivre (chemin de retour, via dans un pad, règles de garde et de pont de cuivre entre antipads (web)) | point-dans-polygone et arêtes-dans-boîte sur les contours de zones, avec un arbre d'intervalles pour les grands contours |
| Chevauchement, pénétration et écart de polygones, et phase large des boîtes | HARD-OVERLAP et les utilitaires de géométrie | la géométrie exacte en arithmétique entière, en Python |
| Affectation (algorithme hongrois) | PROX-DECAP | l'affectation en Python |
| Rotation en virgule fixe des points et des boîtes de pads | placement des pads et des courtyards partout | code numpy et entier Python pour chaque point |

Tous utilisent l'arithmétique entière avec la même règle d'arrondi que le code Python. Une entrée qu'un noyau ne couvre pas (une coordonnée au-delà d'environ 1 m, un polygone de courtyard non convexe, un nombre qui ne tient pas sur 128 bits) est rejetée et le code Python prend le relais, si bien que le résultat ne dépend jamais de l'implémentation qui a effectué le calcul.

## Vitesse

Gains typiques sur une machine Windows avec CPython 3.12 (meilleur temps sur plusieurs exécutions ; ils varient selon la carte) :

| Charge de travail | Python | Avec le module natif |
| --- | --- | --- |
| Analyse des fichiers de cartes du corpus de test | 1,5 s | 0,4 s (4x) |
| Lint complet, 16 cartes de 40 à 800 composants | 6,6 s | 4,2 s (1,6x) |
| Placeur, 300 composants, 3000 candidats | 20,4 s | 7,4 s (2,8x ; le noyau d'affectation à lui seul donne 1,9x) |

Les grandes zones de règles et les longs nets routés gagnent davantage, les petites cartes moins : l'essentiel du temps d'un petit lint est le démarrage de Python. `bench/solver/native_speedup.py` reproduit ces chiffres sur votre machine.

## Obtenir le module

La release inclut un wheel par plateforme (Windows x64, macOS Intel et Apple silicon, Linux x86_64), chacun pour Python 3.11 et versions ultérieures. Installez celui de votre plateforme à côté de copperlint :

```bash
pip install --no-deps copperlint_native-<version>-cp311-abi3-<platform>.whl
python -c "from copperlint import _native; print(_native.NATIVE is not None)"
```

Pour le compiler vous-même, il faut Rust et maturin, puis exécuter `maturin develop --release -m native/copperlint-native/Cargo.toml` dans l'environnement virtuel du projet. Un module compilé avec une autre version des noyaux est ignoré. `COPPERLINT_NO_NATIVE=1` le désactive.
