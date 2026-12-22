---
translates: a149de0ae1fd
---

# Eine Gruppe von Hand platzieren

Standardmäßig platziert der [schrittweise Zusammenbau](assembly.md) jede Gruppe: Der Assembler-Chat oder die
Standardrichtlinie erledigt das. Für eine Gruppe, die Sie selbst anordnen wollen, etwa eine heikle Referenz oder eine
Eingangsstufe, können Sie festlegen, dass eine Person sie platziert. Der Lauf lässt diese Bauteile dann in Ruhe und wartet
nur dort auf Sie, wo er Ihr Ergebnis braucht.

## Wer eine Gruppe platziert

Jede Gruppe des [Plans](plan-tab.md) hat ein **Placement** mit drei Werten. Eine Gruppe ohne eigenen Wert erbt den der
übergeordneten Gruppe; ohne Wert irgendwo platziert die KI, wie bisher.

| Wert | Bedeutung |
| --- | --- |
| AI | der Lauf platziert die Gruppe, wie immer |
| person | Sie ordnen die Bauteile an und setzen die Gruppe auf das Board; mit Done sind die Bauteile gehalten (held), kein Agent, keine Richtlinie und kein Placer bewegt sie |
| person, inside | Sie ordnen die Bauteile innerhalb der Gruppe an; der Lauf darf die Gruppe beim Einpassen auf das Board als starren Körper verschieben und drehen, die von Ihnen gebaute Form bleibt erhalten |

Der Wert wird an drei Stellen gesetzt, alle sind Planänderungen (ein geprüfter Plan verliert seine Prüfung, wie bei jeder
Änderung):

- die Spalte **Placement** im Baum der Tabs Assembly, Plan und Hand placement;
- der **Schalter für den ganzen Lauf** im Tab Assembly: *AI places all* (Standard), *I place all* oder *Per group*, das
  jede Gruppe ihrem Spaltenwert überlässt;
- **Take over** in der Gruppenansicht einer KI-Gruppe: Sie wird auf *person* gesetzt und geöffnet. Das Ergebnis der KI ist
  Ihr Ausgangspunkt.

Sie dürfen jeden Wert setzen. Ein Agent darf den Wechsel von AI zu person nur als Vorschlag in der Prüfliste des Plans
machen und nimmt Ihnen nie eine Gruppe weg.

## Wo der Editor ist

Der Editor ist ein Bereich neben dem Planbaum und zeigt jeweils eine Gruppe. Es gibt zwei Wege, ihn zu sehen:

- **Tab Hand placement**: derselbe Baum mit immer eingeschaltetem Bereich. Die von Hand zu platzierenden Gruppen stehen
  zuerst, der Baum hat keine Gruppierungsänderungen (die bleiben im Tab Plan). Der Tab zeigt eine Anzahl und nennt die
  Gruppe, auf die der Lauf wartet.
- **Tab Plan**: Haken bei **Placement** in der Werkzeugleiste schaltet den Bereich neben dem Baum ein. Der Bauteilpool
  rechts wandert hinter einen Umschalter, sodass Sie zurückkehren können. Die Wahl merkt sich das Fenster.

Beides braucht eine Board-Sitzung, live aus KiCad oder offline. Offline geht alles, was Sie anwenden, in die
Sitzungskopie des Boards, nie in Ihre Datei.

Der Baum hat zusätzliche Spalten: **Placement**, **Placed** (platziert von gesamt), **HARD** (Befunde der Gruppe) und
**Hand** (to do, in progress, done). Klicken Sie auf eine Gruppenzeile oder drücken Sie Eingabe, um sie zu öffnen. Ein
Klick auf eine Bauteilzeile wählt das Bauteil im Bereich aus. Jede Gruppe lässt sich öffnen, auch eine KI-Gruppe, sie ist
aber schreibgeschützt, bis Sie sie übernehmen.

## Die Gruppenansicht

Das Bild zoomt auf die Region der Gruppe. Ihre Bauteile sind in voller Farbe, alle anderen abgedunkelt und schreibgeschützt.
Zu sehen sind Umriss, Keepouts, der Platz (Slot) der Gruppe und die blassen Kästen anderer Gruppen. Dünne Linien verbinden
die Pads eines Netzes innerhalb der Gruppe, und je Netz führt ein Pfeil zum nächsten Pad außerhalb der Gruppe, beschriftet
mit diesem Bauteil. Versorgungs- und Massenetze sind eine Markierung auf dem Pad, keine Linien. Befunde, die Bauteile der
Gruppe berühren, werden wie im übrigen Fenster gezeichnet. Bauteile, die noch nicht auf dem Board sind, warten im
**Bauteilfach** unter dem Bild; ziehen Sie sie auf das Bild.

Das Seitenfeld zeigt die Punktzahl der Gruppe (HARD und SOFT, je Regel), die Änderung seit dem Öffnen, die Befunde (ein
Klick hebt hervor), das gewählte Bauteil (Referenz, Wert, Drehung, Seite, Netze, held, locked) sowie Notiz und Warnungen der
Planprüfung. Es werden nur Größen des Lints gezeigt.

## Bearbeiten, Entwurf und Apply

- Ziehen verschiebt; das Raster stellen Sie in der Leiste ein (Alt schaltet das Einrasten aus).
- R und Umschalt+R drehen die gewählten Bauteile um 90 Grad, das Feld Rotation nimmt jeden Winkel.
- Die Pfeiltasten schieben um einen Rasterschritt, mit Umschalt um zehn.
- Aufziehen eines Rahmens oder Umschalt+Klick fügt Bauteile hinzu; Ausrichten links, rechts, oben, unten oder an den
  Mitten, gleichmäßig verteilen sowie die Werkzeuge Row und Column.
- Ein Bauteil auf die andere Seite drehen Sie in KiCad; das Fenster erklärt es, wenn Sie F drücken.

Änderungen werden als **Entwurf** gehalten. Das Bild zeigt den Entwurf sofort, und eine stille Vorschau nach jeder Geste
zeigt neue Punktzahl und Befunde, ohne das Board zu berühren. Die Entwurfsleiste zählt die Änderungen („N changes not
applied“) und bietet **Preview**, **Apply**, **Undo**, **Redo** und **Discard** (Strg+Eingabe wendet an).

**Apply** sendet den ganzen Entwurf als eine Änderung: ein Rückgängig-Eintrag in KiCad live, ein Schreibvorgang in die
Kopie offline. Die Regel jeder Board-Änderung gilt: Würde die Zahl der HARD-Befunde steigen, wird nichts angewendet, und
die Leiste nennt die gestiegenen Befunde. Da der Entwurf als Ganzes angewendet wird, spielt es keine Rolle, wenn sich
Bauteile unterwegs kreuzen.

Drei weitere Schutzregeln: Nur Bauteile der geöffneten Gruppe bewegen sich; ein in KiCad gesperrtes Bauteil bewegt sich nie;
und hat sich das Board inzwischen geändert (eine Änderung in KiCad, ein Schritt des Laufs), wird Apply als veraltet
abgelehnt. Das Fenster liest dann das Board neu und bietet den Entwurf als Positionen auf dem neuen Board wieder an, mit
einer Liste der Änderungen, deren Bauteile sich bewegt haben. Verschobene Bauteile werden held, wie beim Verschieben in
KiCad. Bei wartendem Entwurf fragt das Öffnen einer anderen Gruppe oder das Verlassen des Tabs, ob angewendet, verworfen
oder geblieben werden soll.

<a id="where-can-it-go"></a>

## Where can it go?

Wählen Sie in der Gruppenansicht genau ein Bauteil und drücken Sie **Where can it go?**. Das Raster um das Bauteil wird
danach gefärbt, wie sich die Lint-Bewertung änderte, stünde das Bauteil dort. Es ist nur lesend: Nichts bewegt sich, und
die Karte ist keine Wahl. Ein Klick auf eine Zelle setzt das Bauteil in Ihrem Entwurf dorthin, und Apply prüft es wie
gewohnt.

- Kalte Farben (blau) sind besser als die jetzige Position, warme (orange) schlechter. Eine ungefüllte Zelle heißt keine
  Änderung. Die Legende zeigt die Skala und die SOFT-Änderung an den Enden.
- **Verified**-Zellen (kräftig, mit Rand) wurden mit dem vollen Lint bewertet. **Predicted**-Zellen (blass) sind schnelle
  Schätzungen. Der Tooltip sagt, welche es ist, mit der Änderung von HARD und SOFT.
- Eine **schraffierte** Zelle würde HARD erhöhen, Hand würde sie also ablehnen. Ein kleines Häkchen heißt, dass HARD
  sinken würde.
- **Copper not re-priced** listet Regeln, die Leiterbahnen lesen. Kupfer bewegt sich nicht mit dem Bauteil, daher lässt
  die Karte diese Regeln weg, statt zu raten.
- Ändern sich Platine oder Entwurf, verblasst die Karte und sagt es. **Refresh** erzeugt sie neu; sie läuft nie von
  selbst erneut.

## Hilfe von copperlint

Beide Schaltflächen wirken nur auf Anforderung, ohne KI-Aufruf, und legen ihr Ergebnis in den Entwurf, nicht auf das
Board.

- **Suggest** lässt den Placer nur auf diese Gruppe laufen und zeigt das Ergebnis als Geisterumrisse mit dem
  Punktunterschied. Übernehmen Sie alles oder klicken Sie die Geister einzeln an.
- **Tidy** beseitigt Überlappungen zwischen den Bauteilen der Gruppe mit den kleinsten Verschiebungen.
- **Stage beside the board** legt die Bauteile der Gruppe als Ausgangspunkt neben den Umriss.

Gesperrte Bauteile lassen sie in Ruhe, ebenso Ihre gehaltenen (held), außer Sie setzen den Haken bei **May move my held
parts**.

## Stattdessen in KiCad bearbeiten

**Edit in KiCad** wählt die Footprints der Gruppe in KiCad aus und zoomt darauf. Der Bereich zeigt die Gruppe weiter und
zeichnet bei jedem Neulesen neu, sodass Sie die Punktzahl sehen, während Sie dort Bauteile verschieben. Verschiebungen in
KiCad sind Ihre eigenen und werden nicht von der HARD-Regel geprüft; die Bauteile werden held. **Show the slot in KiCad**
zeichnet auf Anforderung den Platz der Gruppe auf die Overlay-Lage.

## Done

Drücken Sie **Done**, wenn die Gruppe fertig ist. Alle Bauteile müssen auf dem Board sein (bei *person, inside* innerhalb
des Gruppenbereichs) und die Gruppe darf keinen HARD-Befund haben. Bei HARD-Befunden können Sie **Done anyway** wählen: Die
Befunde bleiben im Bericht, und dem Lauf wird gesagt, dass die Gruppe damit fertig ist. Das ist Ihre Entscheidung, wie in
KiCad. Ein Entwurf muss zuvor angewendet oder verworfen werden. Done schreibt nur den Plan, nie das Board: Die Gruppe wird
als placed (bei *person, inside* als staged, bis der Lauf sie aufs Board einpasst) und als von Ihnen gemacht markiert, die
Bauteile werden held. **Reopen** macht das rückgängig.

**Let the AI place this group** gibt die Gruppe nach einer Rückfrage an die KI zurück. Ihre Sperren auf den Bauteilen
bleiben; geben Sie sie im Tab Controls frei, wenn die KI sie bewegen soll.

## Was der Lauf tut

Der Lauf macht mit den Gruppen weiter, die nicht von einer Hand-Gruppe abhängen, und wartet nur, wenn sein nächster Schritt
sie braucht: der Platzierungsschritt des Elternteils, oder wenn nichts anderes mehr übrig ist. Der Schritt einer
Hand-Gruppe braucht Sie; Assembler-Chat und Richtlinie können ihn nicht beantworten, auch Überspringen wird abgelehnt. Nur
Antworten aus dem Fenster zählen. Beim Warten nennen der Tab Hand placement und eine Meldung die noch offenen Gruppen.
Agenten können die Bauteile einer offenen Hand-Gruppe nicht bewegen.
