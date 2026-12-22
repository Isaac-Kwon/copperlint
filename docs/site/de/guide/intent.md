---
translates: 5ac2390f5937
---

# Design Intent

Die Netzliste sagt, was verbunden ist. Die *Design-Intent*-Datei sagt, was der Entwickler darüber hinaus will: welche
Bauteile zusammengehören, an welcher Kante welcher Steckverbinder sitzt, wie nah ein Abblockkondensator an seinem Pin
liegen muss. Der Standardpfad ist `<board folder>/copperlint/design_intent.yaml`; eine andere Datei übergeben Sie mit `--intent`.
Das Dateiformat ist `schema: copperlint/intent@0`, siehe das [Intent-Schema](../schemas/index.md) und das zugehörige Beispiel.

## Freigabe

Jeder Eintrag enthält eine `provenance` (wer oder was ihn auf welchem Beleg erzeugt hat) und einen `status`:

- `proposed`: von einem Agenten, einem Skill oder dem Label-Miner geschrieben. **Wird von den Regeln ignoriert.**
- `approved`: eine Person hat ihn akzeptiert. Nur freigegebene Einträge verändern ein Lint-Ergebnis.

Ein Agent bearbeitet nie einen freigegebenen Eintrag; er schlägt einen neuen Eintrag oder einen Diff vor. Die Freigabe erfolgt
stets durch eine Person:

```bash
copperlint intent check   --intent design_intent.yaml --board board.kicad_pcb [--json] [--strict]
copperlint intent diff    old.yaml new.yaml
copperlint intent approve --intent design_intent.yaml --board board.kicad_pcb --by "Your Name" groups/BUCK
copperlint intent approve --all-proposed ...     # every proposed entry without errors
copperlint intent approve --auto ...             # apply the project's approval policy (needs --board)
copperlint intent propose-merge ...              # merge a draft or an agent proposal into the project intent
```

`intent approve --dry-run` zeigt, was sich ändern würde. Eine *Freigaberichtlinie* (`schema: copperlint/approval-policy@0`)
legt fest, welche Arten von Einträgen ein Agent vorschlagen darf und welche Vorschläge automatisch freigegeben werden
dürfen, zum Beispiel aus der Netzliste gewonnene Einträge zur Nähe von Abblockkondensatoren, die einen Beleg enthalten.

## Grenzwerte

`limits` setzen einen Regelparameter für ein einzelnes Bauteil, einen Pin, ein Netz, ein Paar oder einen Intent-Eintrag
statt für das ganze Board:

```yaml
limits:
  - id: U_BUCK_VIN_CIN
    rule: PROX-DECAP
    param: max_distance_mm
    value: 2.0
    on: {pin: U_BUCK.VIN}
    provenance: {by: human, evidence: "datasheet layout guidance"}
    status: approved
```

Rangfolge, höchste zuerst: ein freigegebener `limits`-Eintrag je Instanz, die `rules.<RULE-ID>.params` auf Board-Ebene, der
Kommandozeilenparameter `--param`, das Fertigungsprofil, der Standardwert der Regel. Jeder Befund nennt, woher sein Grenzwert
stammt (`limit_source`), und der Bericht listet jede verwendete Überschreibung auf. Einträge, die ein Bauteil benennen,
enthalten einen `bound`-Hash und veralten (und werden nicht angewendet), wenn sich das Bauteil ändert.

Welche Parameter einen Wert je Instanz akzeptieren und was jeweils als „strenger“ gilt, steht auf jeder
[Regelseite](../rules/index.md).

## Randbedingungen

Passt keine benannte Regel, formulieren `constraints` eine generische Anforderung. Jeder `kind`-Wert ist eine SOFT-Regel, die nur
freigegebene Einträge prüft:

| `kind` | Legt fest |
| --- | --- |
| `CON-DIST` | einen Mindest- oder Höchstabstand zwischen zwei Bauteilen oder Pins |
| `CON-REGION` | einen Keep-in- oder Keep-out-Bereich (er kann mit einem Bauteil mitwandern) |
| `CON-SIDE` | die Boardseite, auf der ein Bauteil sitzt, oder dieselbe Seite wie ein anderes Bauteil |
| `CON-ORIENT` | zulässige Drehwinkel oder ein Drehwinkel relativ zu einem anderen Bauteil |
| `CON-SPREAD` | die größte Ausdehnung einer Menge von Bauteilen |
| `CON-NET-LEN` | die maximale Länge eines Netzes oder Pfads |
| `CON-NET-VIAS` | die maximale Anzahl von Vias in einem Netz |

Randbedingungen und Grenzwerte können `citations` enthalten (Dokument-Hash, Seite, Zitat), sodass sich eine Zahl bis zur Quelle
zurückverfolgen lässt.

## Netzsignale

`net_signals` enthält Geschwindigkeits- und Rauschangaben je Netz, damit spätere Prüfungen und der Router wissen, wie
schnell ein Netz schaltet und wie viel Rauschen es verträgt. Jeder Eintrag nennt `nets` (Namen oder Glob-Muster) und
gibt einige der folgenden Felder an, alle als ganze Zahlen. Liegt ein Netz in mehreren genehmigten Einträgen, nimmt jedes Feld den konservativen Wert (kleinstes `edge_rise_ps` und `noise_tolerance_uv`, größtes `swing_mv`, `toggle_khz` und `bandwidth_khz`); abweichende Rollen werden zu `both`. Der Lint-Bericht vermerkt die Überschneidung und auch ein Muster, das auf kein Netz passt:

| Feld | Einheit | Bedeutung |
| --- | --- | --- |
| `role` | | `aggressor` (treibt schnelle Flanken), `victim` (braucht einen ruhigen Pfad) oder `both` |
| `edge_rise_ps` | ps | schnellste 10-90-%-Flanke des Netzes an seiner Last und Versorgung |
| `toggle_khz` | kHz | höchste Takt-, Bit- oder Schaltrate; 0 bedeutet statisch |
| `bandwidth_khz` | kHz | Victim: das Signalband, das sauber bleiben muss |
| `swing_mv` | mV | Aggressor: der Spannungshub einer Flanke |
| `noise_tolerance_uv` | uV | Victim: das größte eingekoppelte Rauschen, das das Netz verträgt; bei einem Wandlereingang ein halbes LSB |

Ein fehlendes Feld ist unbekannt, nie null. Jede Zahl braucht eine `basis` (`datasheet`, `intent` oder `heuristic`),
und `datasheet` sowie `intent` brauchen zusätzlich eine `cite`: das Datenblatt mit Seite oder Tabelle oder die ID des
Intent-Eintrags, aus dem die Zahl stammt. `bandwidth_khz` und `noise_tolerance_uv` eines Victims stammen nur aus einem
Datenblatt und werden nie geschätzt; ein Victim ohne sie gilt als nicht tolerant. Die Intent-Prüfung meldet eine fehlende Basis, eine Basis ohne Wert, eine fehlende Quellenangabe und eine Basis ohne Datenblatt bei einem Victim-Feld als Fehler. Die Regeln behandeln ein Feld ohne gültige Basis als heuristisch, ignorieren ein Victim-Feld, dessen Basis nicht `datasheet` ist (als Kontext-Unbekanntes gemeldet), und ignorieren jeden Wert, der keine ganze Zahl ist oder unter seinem Minimum liegt (`edge_rise_ps`, `swing_mv` und `noise_tolerance_uv` mindestens 1; `toggle_khz` und `bandwidth_khz` mindestens 0). Der Planer schlägt Einträge mit
groben Standardwerten je Kategorie vor, die als `heuristic` markiert sind; eine Person genehmigt sie wie jeden anderen
Eintrag, und nur genehmigte Einträge werden gelesen. Ein Eintrag, der einer Netzklasse widerspricht, ist in der Intent-Prüfung eine Warnung (`signal-class-conflict`): ein Victim an einem `clock`- oder `high_speed`-Netz oder ein Aggressor mit einer Flanke von 10 ns (10000 ps) oder schneller an einem `analog`- oder `sensitive`-Netz.

Genehmigte Einträge werden von den Lint-Regeln gelesen. Ein Eintrag mit einer Flanke bis zur Bereichsgrenze (`scope_max_rise_ps`, Standard 10 ns) nimmt sein Netz in den Geltungsbereich der Hochgeschwindigkeits- und Rückweg-Regeln auf (`HS-BEND`, `RET-PATH`, `RET-VIA`, `STACK-REF`, `STUB`). Ein nicht toleranter Victim-Eintrag (Rolle `victim` oder `both` ohne `noise_tolerance_uv` aus dem Datenblatt) lässt außerdem die Abschnitte von `MS-CLK-ADC`, `MS-DIG-AWAY` und `NOISE-3W` an seinem Netz, die `sim_margin_ratio` des Grenzwerts erreichen, als simulationsbedürftig auflisten, neben den Abschnitten nahe am Grenzwert. Die Einträge legen außerdem die Geschwindigkeitsreihenfolge der Netze fest, die `ROUTE-DETOUR` verwendet. Das Genehmigen eines Eintrags kann also den Lint-Bericht ändern, nicht nur den Intent-Hash.

## Weitere Abschnitte

`groups`, `anchors`, `partitions`, `proximity_rules`, `hot_loops`, `net_classes`, `matched_groups`, `diff_pairs`,
`current_paths`, `kelvin`, `decap`, `thermal_pairs` und `locks` liefern Eingabedaten für die Regeln und den Placer. Bauteile werden über
Aliase referenziert, die anhand der Tabelle `components` aufgelöst werden: zuerst der Symbolpfad, bei reinen Board-Elementen die
Footprint-UUID, zuletzt der Referenzbezeichner (mit einer Warnung). Das Schema dokumentiert jedes Feld.

`layout_patterns` legt wiederholte und geordnete Anordnungen fest, etwa Kanal-Arrays, Daisy Chains und
Steckverbinderreihen; siehe [Layout-Muster](patterns.md).
