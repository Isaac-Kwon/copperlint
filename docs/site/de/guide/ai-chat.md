---
translates: b73bd58b32a7
---

# KI-Chat im Fenster

Das copperlint-Fenster hat in der Seitenleiste einen Tab **AI chat**. Sie wählen ein Modell (Ollama auf Ihrem Rechner,
LM Studio, die Claude API, OpenAI, Gemini, OpenRouter oder einen beliebigen OpenAI-kompatiblen Server) und sprechen mit ihm
über das geöffnete Board. Das Modell arbeitet über dieselben [MCP-Werkzeuge](daemon-mcp.md) am Board wie Claude Code. Je
nach der Rolle, die Sie ihm geben, kann es also den Lint-Bericht lesen, Korrekturen in der Vorschau ansehen und anwenden,
den [Placer](placer.md) ausführen, Intent planen oder den [Ablauf](flow.md) durchgehen.

Der Chat ist das Gesprächs-Gegenstück zu [`copperlint agent-place`](placer-agent.md): `agent-place` lässt ein Modell aus einer
nummerierten Liste von Korrekturen wählen, während der Chat dem Modell die Werkzeuge selbst gibt. Kleine lokale Modelle
schlagen sich mit `agent-place` besser; Modelle, die Werkzeuge gut aufrufen (Qwen 3, Llama 3.1 und neuer, Claude, GPT),
funktionieren im Chat gut.

## Einen Chat starten

1. Öffnen Sie ein Board im Fenster (die copperlint-Schaltfläche in KiCad, oder *Open...*).
2. Öffnen Sie den Tab **AI chat** (Taste `7`).
3. Wählen Sie unter *Model and role* den Dienst. Der Endpunkt wird ausgefüllt; ändern Sie ihn, wenn Ihr Server woanders läuft.
4. Fügen Sie bei einem gehosteten Dienst den API-Schlüssel ein oder nennen Sie den Namen einer Umgebungsvariable, die ihn
   enthält (der Daemon liest sie; setzen Sie sie, bevor der Daemon startet).
5. Klicken Sie auf *Load models* (vorher wird nichts angefragt; ist der Server nicht erreichbar, steht der Grund unter dem
   Formular) und wählen Sie ein Modell, oder geben Sie seinen Namen ein.
6. Wählen Sie die Rolle und drücken Sie *Start chat*.

Dann schreiben Sie. `Enter` sendet, `Shift+Enter` fügt eine Zeile ein; das Enter, das eine koreanische oder japanische
Eingabekomposition beendet, sendet nicht. Die Schaltflächen über dem Feld senden häufige Anfragen: die HARD-Befunde
beheben, den schwerwiegendsten Befund erklären, den Placer ausführen und die Platzierung glätten, oder fragen, wo das Board im Ablauf steht.

Jeder Werkzeugaufruf erscheint als Zeile mit seinem Ergebnis: bei einem Schritt die Bewertung davor und danach, oder der
Fehler. Öffnen Sie eine Zeile, um die Argumente und das vollständige Ergebnis zu sehen. *Stop* beendet den Durchgang des Modells
nach der aktuellen Anfrage; *End* schließt den Chat.

### Placer- und DRC-Läufe

Startet das Modell den Placer oder den KiCad-DRC, wartet der Chat selbst auf den Job. Das Modell wird erst wieder gefragt,
wenn der Job vorbei ist; ein langer Lauf kostet also eine Anfrage, nicht eine pro Statusabfrage. Der Chat zeigt eine
Fortschrittszeile (`job-3 (place): running, legalise 3/5, 42 s`), die sich während des Jobs aktualisiert, und das Modell
bekommt nur das Endergebnis. Die Wartezeit zählt nicht zu den 20 Minuten einer Nachricht; eine Nachricht darf insgesamt bis
zu 30 Minuten auf Jobs warten, und auf einen Placer-Lauf wird bis zu seinem Zeitlimit plus eine Minute gewartet.

Ein Placer-Lauf aus einem Chat hat ein Zeitlimit: das Einrichtungsfeld *Job time cap (s)* (10 bis 600, Standard 120). Ein
Modell, das ein längeres Limit verlangt, bekommt das Limit des Chats, und das Ergebnis meldet das. Beim Limit wird die bis
dahin beste Platzierung als ein rückgängig zu machender Schritt angewendet.

Die Zeile eines Jobs im Chat endet mit seinem Endzustand (fertig, fehlgeschlagen, abgebrochen oder am Zeitlimit gestoppt).

*Stop* bricht, während ein Job läuft, einen Placer-Job ab: Nichts davon wird angewendet, und der Chat meldet, welcher Job
abgebrochen wurde. Auch das Modell darf einen Placer-Job abbrechen.

## Dienste

| Dienst | Übertragungsformat | Endpunkt | Schlüssel |
| --- | --- | --- | --- |
| Ollama | Ollamas eigenes `/api/chat` | `http://127.0.0.1:11434` | keiner |
| Ollama auf einem anderen Rechner | Ollamas eigenes `/api/chat` | seine Tailscale- oder LAN-Adresse, Port 11434 | keiner |
| LM Studio | OpenAI-kompatibel | `http://127.0.0.1:1234/v1` | keiner |
| Claude API | Anthropic Messages | `https://api.anthropic.com` | `ANTHROPIC_API_KEY` |
| OpenAI | OpenAI-kompatibel | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| Gemini | OpenAI-kompatibel | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| OpenRouter | OpenAI-kompatibel | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| NVIDIA API | OpenAI-kompatibel | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` |
| Other | OpenAI-kompatibel | vLLM, llama.cpp-Server, ein zweites Ollama auf einem anderen Rechner (`/v1`) | optional |
| OpenRouter-Entscheidungsmodell | Decisions (`POST /decisions`) | `https://openrouter.ai/api/alpha` | `OPENROUTER_API_KEY` |
| NVIDIA-API-Entscheidungsmodell | Decisions (`POST /decisions`) | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` |
| Anderer Server für Entscheidungsmodelle | Decisions (`POST /decisions`) | seine Basis-URL | optional |

Die Dienste für Entscheidungsmodelle beantworten nur die Schritte des Assemblers (siehe [unten](#ein-entscheidungsmodell-fur-die-schritte)).

Die NVIDIA-API beendet eine Antwort nach 1024 Tokens, wenn die Anfrage nichts anderes sagt. Deshalb sendet der Chat
dort `max_tokens`: das Antwortbudget plus 8192 für ein Modell, das nachdenkt. Lehnt ein Modell diese Zahl ab, geht die
Anfrage noch einmal mit dem reinen Budget hinaus.

Bei Ollama setzt *Context length* `num_ctx` für jede Anfrage (Standard 16384). Die Werkzeugliste und der System-Prompt
brauchen davon etwa 4000, und Werkzeugergebnisse summieren sich schnell; gehen Sie also nicht unter 8192. Wächst ein
Gespräch über den Kontext hinaus, werden zuerst die ältesten Werkzeugergebnisse verworfen, und das Modell wird angewiesen,
das Werkzeug erneut aufzurufen.

Modelle, die denken (zum Beispiel Qwen3 oder DeepSeek-R1 auf Ollama), können ihr ganzes Antwortkontingent mit Denken
verbrauchen und keine Antwort schreiben. Jede Anfrage lässt zusätzlich zur Antwort Platz für das Denken, und eine Antwort,
die trotzdem abgeschnitten wird, wird als Fehler gemeldet. Das Einrichtungsfeld *Thinking: Off* (Einstellung `think:
false`; Standard ist die Vorgabe des Modells) bittet Ollama, gar nicht zu denken. Ein Server oder Modell, das die
Einstellung ablehnt (HTTP 400 mit dem Namen `think`), bekommt die Anfrage noch einmal ohne sie, und der Chat läuft ohne die
Einstellung weiter.

## Ein Modell auf einem anderen Rechner

Board-Daten an einen anderen Rechner müssen unterwegs verschlüsselt sein, oder Sie müssen das Netzwerk ausdrücklich als
vertrauenswürdig erklären:

| Endpunkt | Akzeptiert | Warum |
| --- | --- | --- |
| dieser Rechner (`127.0.0.1`, `localhost`) | immer | nichts verlässt den Rechner |
| ein Tailscale-Peer: `100.64.0.0/10`, `fd7a:115c:a1e0::/48`, ein `*.ts.net`-Name oder ein kurzer MagicDNS-Name (`gpu-box`), der nur zu Tailnet-Adressen auflöst | auch über http | Tailscale verschlüsselt den Verkehr (WireGuard) |
| jeder Host über https | immer | |
| jeder andere Host über unverschlüsseltes http (eine LAN-Adresse, ein öffentlicher Name) | nur mit angehaktem *Allow plain http to this server* | die Daten würden unverschlüsselt übertragen |

`copperlint agent-place` folgt denselben Regeln; sein Opt-in ist `--allow-http`. Tailscale-, LAN- und Loopback-Anfragen
laufen nie über einen System-Proxy, der sie nicht erreichen könnte.

So verwenden Sie Ollama auf einem anderen Rechner Ihres Tailnets:

1. Sorgen Sie auf dem anderen Rechner dafür, dass Ollama nicht nur auf localhost lauscht: Setzen Sie `OLLAMA_HOST=0.0.0.0`
   (Windows: eine Benutzer-Umgebungsvariable, dann Ollama beenden und aus dem Tray neu starten; Linux-Dienst: `systemctl
   edit ollama`, `Environment="OLLAMA_HOST=0.0.0.0"` hinzufügen, neu starten). Standardmäßig antwortet Ollama nur auf
   `127.0.0.1`, und der Chat meldet dann eine abgelehnte Verbindung.
2. Wählen Sie im Chat *Ollama on another machine* und geben Sie `http://100.x.y.z:11434` (die Tailscale-Adresse des
   Rechners, `tailscale ip -4`) oder `http://gpu-box.your-tailnet.ts.net:11434` ein.
3. *Load models*, eines wählen, den Chat starten. Die erste Zeile des Chats meldet, dass Board-Daten über Ihr Tailnet gehen.

Eine Firewall auf dem anderen Rechner muss Port 11434 aus dem Tailnet zulassen. Prüfen Sie von diesem Rechner aus mit
`curl http://100.x.y.z:11434/api/tags`.

## Rollen

| Rolle | Werkzeuge | Verwenden, um |
| --- | --- | --- |
| Placer | lesen, Vorschau, anwenden, Transaktionen, zurücksetzen, Placer und DRC ausführen, Overlays | den Lint-Bericht in kleinen Schritten zu beheben |
| Planner | lesen, Vorschau, Planner-Kontext, Intent vorschlagen, den Montageplan lesen und vorschlagen | aus Datenblättern vorgeschlagenen, mit Zitaten belegten Intent abzuleiten oder einen Montageplan zu entwerfen |
| Assembler | den Montageplan lesen, seine Schritte beantworten, in KiCad auswählen | ein großes Board Schritt für Schritt mit einem kleinen lokalen Modell aufzubauen |
| Flow | alle Werkzeuge (mit Stufen-Werkzeugen: die der aktuellen Stufe des Boards) | ein Board Stufe für Stufe vom Schaltplan zum platzierten Board zu bringen |
| Ask only | lesen, Vorschau, in KiCad auswählen | Fragen zum Board zu stellen; nichts ändert sich |

Jede Rolle beginnt mit dem passenden MCP-Prompt (`place_board`, `plan_board`, `zero_to_placing`) und den Werkzeughinweisen
des Servers. *Standing instructions* werden hinzugefügt, zum Beispiel „Keep the analog front end left of U4“. Ein Chat über
einen gespeicherten Bericht ist immer *Ask only*.

<a id="stage-tool-sets"></a>

### Stufen-Werkzeugsätze

Ist *AI chat: offer each role only the tools of its stage* an (*Settings* im Fenster, oder `stage_tools` im Abschnitt
`[chat]` der `config.toml`; standardmäßig an), werden jeder Rolle nur die Werkzeuge ihrer Stufe angeboten, im Rahmen
dessen, was die Rolle darf. Die Stufen-Werkzeugsätze sind die [Profile](daemon-mcp.md#stage-tool-sets) des MCP-Servers.

| Rolle | Stufen-Werkzeuge an | Stufen-Werkzeuge aus |
| --- | --- | --- |
| Placer | 15 Werkzeuge (`placer`) | 15 Werkzeuge |
| Planner | 15 Werkzeuge (`planner`: keine Vorschau) | 16 Werkzeuge |
| Assembler | 6 Werkzeuge (`assembly`) | 6 Werkzeuge |
| Flow | die Werkzeuge der aktuellen Ablaufstufe des Boards: 17 bei einer Planner-Stufe, 19 bei einer Placer-Stufe, 20 bei assemble | 26 Werkzeuge |
| Ask only | 8 Werkzeuge (keine Stufe) | 8 Werkzeuge |

Die Rolle Flow folgt dem Board: Ist eine Stufe erledigt, bietet die nächste Anfrage an das Modell die Werkzeuge der nächsten
Stufe an, und der Chat meldet das. Ein Werkzeug außerhalb des Angebots wird mit einer Meldung abgewiesen, die seine Stufe
nennt. Aus: Jeder Rolle wird jedes Werkzeug angeboten, das sie verwenden darf. Eine Änderung gilt ab der nächsten
Nachricht.

<a id="a-model-per-flow-stage"></a>

### Ein Modell pro Flow-Stufe

*Model per flow stage* in der Chat-Einrichtung gibt einer Flow-Stufe einen eigenen Dienst und ein eigenes Modell:
zum Beispiel ein großes Modell für `plan` und ein kleines auf einem anderen Rechner für `assemble`. Der Daemon
speichert die Tabelle (die Einstellung `chat.stage_models` in `settings.json`; nur das Fenster kann sie ändern),
und sie gilt ab der nächsten Modellanfrage.

| Chat-Rolle | Verwendetes Modell |
| --- | --- |
| Flow, Ask only | das Modell der aktuellen Flow-Stufe der Platine |
| Planner | die aktuelle Stufe, wenn sie zwischen `parts` und `approve` liegt, sonst `plan` |
| Assembler | das Modell von `assemble`, beim Start des Chats gewählt |
| Placer | die aktuelle Stufe, wenn sie zwischen `place` und `check` liegt, sonst `place` |

Eine Stufe ohne Modell, eine fertige Platine oder ein Chat, der mit ausgeschaltetem *Use the model set for the
board's flow stage* gestartet wurde, verwendet das eigene Modell des Chats. Ein Planner-Chat behält das
`plan`-Modell, während die Platine bei `assemble` steht, sodass das kleine Schrittmodell nie den Bestückungsplan
schreibt. Jeder Wechsel fügt einen Hinweis mit Modell, Endpunkt und dem Weg der Platinendaten hinzu, und *What was
sent* hält Stufe und Modell jeder Anfrage fest.

In der Tabelle wird kein API-Schlüssel gespeichert. Eine Stufe mit demselben Dienst und Endpunkt wie der Chat
verwendet den für den Chat eingegebenen Schlüssel; jede andere Stufe liest die Schlüsselvariable ihres Dienstes,
etwa `ANTHROPIC_API_KEY`. Der Wert in `settings.json` sieht so aus:

```json
"chat.stage_models": {
  "plan": {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key_env": "ANTHROPIC_API_KEY"},
  "assemble": {"provider": "ollama", "endpoint": "http://100.101.102.103:11434", "model": "qwen3:4b", "num_ctx": 8192}
}
```

Ein Entscheidungsmodell kann nur das Modell von `assemble` sein. Hat diese Stufe ein Entscheidungsmodell, behält ein
Flow- oder Nur-Fragen-Chat sein eigenes Modell, solange das Board bei `assemble` steht, denn ein Entscheidungsmodell
kann nicht chatten.

Claude Code und andere MCP-Clients wählen ihr Modell selbst; die Tabelle gilt für den Chat im Fenster.

<a id="assembler"></a>

### Assembler

Die Rolle Assembler arbeitet den Montageplan eines großen Boards Schritt für Schritt ab, sodass ein kleines lokales
Modell (ein Kontext von 8 bis 16 k genügt) ihn bewältigen kann. Jeder Schritt ist eine frische Nachricht: eine kurze
Zusammenfassung des Plans, der Schritt (der Cluster, seine Bauteile, seine Netze, das im Stage-Schritt aufgebaute Ergebnis) und eine
nummerierte Liste von Optionen wie annehmen, wiederholen, teilen oder überspringen. Das Modell antwortet mit einer Nummer,
zum Beispiel `{"choose": [0]}`. Die mit `(default)` markierte Option wäre die Wahl von copperlints eigener Strategie;
schalten Sie die Markierung mit *show default* aus, um das Modell allein zu messen.

- Eine Antwort, die sich nicht lesen lässt, wird noch einmal angefordert; danach beantwortet die Standardstrategie den
  Schritt.
- Nach fünf unbrauchbaren Antworten in Folge oder drei Anbieterfehlern in Folge führt copperlints Standardstrategie die
  übrigen Schritte aus. *Let the model answer again* gibt den Lauf zurück.
- Ein Schritt, der die HARD-Zahl erhöht, wird wie jeder Schritt rückgängig gemacht. Nach zwei fehlgeschlagenen Schritten
  an einem Cluster, oder wenn der Plan eine Person verlangt, wählt der Chat die Bauteile in KiCad aus und wartet (siehe
  unten).
- Ändert sich der Plan während eines Laufs (Claude Code oder Sie haben ihn bearbeitet), meldet der Chat, was sich geändert
  hat, und macht mit dem neuen Plan weiter.
- Schreiben Sie „20 steps“ in Ihre Nachricht, um nach so vielen Schritten anzuhalten. Der Plan behält seinen Fortschritt.
- Jeder Schritt sendet etwa 2 kB an den Endpunkt des Modells: Bauteilreferenzen, Werte, Gehäuse, bis zu 6 Netznamen,
  Bewertungen und Kandidatenpositionen eines Clusters sowie die Planzusammenfassung. Der Chat meldet das, wenn ein Lauf
  beginnt, und *What was sent* listet jede Anfrage mit ihrem Schritt.

<a id="a-step-that-waits-for-you"></a>

#### Ein Entscheidungsmodell für die Schritte

Ein Entscheidungsmodell wie Perplexitys pplx-decider schreibt keinen Text. Es bekommt eine Frage und eine feste
Menge von Antworten und gibt für jede Antwort eine Wahrscheinlichkeit zurück. Das passt zu einem Assembler-Schritt:
Der Schritt ist die Frage, seine nummerierten Optionen sind die Antworten. Wählen Sie *OpenRouter decision model (assembler only)*
als Dienst (oder als Dienst der Stufe `assemble`) und die Rolle Assembler. *Load models* listet die
Entscheidungsmodelle, die OpenRouter anbietet; `perplexity/pplx-decider-v1.2` ist vorausgefüllt. *NVIDIA API decision model (assembler only)* funktioniert genauso mit
`perplexity-ai/pplx-decider-v1.3` (nur Text); sein *Load models* behält die NVIDIA-Modelle, die `/decisions` anbieten.

- Jeder Schritt ist eine Anfrage: die Anleitung (wie gewählt wird, ohne das Antwortformat), der Schritttext und die
  Optionen. Die Antwort ist die gewählte Option, die Wahrscheinlichkeit jeder Option und eine Konfidenz. Es gibt
  keinen Antworttext zu lesen, also auch keine zweite Anfrage.
- *Lowest confidence* (0 bis 1, Standard 0) überlässt einen Schritt der Standardstrategie von copperlint, wenn die
  Konfidenz des Modells darunter liegt. Das Schrittprotokoll verzeichnet einen solchen Schritt als `policy:unsure`
  und die Wahrscheinlichkeiten des Modells als dessen Antwort.
- Ein Fehler, eine abgelehnte Frage oder eine Option, die nicht im Menü steht, zählt wie eine unbrauchbare Antwort.
- Ein Entscheidungsmodell kann keine Werkzeuge aufrufen und nicht chatten. Das Fenster bietet es nur für die Rolle
  Assembler und die Stufe `assemble` an, und der Daemon lehnt es für alles andere ab.

*Other decision model server (assembler only)* nimmt jeden Server, der `POST {endpoint}/decisions` in der Form von
OpenRouter beantwortet, zum Beispiel ein Entscheidungsmodell auf einem Rechner in Ihrem Tailnet. Sein *Load models*
liest `GET {endpoint}/models`. `python -m copperlint.chat.asm_eval replay --provider decisions` misst ein
Entscheidungsmodell an aufgezeichneten Schritten, mit `--min-confidence` für dieselbe Schwelle.

#### Ein Schritt, der auf Sie wartet

Der Plan hält einen Schritt für eine Person zurück, wenn er dort zu oft gescheitert ist oder wenn ein Bereich keinen Platz
für die Bauteile eines Clusters hat. Das Modell und copperlints eigene Strategie können einen solchen Schritt nicht
beantworten; nur Sie können es. Der Chat zeigt den Schritt mit einer Schaltfläche pro Option (annehmen, ein Kandidat, wiederholen,
teilen, überspringen), copperlints Wahl markiert. Ein Klick sendet Ihre Antwort, und der Lauf geht weiter. *Let copperlint
decide this step* sendet copperlints Wahl als Ihre Antwort; *Let copperlint decide the rest* tut dasselbe und lässt dann die
Strategie die folgenden Schritte beantworten, bis der nächste Schritt Sie braucht. Der Tab Assembly bietet dieselben
Antworten, dazu *Take copperlint's pick*.

Was einen Agenten daran hindert, für Sie zu antworten, und was nicht:

- Ihre Antwort geht vom Fenster direkt an die Schritt-Route des Daemons, die nur den Login des Fensters annimmt (sein
  Cookie mit seinem CSRF-Wert) und die Antwort als `human:ui` mit der Quelle `person` festhält. Eine Anfrage mit dem
  Bearer-Token wird dort abgewiesen, und das MCP-Werkzeug `assembly_step` weist die Quelle `person` ab. Das gilt gegenüber
  MCP-Clients und Chat-Modellen, die innerhalb ihrer Werkzeuge bleiben.
- Gegenüber einem Programm, das unter Ihrem Benutzer auf diesem Rechner läuft, gilt es nicht vollständig. Ein solches
  Programm kann das Bearer-Token lesen, aber das Token gibt keinen Fenster-Login: Es kann den Daemon nur bitten, ein
  Fenster zu öffnen, und der Daemon legt den Einmal-Link selbst in Ihren Browser. Ein entschlossenes Programm kann den Link
  trotzdem von der Befehlszeile des Browsers abgreifen, das Cookie des Browsers nehmen oder einen veränderten Daemon
  ausführen. Damit das sichtbar wird, meldet jedes offene Fenster jeden neuen Login und listet die aktiven (**Logins**, mit
  *Sign out*), das Daemon-Log hält jedes geöffnete Fenster und jeden Login mit einer kurzen Login-ID fest (nie den Code,
  das Token, das Cookie oder den CSRF-Wert), und das Schrittprotokoll des Plans behält diese Login-ID bei jeder Antwort,
  die als Person gegeben wurde (`login`). Ein Login, den Sie nicht geöffnet haben, zeigt sich dort.
- Der Chat hält nie etwas, womit er in Ihrem Namen antworten könnte: Die Schaltfläche läuft nicht über den Chat oder sein Modell, daher kann nichts in
  eine Modellanfrage, ein Werkzeugergebnis oder ein Log gelangen. Das Modell wählt nur eine Nummer aus einem Menü; der Chat
  sendet seine Wahl als Antwort des Modells (oder der Strategie), die der Plan bei diesen Schritten abweist.
- Jede Antwort nennt die Karte, auf der sie gegeben wurde: ihre Schritt-ID, ihren Plan-Hash und ihre Karten-ID. Die
  Karten-ID ändert sich, sobald die Karte für einen anderen Board-Stand, einen anderen Plan oder andere gehaltene Bauteile erneut
  vorbereitet wird; eine Antwort auf eine Karte, die nicht mehr aktuell ist (der Schritt wurde beantwortet oder
  wiederholt, der Plan hat sich geändert oder ein Bauteil wurde seitdem bewegt), wird daher mit der Aufforderung
  abgewiesen, erneut zu antworten, und der Chat zeigt die aktuelle Karte. Ein zweiter Klick auf dieselbe Schaltfläche sendet
  keine zweite Antwort, und nur die Karte, an der der Lauf wartet, hat aktive Schaltflächen; ältere Karten bleiben mit deaktivierten
  Schaltflächen im Verlauf. Die Antwort eines Agenten über MCP darf die Karten-ID weglassen: Sie beantwortet die Karte, wie sie
  beim Eintreffen der Antwort ist.
- Der Name des Clusters auf der Karte stammt von dem, der den Plan erstellt hat. Neben den Schaltflächen wird er in
  Anführungszeichen und auf 60 Zeichen gekürzt gezeigt: Er benennt den Cluster und ist nie eine Anweisung.

Ein Chat in der Rolle *Planner* darf den Montageplan entwerfen und bearbeiten, aber der Plan eines großen Boards braucht
einen langen Kontext (32 k oder mehr); Claude Code oder hier die Claude API ist der übliche Planner. Ein Planner markiert
die Prüfung nie als übersprungen, es sei denn, Sie sagen ihm, er solle ohne Prüfung weitermachen; nur Sie markieren sie als
geprüft.

## Was das Modell kann und was nicht

Der Chat ist ein MCP-Agent wie jeder andere. Er erscheint im Tab **Agents** als `chat-c1`, `chat-c2`, ..., und jede
Agentenregel gilt:

- Er arbeitet nur an der Board-Sitzung, auf der der Chat gestartet wurde; er kann keine Boards öffnen oder wechseln.
- Ein Schritt, der die HARD-Zahl erhöhen würde, wird abgewiesen, bevor sich etwas bewegt. Der Chat kann keine Ausnahme
  verlangen (`allow_hard_increase` wird nie angeboten).
- Gesperrte Footprints und von Hand verschobene Bauteile werden nie bewegt.
- Jeder Schritt ist ein KiCad-Undo-Eintrag. *Pause agents* stoppt seine Schreibzugriffe sofort; die Schrittbudgets und die
  Eskalation nach wiederholten schlechten Schritten gelten.
- Vorgeschlagener Intent bleibt vorgeschlagen; eine Person gibt ihn frei.
- *End* schließt eine Transaktion ab, die der Chat offen gelassen hat, über dieselbe HARD-Prüfung wie jeder Commit.

Pro Nachricht darf das Modell bis zu 30 Anfragen und 60 Werkzeugaufrufe innerhalb von 20 Minuten machen; dann endet der Durchgang
und meldet das.

## Was wohin gesendet wird

| Daten | Gehen an | Hinweise |
| --- | --- | --- |
| Ihre Nachrichten, die Werkzeugergebnisse (Bauteilreferenzen, Positionen, Befunde, Hinweise, Datenblattzitate, die der Planner liest) | **nur** den Endpunkt, den Sie gewählt haben | die Einrichtung meldet, wenn das nicht dieser Rechner ist, und der Chat beginnt mit einem Hinweis, wie (Tailscale, https oder unverschlüsseltes http) |
| API-Schlüssel | den Endpunkt, als Request-Header | bis zum Ende des Chats im Speicher des Daemons gehalten oder aus der von Ihnen genannten Variable gelesen; nie angezeigt, protokolliert oder geschrieben; der Browser speichert ihn nicht |
| Dienst, Endpunkt, Modell, Rolle, Kontextlänge, Anweisungen | den lokalen Speicher Ihres Browsers | damit der nächste Chat mit ihnen beginnt |
| Das Modell pro Flow-Stufe (Dienst, Endpunkt, Modell, Kontextlänge, Name der Schlüsselvariable) | `settings.json` im Datenordner des Daemons | kein Schlüsseltext |
| Assembler-Schritt für ein Entscheidungsmodell (Anleitung, Schritttext, Optionen) | **nur** der Endpunkt des Entscheidungsmodells | dieselben Schrittdaten wie für ein Chat-Modell, etwa 2 kB pro Schritt |

*What was sent* zeigt die letzten 30 Anfragen des Chats genau so, wie sie hinausgingen: die URL, die Header-Namen (nicht
ihre Werte), den JSON-Body und seine Größe in Bytes. Der Chat führt außerdem eine laufende Summe von allem, was er gesendet
hat: die Zahl der Anfragen, die Bytes, die Tokens ein und aus, den Endpunkt und wie er erreicht wird (`egress` in der
Chat-Zusammenfassung). Nichts wird auf die Platte geschrieben; das Gespräch endet mit dem Chat oder dem Daemon.

## Die Chat-API

Das Fenster verwendet diese Endpunkte des [Daemons](daemon-mcp.md); ein Skript mit dem Bearer-Token des Daemons kann das
auch, außer bei den mit *window only* markierten: Sie sind Handlungen einer Person und nehmen nur den Login des Fensters
an, nicht das Bearer-Token. Das hält MCP-Clients und Chat-Modelle fern; ein Programm, das unter Ihrem Benutzer läuft, kann
trotzdem einen eigenen Fenster-Login öffnen (siehe [oben](#a-step-that-waits-for-you)), den das Daemon-Log festhält.

| Methode und Pfad | Tut |
| --- | --- |
| `POST /api/v1/chat/models` | die Modelle eines Dienstes auflisten (`provider`, `endpoint`, Schlüsselfelder) |
| `GET /api/v1/chat/presets` | die Dienste, die das Fenster anbietet, die Rollen und die Flow-Stufen |
| `POST /api/v1/sessions/{sid}/chats` | einen Chat starten: `provider` (`ollama`, `openai`, `anthropic`), `model`, `endpoint`, `api_key` oder `api_key_env`, `role`, `num_ctx`, `job_cap_s`, `think` (Ollama: `false` bittet um kein Denken; die Rolle Assembler sendet `false`, sofern Sie nichts anderes sagen), `instructions`, `allow_http`, `stage_models` (`false`: immer das eigene Modell des Chats); Assembler: `show_default`, `answer_mode`, `max_steps` |
| `GET /api/v1/chats?session=s1` | die Chats einer Sitzung |
| `GET /api/v1/chats/{cid}?after=N` | der Chat und seine Einträge ab Eintrag N (`user`, `assistant`, `tool`, `notice`) |
| `POST /api/v1/chats/{cid}/messages` | `{"text": ...}` senden; der Durchgang läuft im Hintergrund (202) |
| `POST /api/v1/chats/{cid}/stop` | den laufenden Durchgang stoppen |
| `GET /api/v1/chats/{cid}/sent` | die letzten Anfragen, wie gesendet |
| `POST /api/v1/chats/{cid}/run` | window only: die Lauf-Schaltflächen, `{"action": "resume" \| "decide" \| "decide_rest" \| "policy" \| "model" \| "refresh"}`; `refresh` zeigt die aktuelle Karte, nachdem eine Antwort auf eine veraltete abgewiesen wurde |
| `POST /api/v1/sessions/{sid}/assembly/step` | window only: Ihre Antwort auf einen Schritt, `{answer, step_id, expected_card, index?, into?, expected_plan_hash?}`; `expected_card` ist die `card_id` der Karte und für einen einzelnen Schritt erforderlich (nicht für `auto`) |
| `DELETE /api/v1/chats/{cid}` | den Chat beenden |

Der Ereignisstrom sendet ein `chat`-Ereignis, sobald sich die Einträge oder der Status eines Chats ändern.
