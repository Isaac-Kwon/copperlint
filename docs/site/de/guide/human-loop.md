---
translates: 6b9ed9cec591
---

# Wo eine Person eingreift

copperlint entscheidet vieles selbst: Es klassifiziert Nets und Kondensatoren, wählt Grenzwerte, führt den Placer aus und
lässt Agenten an der Platine arbeiten. Das Fenster bietet für jede dieser Entscheidungen eine Stelle, an der Sie sie sehen
und überstimmen können. Diese Seite listet diese Stellen auf. Jede schreibt Ihre Antwort mit Ihrem Namen und einem Grund
in die Plandatei (den Design Intent). Keine davon schreibt in Ihre Board-Datei: Platinenänderungen laufen über KiCad als
ein rückgängig machbarer Schritt oder landen bei Offline-Arbeit in einer separaten Kopie.

Die meisten Dialoge fragen nach **Your name**. Der Name wird mit der Antwort gespeichert, und das Fenster merkt ihn sich.

## Einen Fakt korrigieren

Im Tab Flow hat die erste Stufe (die Bauteilstufe) ein Feld **What copperlint classified**. Es listet auf, was copperlint
von der Platine gelesen hat, jeweils mit dem Grund für diese Lesart: die Art eines Nets, das Plane-Net einer
Masse-Domäne, ob ein Kondensator ein Entkoppel-, Bulk- oder anderer Kondensator ist, die Rolle eines Bauteils, sein Package
und seine Höhe. Ist eine Höhe unbekannt, sagt das Feld, woher ein bekannter Wert stammt.

**Override...** in einer Zeile öffnet einen Dialog mit dem Feld, dem neuen **Value**, **Why** und **Your name**;
**Save correction** schreibt ihn. Die Korrektur wird nach copperlints eigenem Durchlauf angewendet und erscheint im Bericht,
daher nutzen Regeln, die vom Fakt abhängen (Entkoppelnähe, Masseregeln), Ihren Wert. **Remove** nimmt eine Korrektur
zurück.

## Einen Vorschlag bearbeiten oder ablehnen

Vorschläge des Planners oder einer Skill stehen in der Plan-Prüfung (**Plan review and approval** in den Werkzeugen). Jede
Zeile hat:

- **Edit, then approve...**: einen Wert ändern (etwa 2.0 mm auf 1.5 mm) und **Approve my version** wählen. Ihre Version
  wird zu Ihrem eigenen freigegebenen Eintrag, und der Vorschlag ist als durch ihn ersetzt markiert.
- **Reject...**: einen Grund wählen (*It is wrong*, *Not on this board*, *Maybe later* oder Ihren eigenen Text) und eine
  optionale Notiz. Ein abgelehnter Eintrag hat keinen Einfluss auf die Regeln, und ein Agent kann denselben Eintrag nicht
  erneut vorschlagen, bis Sie **Un-reject** wählen. Abgelehnte Einträge haben einen eigenen Filter neben *Proposed*,
  *Approved*, *Approved by policy* und *All*.
- **I checked this**: markiert eine zitierte Seite oder ein Zitat als von Ihnen gelesen. Zitate, die niemand geprüft hat,
  stehen auf der Freigabeseite.

Eine Schaltfläche, um einen von einer Person freigegebenen Eintrag zurückzunehmen, gibt es noch nicht. Zum Ändern oder
Zurückziehen bearbeiten oder lehnen Sie ihn in dieser Prüfung ab.

## Freigaberichtlinie und Prioritäten

In derselben Prüfung legt **Approval policy...** fest, welche Arten von Einträgen ohne Sie freigegeben werden dürfen (oder
**Approve nothing automatically**). Faktkorrekturen, zugelassene HARD-Fälle und Prioritäten bleiben immer Ihnen
vorbehalten: Die Richtlinie kann sie nicht freigeben. Ein von der Richtlinie freigegebener Eintrag zeigt den Namen der
Richtlinie und hat **Revoke**, das ihn wieder zum Vorschlag macht.

**Rule priorities...** setzt P1, P2 oder P3 pro Regel oder schaltet eine Regel für diese Platine aus. In den SOFT-Kosten
wiegt P1 9, P2 wiegt 3 und P3 wiegt 1, und eine ausgeschaltete Regel läuft nicht.

## Vorschau vor dem Anwenden

Ein Placer-Lauf, ein Baugruppenschritt und eine Korrektur aus der Liste zeigen zuerst eine Vorschau. Sie wird als Geister
auf dem Platinenbild gezeichnet, mit einer Liste der Bauteile, die sich bewegen würden, ihren Abständen und der Änderung
des Scores. Dann:

- **Apply** setzt das Ergebnis als einen Schritt auf die Platine; **Ctrl+Z** in KiCad nimmt es zurück. Es ist deaktiviert,
  wenn die Vorschau HARD-Befunde hinzufügen würde.
- **Discard** verwirft die Vorschau.

Hat sich die Platine seit der Vorschau geändert, wird nichts angewendet, und Sie müssen erneut ausführen. Das Detail eines
Befunds hat **Preview this fix** für die Korrektur, die er auflistet.

## Das Bauteilmenü

Rechtsklick auf ein Bauteil im Platinenbild. Das Menü bietet **Lock**, **Keep ... near here**, **Keep ... at this rotation**,
**Keep ... on this side** und **Keep ... next to another part...**. Ein Halt (hold) ist alles oder nichts; diese Optionen
sagen, was Sie dazwischen meinen. Jede Wahl außer Lock schreibt sofort einen freigegebenen Eintrag unter Ihrem Namen, und
ein Toast nennt den Eintrag. Ein gesperrtes Bauteil bleibt gesperrt.

## Einen SOFT-Befund zurückstellen, einen HARD-Befund per Spezifikation erlauben

Öffnen Sie einen Befund im Tab Detail.

- **Waive...** (SOFT-Befunde): setzt den Grenzwert, den der Befund misst, auf den gemessenen Wert, nach außen gerundet, sodass
  der Befund verschwindet. Sie geben einen Grund und Ihren Namen an; der Eintrag wird unter Ihrem Namen freigegeben.
- **Allow by specification...** (HARD-Befunde von Regeln, die erlaubt werden können): Ein HARD-Befund wird nicht
  zurückgestellt, weil eine Zurückstellung nur sagen würde „ich akzeptiere das“. Eine Erlaubnis sagt, dass die
  Spezifikation den Fall legitim macht. Sie wählen eine **Basis**: *Fab process (cited)*, *Datasheet (cited)*,
  *Mechanical (a note)* oder *Engineering judgment (a note)*. Eine Basis mit Quelle braucht eine **Source** und ein
  **Quote from the source**; die anderen brauchen eine Notiz von mindestens 12 Zeichen. Sie wählen, worauf es sich
  **Applies to** bezieht (dieser Pin, dieses Bauteilpaar oder dieses Bauteil), können den nötigen Prozess und
  zusätzliche Kosten ergänzen und wählen dann **Check and show the entry** und **Confirm: allow this**. Der Dialog zeigt die
  HARD-Anzahl vorher und nachher. Der Befund wandert mit seiner Basis in die Liste *allowed* des Berichts; er wird nicht
  versteckt. Ein Agent kann eine Erlaubnis vorschlagen, aber nicht freigeben, und die Richtlinie ebenso wenig. Regeln ohne
  Erlaubnis (etwa ein zu kurzer Pad) sagen das.

**Why this limit** im Detail zeigt, welche Ebene den Grenzwert gesetzt hat (ein Intent-Eintrag, eine Platineneinstellung,
das Regelwerk, das Fertigungsprofil oder der Standardwert der Regel), seinen Wert sowie den Eintrag und die Zitate dahinter.

## Agenten-Commits, die auf Sie warten

Im Tab Agents lässt **I approve agent commits (this session)** jeden Agenten-Commit als wartende Karte warten: die
verschobenen Bauteile, die Änderung des Scores und die Notiz des Agenten. **Accept** behält ihn; **Reject and undo** nimmt
ihn zurück, mit einem optionalen Grund, der dem Agenten mitgeteilt wird. Die HARD-Regel gilt auch beim Akzeptieren.

**Agent limits** setzt pro Agent die Platinenschritte, die Sekunden seit dem ersten Schreiben, die Tool-Zeichen pro
Verbindung, die Schritte ohne HARD-Rückgang, die Commits in Folge ohne besseren Score und die Rollbacks in Folge. 0 bedeutet
kein Limit. Erreicht ein Agent ein Limit, nennt der Tab welches, und **Resume agents** hebt es auf.

## DRC-Einträge

Nach einem DRC-Lauf listet **DRC items** (auf der Freigabeseite) die importierten Einträge und die, die der Import verworfen
hat, etwa nicht verbundenes Rauschen auf einer ungerouteten Platine. Sie können einen Eintrag mit Grund **Exclude**n und
später **Take back**. Der Ausschluss wird neben dem Ablaufzustand gespeichert, nicht auf der Platine. Hat DRC in dieser
Sitzung nicht gelaufen oder vor der letzten Änderung, sagt die Liste das.

## Freigabe

Die Stufe nach der DRC-Prüfung öffnet die Seite **Sign-off**: den Zustands-Hash, die verbleibenden HARD-Befunde, die
teuersten SOFT-Befunde, manuelle Punkte zum Bestätigen (**Attest** mit *Pass*, *Fail* oder *Waived*), Zurückstellungen,
erlaubte HARD-Befunde mit ihren Folgen, nicht geprüfte Zitate, die verwendeten heuristischen Standardwerte und die in KiCad
erzeugten Dateien und Einträge. **Sign off this state** speichert Ihren Namen, die Uhrzeit und den Zustands-Hash. Die
Freigabe veraltet, wenn sich Platine oder Intent ändern.

## Warum haben Sie das verschoben? (Tab Log)

Verschieben Sie ein Bauteil in KiCad oder wenden Sie eine Handplatzierung an, und ein Befund darauf oder in der Nähe wird
schlechter, taucht auf oder kehrt zurück, listet der Tab **Action log** die Verschiebung unter **Moves that went against a
finding**. Jede Zeile hat einen Klick:

- **Rule wrong here**: schreibt bei einem SOFT-Befund eine Zurückstellung wie oben. Bei einem HARD-Befund wird nichts
  geschrieben; das Fenster öffnet den Erlaubnisdialog, wenn die Regel eine Erlaubnis zulässt.
- **Special case**: hält das verschobene Bauteil innerhalb von 5 mm von seiner jetzigen Position.
- **Later**: speichert die Antwort und ändert nichts.

Die Zeilen sind mit **guess** markiert: Verschiebung und Befund liegen nah beieinander, ihr Zusammenhang ist aber nicht
belegt. Eine Tabelle darüber zählt pro Regel, wie oft eine Verschiebung gegen sie lief. Alles bleibt auf diesem Rechner in
den Sitzungsdaten. Es wird an kein Modell gesendet und nicht exportiert.
