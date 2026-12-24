---
translates: d88e1dd555ba
---

# Platzierungsvarianten

Ein Lauf liefert eine Platzierung. Wenn Sie wählen möchten, kann copperlint mehrere Kandidaten für die ganze Platine
oder für eine Gruppe von Bauteilen (eine Teilschaltung) erzeugen, sie ordnen und nebeneinander zeigen. Sie vergleichen
und Sie wählen. Nichts bewegt sich, bis Sie **Apply** drücken.

Kandidaten und die Farbkarte sind Vorschauen. Sie werden auf Kopien berechnet und als Geister im Platinenbild gezeichnet.
Nur eine Person wendet einen Kandidaten an, im Fenster. Ein Agent kann einen Satz starten und lesen, aber nicht wählen.

## Einen Satz erzeugen

Öffnen Sie den Tab **Variants**. Tragen Sie oben den **Scope** (`board` oder die ID einer Gruppe) und die Zahl der
**Candidates** (2 bis 8, die Höchstzahl, die Sie anfordern; copperlint versucht bis zu dreimal so viele Läufe und verwirft Läufe, die mit denselben Verschiebungen enden, ein Satz kann also weniger Zeilen haben als angefordert) ein und drücken Sie **Run candidates**. Die Platine ändert sich dabei nicht. Ein Agent kann
dasselbe mit `run_placer` und dem Argument `variants` anstoßen und das Ergebnis mit `get_assembly` (`kind: variants`)
lesen; der Satz erscheint dann auch in diesem Tab.

Gleiche Eingaben ergeben gleiche Kandidaten, ein Satz lässt sich also mit demselben Ergebnis neu erzeugen.

Ein Satz wird in einem Ordner `variants` neben der Design-Intent-Datei (neben `assembly.yaml`) aufbewahrt, so dass der
Satz und der Vermerk einer Wahl auch nach einem Neustart des Daemons noch da sind. Ein neuer Satz desselben Scopes
ersetzt den älteren. Die Kopien eines vollen Routings bleiben in einem temporären Ordner.

Für die ganze Platine nimmt jeder Kandidat alle Gruppen von der Platine und setzt sie alle neu, danach ordnet er
die einzelnen Bauteile. Eine Gruppe, deren Bauteile von Leiterbahnen gehalten werden, wird nicht neu gesetzt; der
Satz führt sie als behalten. Ihre Bauteile ohne Leiterbahn können sich beim Ordnen der einzelnen Bauteile noch etwas bewegen. Der Satz enthält außerdem die Platine, wie sie jetzt ist, als Vergleichsreferenz; sie ist
kein Kandidat und kann nicht gewählt werden.

Für eine Gruppe innerhalb einer anderen Gruppe macht copperlint einen Lauf: Eine solche Gruppe wird dort neu gesetzt, wo
sie steht, und keine Strategie ändert das; der Satz hat also einen Kandidaten, und der Tab sagt es.

Ein Satz, der nicht erzeugt werden kann, sagt sofort warum, und es entsteht kein Kandidat:

- es gibt keinen Bestückungsplan (zuerst einen vorschlagen und freigeben);
- Leiterbahnen halten jedes Bauteil, das ein Lauf bewegen könnte, oder ein Bauteil jeder platzierten Gruppe (diese
  Leiterbahnen in KiCad entfernen);
- auf der Platine wurde noch nichts mit Assemble platziert (zuerst Assemble ausführen).

Scheitert ein Satz oder ein volles Routing, nachdem es begonnen hat, sagt der Tab über der Tabelle warum.

## Die Tabelle lesen

Jede Zeile ist ein Kandidat: **Rank**, **Name**, **Strategy**, HARD, SOFT, **Moved** (Bauteile), **Open (coarse)** und
bei gerouteten Kandidaten **Routed** (Fertigstellung), **Vias** und **Open**. Beim Erzeugen eines Satzes routet copperlint standardmäßig die besten zwei Kandidaten auf einer Kopie und ordnet sie nach dem Ergebnis neu ein. Die übrigen zeigen nur die grobe Zahl, bis Sie **Route fully (R)** drücken. Ein Klick auf eine Spalte sortiert danach. Die erste Zeile, kursiv, ist die Referenz: das Board, wie es jetzt ist, auf dieselbe Weise bewertet. Es ist der Standardlauf, mit dem jeder Kandidat verglichen wird; es hat keinen Rang und kann nicht gewählt werden. Über der Tabelle steht, welche Gruppen fest blieben (nicht neu platziert, mit dem Grund); jede andere Gruppe des Bereichs wurde variiert.

Die Rangfolge setzt zuerst weniger HARD-Befunde, dann deren Größe, dann die grobe Zahl offener Verbindungen, dann SOFT.
Die grobe Zahl ist eine Schätzung. Ein auf einer Kopie gerouteter Kandidat wird unter den gerouteten nach dem Lint dieser
Kopie neu eingeordnet. Andere Spalten, etwa die Streuung, dienen nur zum Lesen. Ein Kandidat, der nicht fertig wurde, zeigt **failed**, hat keine Zahlen (er steht hinter den anderen) und sagt unter seinem Bild, warum er nicht fertig wurde. Einer, der sein Zeitlimit erreichte (capped), zeigt eine Rangnummer, steht aber hinter allen fertigen. Keinen von beiden können Sie wählen (das Fenster sagt „This candidate did not finish, so it cannot be picked“), und keinen können Sie vollständig routen.

## Zwei vergleichen

Zwei Bilder, **A** und **B**, liegen nebeneinander. Es sind feste Bilder: Es gibt kein Zoomen und kein Verschieben. Wählen Sie eine
Zeile für A und drücken Sie **Space**, um eine andere Zeile nach B zu setzen. **X** tauscht beide. Unter jedem Bild
stehen seine Zahlen: Fertigstellung, Vias und offene Verbindungen, oder "Coarse only".

Schalter für die Bilder:

- **Ghost tracks (T)**: die Leiterbahnen einer gerouteten Kopie, blass gezeichnet.
- **Heat tiles (C)**: wo die Verdrahtung eng würde.
- **Open links (N)**: die noch nicht gerouteten Verbindungen. Nach einem vollen Routing sind es die Verbindungen, die
  die geroutete Kopie offen ließ; davor wird jede Verbindung des Kandidaten als Luftlinie gezeichnet.
- **Differences (D)**: die gegenüber der Platine verschobenen Bauteile.

**Route fully (R)** routet den gewählten Kandidaten auf einer Kopie, damit sein Bild echte Leiterbahnen zeigt. Routing ist
nur eine Vorschau: Die Bahnen werden nie auf Ihre Platine angewendet, und die Kopie bleibt nicht neben ihr liegen. Die Kopie wird von der Platine so erstellt, wie sie jetzt in Ihrer Sitzung vorliegt, daher zählen nicht gespeicherte Verschiebungen und Bahnen mit. Geroutet wird mit den Netzklassen und Via-Regeln der
KiCad-Projektdatei neben Ihrer Platine (`.kicad_pro`), wie bei `copperlint route`. Konnte ein Satz einen Kandidaten
nicht auf einer Kopie routen, sagt sein Bild warum (zum Beispiel: KiCad war beschäftigt).

Hat der Router eine Verbindung geschlossen, obwohl eine HARD-Regel verletzt wird, sagt das eine Warnung unter dem Bild
und nennt die ersten fünf. Das Routing-Dokument eines Kandidaten listet unter `needs_sim` außerdem die gekoppelten Strecken, die `MS-DIG-AWAY`, `MS-CLK-ADC` und `NOISE-3W` durchlassen, aber nicht beurteilen (dieselben Einträge wie in der Ergebnisdatei von route; die ersten 50, der Rest wird in `needs_sim_more` gezählt). Prüfen Sie sie in einer Schaltungssimulation. Das Fenster zeigt die Anzahl unter dem Bild, mit den ersten Einträgen.

## Tasten

Hoch und Runter oder J und K wählen eine Zeile, 1 bis 9 springen zu einer Zeile. Space setzt B, X tauscht, T, C, N und D
sind die obigen Schalter, R routet vollständig, Enter zeigt die Vorschau, Esc verwirft sie. Die Tasten wirken, wenn das
Panel den Fokus hat; jede Taste hat auch eine Schaltfläche.

## Vorschau, dann Apply

**Enter** (oder die Schaltfläche **Preview**) fragt den Daemon, was die Wahl bewirken würde, und zeigt die HARD-Zahl vorher und nachher sowie eine Warnung, falls sie steigen würde. Ein weiteres Enter setzt den Fokus auf **Apply**; eine Taste wendet nie von selbst an.
Danach:

- **Apply** überträgt alle Verschiebungen als einen Schritt auf die Platine. In KiCad macht **Strg+Z** den ganzen Schritt
  rückgängig. Es geht nur auf der Platine, für die der Kandidat erzeugt wurde. Eine Wahl kann auch „waiting for KiCad“ melden (nichts ist endgültig, bis KiCad antwortet) oder „rolled back by the check“ (nichts hat sich geändert). Eine erfolgreiche Wahl hält außerdem die neuen Positionen der Gruppen im Assembly-Plan fest.
- **Discard** verwirft die Vorschau.

copperlint lehnt die Wahl ab und ändert nichts, wenn:

- sie die HARD-Zahl erhöhen würde oder die Commit-Prüfung sie zurückrollen würde;
- eines ihrer Bauteile gesperrt, gehalten oder in einer Handgruppe ist, denn eine Wahl gilt ganz oder gar nicht;
- sich Platine oder Plan seit dem Erzeugen des Satzes geändert haben (die Zeilen werden grau, und der Tab verlangt einen
  neuen Lauf).

Offline geht die Wahl nur in die getrennte Kopie, nie in Ihre Platinendatei.

## Siehe auch

- Der [Plan-Tab](plan-tab.md) und die [gestufte Montage](assembly.md), wo Gruppen vorbereitet und platziert werden.
- [Eine Gruppe von Hand platzieren](hand.md), mit der Farbkarte **Where can it go?**.
- [Wo eine Person eingreift](human-loop.md) für die übrigen Vorschauen und die Apply-Regel.
- [Daemon und MCP](daemon-mcp.md) für die Agentenseite.
