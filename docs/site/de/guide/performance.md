---
translates: 99e7c0675a2f
---

# Performance und das native Modul

copperlint ist reines Python und braucht nichts weiter. Ein optionales Rust-Modul, `copperlint-native`, führt die rechenintensiven Schleifen schneller aus. Jeder Kernel behält seinen Python-Code als Referenz: Mit Modul, ohne Modul oder mit `COPPERLINT_NO_NATIVE=1` ist der Lint-Bericht byteidentisch und der Placer führt dieselben Platzierungsschritte aus.

## Was in Rust läuft

| Kernel | Verwendet von | Was er ersetzt |
| --- | --- | --- |
| S-Expression-Parser | jeder Befehl, der eine `.kicad_pcb` liest | der Tokenizer auf Basis regulärer Ausdrücke |
| Site-Box-Filter | die Legalisierungssuche des Placers | ein numpy-Boxtest pro Kandidatenpose, jetzt ein Aufruf pro Ring von Posen |
| Ring-Abfragen | Kupfergraph-Regeln (Rückstrompfad, Via im Pad, Guard- und Web-Regeln) | Punkt-im-Polygon und Kanten-in-Box auf Zonenumrissen, mit einem Intervallbaum für große Umrisse |
| Polygonüberlappung, -durchdringung, -abstand und Box-Broad-Phase | HARD-OVERLAP und die Geometrie-Helfer | die exakte Ganzzahlgeometrie in Python |
| Zuordnung (Ungarische Methode) | PROX-DECAP | die Zuordnung in Python |
| Festkomma-Rotation von Punkten und Pad-Boxen | Pad- und Courtyard-Platzierung überall | numpy- und Python-Ganzzahlcode pro Punkt |

Alle verwenden Ganzzahlarithmetik mit derselben Rundungsregel wie der Python-Code. Eine Eingabe, die ein Kernel nicht abdeckt (eine Koordinate jenseits von etwa 1 m, ein nicht konvexes Courtyard-Polygon, eine Zahl, die nicht in 128 Bit passt), wird abgelehnt und der Python-Code übernimmt, sodass das Ergebnis nie davon abhängt, welche Implementierung gerechnet hat.

## Geschwindigkeit

Typische Geschwindigkeitsgewinne auf einem Windows-Rechner mit CPython 3.12 (bester von mehreren Durchläufen; die Werte schwanken je nach Platine):

| Arbeitslast | Python | Mit dem nativen Modul |
| --- | --- | --- |
| Parsen der Platinendateien des Testkorpus | 1,5 s | 0,4 s (4x) |
| Vollständiger Lint, 16 Platinen mit 40 bis 800 Bauteilen | 6,6 s | 4,2 s (1,6x) |
| Placer, 300 Bauteile, 3000 Kandidaten | 20,4 s | 7,4 s (2,8x; der Zuordnungskernel allein brachte 1,9x) |

Große Regelbereiche und lange geroutete Netze profitieren stärker, kleine Platinen weniger: Bei einem kleinen Lint entfällt die meiste Zeit auf den Start von Python. `bench/solver/native_speedup.py` reproduziert diese Messwerte auf Ihrem Rechner.

## Das Modul beziehen

Das Release enthält pro Plattform ein Wheel (Windows x64, macOS Intel und Apple Silicon, Linux x86_64), jeweils für Python 3.11 und neuer. Installieren Sie das passende Wheel für Ihre Plattform zusätzlich zu copperlint:

```bash
pip install --no-deps copperlint_native-<version>-cp311-abi3-<platform>.whl
python -c "from copperlint import _native; print(_native.NATIVE is not None)"
```

Um das Modul selbst zu kompilieren, brauchen Sie Rust und maturin; führen Sie `maturin develop --release -m native/copperlint-native/Cargo.toml` in der virtuellen Umgebung des Projekts aus. Ein Modul, das aus einer anderen Version der Kernel gebaut wurde, wird ignoriert. `COPPERLINT_NO_NATIVE=1` deaktiviert es.
