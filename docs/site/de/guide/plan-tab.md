---
translates: 8d45f34bf622
---

# Der Plan-Tab

Der Plan-Tab des copperlint-Fensters zeigt den Plan des [gestuften Aufbaus](assembly.md) als Baum aus Gruppen und
Bauteilen und lässt ihn bearbeiten. Der Plan ist die Datei `copperlint/assembly.yaml`; ihn zu bearbeiten bewegt nichts auf
der Platine. Der Tab braucht eine Platinensitzung, live aus KiCad oder offline. Mit einem bloßen Report ist er leer. Die
Ziffer 9 öffnet ihn.

## Einen Plan beginnen

Gibt es keinen Plan, wählen Sie, wie Sie beginnen. Der Plan wird sofort geschrieben.

- **Start empty**: keine Gruppen.
- **One group per schematic sheet**: Die Gruppen verschachteln sich wie die Blätter. Mit *Let copperlint form small groups
  inside each sheet* (standardmäßig an) werden Abblockkondensatoren, Reglerbauteile und Ähnliches unter ihrem IC
  gesammelt.
- **Start from the automatic proposal**: der Entwurf, den copperlint aus der Netzliste und der Entwurfsabsicht erstellt.
- **Ask the AI planner** öffnet den [KI-Chat](ai-chat.md), in dem die Planer-Rolle die Gruppen vorschlagen kann.

## Den Baum lesen

Links steht der Plan. Eine Gruppenzeile zeigt, wer sie erstellt hat (KI-Planer, Proposer, Person oder Auffüllung), ihre
Id, Bezeichnung, Art, Domäne und Region (eine geerbte Region ist abgedunkelt), die eigene und die Gesamtzahl der
Bauteile, ihren Status (todo, staged, placed oder skipped) und die Warnungen der Planprüfung, etwa *big group*, *single
part*, *nested deep* oder *parts that fit another group*. Die Warnungen sind Hinweise und blockieren nichts.

Eine Bauteilzeile zeigt Referenz, Wert, Footprint, Blatt und den Grund, warum das Bauteil in seiner Gruppe ist, dazu die
Marken *seed* (das Bauteil, um das eine Gruppe gebaut ist), *held*, *locked* und *left out on purpose*.

Rechts listet **Not in any group** die übrigen Bauteile, gruppiert nach Blatt, Art, Wert oder Gehäuse. Jede Seite hat ihren
eigenen Filter. *Collapse to groups* blendet die Bauteile aus, *Expand to parts* zeigt sie, und die Zeile über dem Baum
zählt Gruppen und Bauteile.

## Bauteile wählen

Klicken Sie eine Zeile an, um sie zu wählen, Strg+Klick fügt eine hinzu oder entfernt sie, Umschalt+Klick wählt einen
Bereich. Eine einfache Wahl auf einer Seite hebt die Wahl auf der anderen auf. **Clear** entfernt die Wahl. Die Zeile über
dem Baum sagt, woher die Wahl stammt: *Picked here*, oder *Selected in KiCad* mit der Uhrzeit, zu der sie übernommen
wurde. Bei einer Live-Platine wählt ein Doppelklick oder Enter auf einer Zeile das Bauteil oder alle Bauteile der Gruppe
in KiCad aus und zoomt darauf; siehe den Abschnitt „Der KiCad-Schaltplan“ am Ende.

## Bearbeiten

| Aktion | Taste | Wirkung |
| --- | --- | --- |
| New group | `n` | macht aus den gewählten Bauteilen und Gruppen eine Gruppe, mit Bezeichnung, Id, Art, Domäne und übergeordneter Gruppe; ohne Id wird eine aus der Bezeichnung oder dem ersten Bauteil gebildet |
| Move to... | `m` | verschiebt die Wahl in eine Gruppe; ohne Zielgruppe gehen Bauteile in den Pool und Gruppen auf die oberste Ebene |
| Edit | F2 | Bezeichnung, Art, Domäne, Region, Spielraum und Notiz einer Gruppe |
| Merge into... | | führt eine Gruppe mit einer anderen zusammen, die nicht unter ihr liegt |
| Dissolve | Entf auf einer Gruppe | entfernt eine Gruppe; ihre Bauteile gehen in die Gruppe darüber oder in den Pool (fragt nach) |
| Up, Down | Alt+Hoch, Alt+Runter | verschiebt eine Gruppe unter ihren Nachbarn; die Reihenfolge ist die Aufbaureihenfolge |
| To the pool | Entf auf einem Bauteil | nimmt Bauteile aus ihrer Gruppe |
| Leave out on purpose | | hält fest, dass Bauteile zu keiner Gruppe gehören, mit optionalem Grund |
| Remove the mark | | macht das Obige rückgängig |

Auch Ziehen geht: Zeilen auf eine Gruppe, Gruppen auf *Drop groups here for the top level* und Bauteile auf die rechte
Seite, um sie herauszunehmen. Eine Gruppe, aus der das letzte Bauteil und die letzte Untergruppe verschwinden, wird
entfernt.

In einem Baum bewegen die Pfeiltasten, Pos1 und Ende, Rechts und Links öffnen und schließen eine Gruppe, `*` öffnet alle
Gruppen neben der aktuellen, Leertaste wählt, Strg+A wählt jedes sichtbare Bauteil und Esc löscht die Wahl.

## Entwurf und Save

Änderungen werden zuerst als **Entwurf** im Fenster gehalten. Der Baum zeigt den Plan so, wie *Save* ihn schreiben würde,
jeder Schritt wird ohne Schreiben geprüft, und ein Schritt, der einen ungültigen Plan ergäbe, wird mit Begründung
abgelehnt. Die Entwurfsleiste zählt die ungespeicherten Änderungen, und ein Punkt markiert den Tab.

- **Save** (Strg+S) schreibt den Entwurf. **Undo** (Strg+Z), **Redo** (Strg+Y oder Strg+Umschalt+Z) und **Discard**
  wirken nur auf den Entwurf; gespeicherte Änderungen werden hier nicht rückgängig gemacht.
- Ein Entwurf fasst bis zu 200 Änderungsoperationen (eine Aktion kann mehrere umfassen). Ab 180 bittet die Leiste zu
  speichern.
- Der Entwurf übersteht ein Neuladen der Seite. Beim Wechsel der Platine werden Sie gefragt, ob Sie ihn behalten oder
  verwerfen.
- Wurde der Plan geprüft und ändern Ihre Bearbeitungen ihn, sagt die Leiste, dass Speichern die Prüfung verwirft.
- Ändert sich der gespeicherte Plan während Ihrer Bearbeitung (ein Planer oder ein anderes Fenster hat ihn geschrieben),
  wird der Entwurf auf den neuen Plan angewendet. Sie werden gefragt, ob Sie Schritte behalten oder verwerfen, die nicht
  mehr passen oder eine geänderte Gruppe betreffen. Ein Schritt, der nicht passt, hält *Save* an, bis Sie ihn lösen oder
  rückgängig machen. Wird die Änderung erst beim *Save* bemerkt, wird nichts gespeichert: Prüfen Sie den Entwurf und
  speichern Sie erneut.

Eine Gruppe, die Sie anlegen oder bearbeiten, wird als Ihre markiert. Die Bearbeitung des Plans durch einen Agenten kann
sie weder ändern noch entfernen, es sei denn, der Agent erklärt, dass Sie es verlangt haben.

## Den Plan ersetzen

**Replace the plan...** beginnt von vorn (leer, pro Blatt oder aus dem Vorschlag). Ungespeicherte Änderungen müssen vorher
gespeichert oder verworfen werden. *Keep the groups people made or edited* ist standardmäßig an. Der Dialog zeigt, wie
viele Gruppen hinzukämen, entfielen und sich änderten, bevor etwas geschrieben wird, und die Schaltfläche fragt noch
einmal nach.

## Der KiCad-Schaltplan

Das Fenster liest und schreibt den Schaltplan nie. Es verbindet sich über das Cross-Probing von KiCad: Ein im
Schaltplaneditor gewähltes Bauteil wird auf der Platine ausgewählt, und das Fenster liest diese Platinenauswahl; ein auf
der Platine ausgewähltes Bauteil zeigt KiCad im Schaltplaneditor. Die Verbindung funktioniert also nur, wenn die Platine
live aus KiCad geöffnet ist, und die Schaltflächen unten erscheinen nur dann. Bei einer Offline-Platine oder einem
Report fehlen sie, und ein Doppelklick meldet, dass das Auswählen eine Live-Platine braucht.

Damit das Cross-Probing funktioniert, öffnen Sie Schaltplan und Platine über den KiCad-Projektmanager, nicht als getrennte
Programme, und lassen Sie die Cross-Probing-Einstellungen von KiCad an. Ein einzeln gestarteter Schaltplaneditor und
Platineneditor sprechen nicht miteinander, und copperlint kann das nicht ändern. Ein Hinweis über dem Baum sagt das, bis
Sie ihn schließen, und erscheint immer, solange kein offener Schaltplan erkannt wird. Die einzige Frage, die copperlint
KiCad zum Schaltplan stellt, ist, ob einer geöffnet ist.

- **Take the KiCad selection** wählt im Fenster die Bauteile, die jetzt in KiCad ausgewählt sind, öffnet die Gruppen, die
  sie enthalten, und leert beide Filter. Ist keines der ausgewählten Bauteile im Plan, ändert sich nichts, und eine
  Meldung sagt es.
- **Follow the KiCad selection** tut dasselbe bei jeder Änderung der KiCad-Auswahl, sodass ein Klick im Schaltplan das
  Bauteil im Baum zeigt. Die Einstellung bleibt für die Browsersitzung erhalten. Eine Auswahl aus dem Fenster selbst wird
  erkannt und kommt nicht zurück. Follow sieht keine Abwahl: KiCad behält die alte Platinenauswahl, wenn Sie in den leeren
  Bereich des Schaltplans klicken, daher bleibt die Wahl bis zur nächsten Wahl in KiCad oder bis *Clear*.
- **Eine Gruppenzeile** wählt alle ihre Bauteile in KiCad aus, und der Schaltplaneditor zeigt sie. Der Schaltplan zeigt
  jeweils ein Blatt. Liegen die Bauteile auf mehreren Blättern, bietet ein kleines Menü alle Bauteile (auf der Platine)
  oder ein Blatt mit seiner Bauteilzahl an; der Schaltplan zeigt nur die Bauteile des gewählten Blatts. „Alle“ wählt sie
  auf der Platine aus, doch der Schaltplan zeigt weiterhin nur ein Blatt.

Grenzen: Das Fenster kann eine Auswahl im Schaltplan nicht von einer auf der Platine unterscheiden und sagt nur *Selected
in KiCad*. Übernommen werden nur Bauteile des Plans; Leitungen, Versorgungssymbole und Texte sind keine Bauteile.
copperlint kann im Schaltplaneditor weder direkt eine Auswahl setzen noch Gruppen daraus lesen: Der Schaltplaneditor der
getesteten KiCad-Version antwortet über die API fast auf nichts, daher läuft alles über die Platine. Getestet wurde mit
KiCad 10 unter Linux; andere Versionen und Windows sind nicht geprüft. Das Bearbeiten des Plans braucht KiCad überhaupt
nicht.
