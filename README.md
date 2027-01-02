![Lizenz MIT](https://img.shields.io/badge/Lizenz-MIT-green)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB)
![Android 8.0+](https://img.shields.io/badge/Android-8.0%2B-3DDC84)
![Version 1.0.0](https://img.shields.io/badge/Version-1.0.0-blue)
![API ohne Schlüssel](https://img.shields.io/badge/Quellen-20%20offene-lightgrey)

# Lagewarn — Frühwarnsystem mit Warnskala 0–4

**Offene Quellen bündeln, zu einer Skala verdichten, aufs Handy pushen, bevor es zu spät ist.**

Lagewarn ist ein schlanker, selbst gehosteter Krisenmonitor: ein Python-Dienst ohne
Abhängigkeiten außer der Standardbibliothek, eine Webseite, eine kleine Android-App.
Er holt **20 offene Quellen** (Behörden, Netz-, Natur- und Marktsignale), rechnet sie auf
**vier Bereiche** und eine **Gesamtwarnstufe von 0 (ruhig) bis 4 (kritisch)**, zeigt
jede Einschätzung mit Begründung und Quellenlink und schickt Änderungen **in Sekunden**
per Server-Sent-Events aufs Handy — inklusive Alarm, wenn die Verbindung selbst abreißt.

![Lagewarn Webseite](docs/screenshot.png)

**Deutsch** · [English](README_EN.md)

Version 1.4: signierte APK, Perzentil-Kalibrierung, Umkreis Hamburg, Rückblick,
Offline-Bericht, lokales Protokoll in der App, Rate-Limits, Flugdaten über adsb.lol,
GDELT je URL entdoppelt.

---

## Was Lagewarn ist — und was nicht

Lagewarn ist **kein Vorhersagemodell** und verspricht keine Angriffe. Es ist ein
**Lagebild mit Skala**: es misst, wie stark die öffentlich zugänglichen Signale in
Cyber, Netz, Natur und Militär/Weltlage von ihrem eigenen Normalzustand abweichen,
und wie schnell sie sich ändern. Erfahrungsgemäß bringt das **Minuten bis Stunden**
Vorlauf bei Infrastruktur- und Marktereignissen, manchmal **12–72 Stunden** bei
aufziehenden Lagen.

Ehrlich benannte Grenzen:
- Ohne Netz, ohne Strom, ohne Server ist auch die App still — **dafür** hat sie den
  Stiller-Alarm: antwortet der Server nicht mehr, schlägt das Handy von sich aus an
  („Warnkette unterbrochen").
- Behördenquellen (BSI, CERT-EU, CISA) hinken Tage hinterher; schnelle Signale kommen
  aus Netzdaten, GDELT, Märkten und eigenen Sonden.
- Laborquellen (Kennzeichen `LABOR`) werden angezeigt, lösen aber **nie** allein einen Alarm aus.
- Der „Pizza-Index" ist als Platzhalter geführt: es gibt keine freie, belastbare
  maschinenlesbare Quelle (Google-Maps-Lieferzeiten lassen sich nicht sauber abfragen).
  Lieber ehrlich ein Loch als eine erfundene Zahl.

---

## Funktionen

| Bereich | Was Lagewarn macht |
|---|---|
| **Warnskala 0–4** | Ruhig · Beobachten · Erhöht (Alarm) · Hoch · Kritisch, für vier Bereiche und gesamt |
| **23 Quellen** | Amtliches, Netzlage, Natur, Militär/Weltlage, eigene Dienste, Laborquellen |
| **Fusion** | Mehrere schwache Signale zusammen können eine Stufe ergeben (Log-Odds-Summe) |
| **Tempo** | Anstieg der letzten Läufe wird mitgeführt — schnelle Sprünge zählen mehr als langsames Klettern |
| **Hysterese** | Anhebung nach 2 gleichen Messungen, ab Stufe 2 sofort; Senkung nach 3 |
| **Nachlauf** | War die Gesamtstufe ≥ 2, bleibt sie 12 Stunden mindestens bei 1 — der Zustand überdauert die erste Nachrichtenwelle |
| **Veraltet statt blind** | Fällt eine Quelle kurz aus, zeigt die Seite den letzten guten Wert mit Altersangabe (Stufe aus); blind erst nach 3 Stunden |
| **Quellen-Scorecard** | Rückblick: je Quellen-Auslösung die höchste Stufe der nächsten 12 h |
| **Wochenrückschau** | Minuten je Stufe, Alarme und Fehlalarme pro Tag, Top-Quellen |
| **Alarm-Dossier** | `/dossier?ts=…`: Meldung, Begründung und aktuelle Schlagzeilen als eigene Seite |
| **Netz-Wächter (App)** | Prüft bei Serverstille, ob das Internet erreichbar ist — Anschluss oder Server |
| **Server-Adresse im App-Menü** | Langes Drücken → Einstellungen → eigene Instanz oder zweites Gerät |
| **Baseline je Wochentag × Stunde** | Median derselben Stunde am selben Wochentag (21 Tage) — kein Fehlalarm, weil Sonntag ist |
| **Cache je Quelle** | Schnelle Quellen alle 60 s, langsame stundenweise — der Dienst läuft im Minutentakt |
| **SSE-Push** | `/api/stream`: jede Änderung in unter 2 s, Herzschlag alle 15 s |
| **Alarm-Mail** | Ab Stufe 2 an eine Adresse, plus Meldung, wenn eine Quelle über eine Stunde blind ist |
| **Karte** | Erdbeben (USGS), GDELT-Konflikte, Flugzeuge (OpenSky) auf OpenStreetMap |
| **Verlauf** | 90 Tage Historie, 30-Tage-Diagramm |
| **Fehlalarm-Meldung** | „War nichts" wird protokolliert und auf der Seite als Quote gezeigt |
| **Android-App** | Vordergrunddienst mit SSE, Wiederholton bis „Bestätigt", Nachtruhe 23–7, Widget, lokales Protokoll (langes Drücken) |
| **Perzentil-Kalibrierung** | Ab 120 Messwerten zählt zusätzlich der Rang in der eigenen 30-Tage-Historie (≥90. Perzentil → 1, ≥97 → 2, ≥99,5 → 3) |
| **Umkreis Hamburg** | NINA/DWD werden über die warneden Orte auf ca. 200 km um Hamburg gefiltert statt bundesweit |
| **Rückblick** | Alle Alarme der letzten 30 Tage mit Begründung, Fehlalarmzahl |
| **Offline-Bericht** | `/lagewarn/bericht`: eine einzige HTML-Datei mit Skala, Bereichen, Quellen — druckbar, ohne Netz |

---

## Die Warnskala im Detail

**Stufen:** `0 Ruhig` · `1 Beobachten` · `2 Erhöht (Alarm)` · `3 Hoch` · `4 Kritisch`

**Faktor → Stufe.** Die meisten Quellen werden als Faktor gegen ihren eigenen Median bewertet:

| Faktor | Stufe |
|---|---|
| < 1,5 | 0 ruhig |
| ≥ 1,5 | 1 beobachten |
| ≥ 2,5 | 2 erhöht |
| ≥ 4,0 | 3 hoch |

Wo Physik harte Grenzen setzt, gilt ein absoluter Maßstab: Ortsdosisleistung
über 0,5 µSv/h → 1, über 3 → 2. USGS-Erdbeben ab M6 → 2, ab M7 → 3. Telegram:
ab 6 Krisenstichwörtern in einer Stunde → 1, ab 12 → 2. Nachrichten: ab 6 Krisenschlagzeilen in 6 h → 1, ab 12 → 2, ab 20 → 3. Truth Social: ab 2 Treffern in 6 h → 1, ab 4 → 2.

**Fusion (Log-Odds).** Jede Quelle trägt je Stufe Gewicht zur Gruppe bei
(0 → 0; 1 → 0,35; 2 → 0,95; 3 → 1,70; 4 → 2,60). Summe ≥ 1,25 hebt die Gruppe
mindestens auf 2, ≥ 2,5 auf 3, ≥ 4,0 auf 4. So erkennt die Skala Muster, die keine
Einzelquelle auslöst: Flugverkehr fällt, IODA meldet Ausfälle, Telegram-Kanäle schlagen aus.

**Hysterese.** Ein Sprung auf Stufe 2 wird sofort bestätigt (kein Warten). Stufe 1
braucht zwei gleiche Messungen; gesenkt wird erst nach drei gleichen Messungen.
Damit flackert die Skala nicht.

**Basis.** Pro Quelle wird ausschließlich der Median derselben **Tagesstunde** aus bis zu
21 Tagen gebildet (mindestens 6 Werte, davon mindestens einer von einem früheren Tag).
Wochentag zählt nicht — sonst gäbe es eine Woche lang keinen Bezug. Fehlt die Stunde,
gilt „Bezug lernt noch" und die Quelle bleibt auf 0: lieber schweigen, als mit einem
Tagesmedian (Nacht und Tag gemischt) den normalen Tagesanstieg zum Alarm zu machen.

**Perzentil-Kalibrierung.** Zusätzlich zum Faktor zählt ab 120 gespeicherten Werten der
Rang in der eigenen 30-Tage-Verteilung: ab dem 90. Perzentil Stufe 1, ab 97. Stufe 2,
ab 99,5. Stufe 3. Damit stellen sich die Schwellen nach einigen Wochen selbst ein,
statt an eingetippten Zahlen zu hängen.

---

## Die Quellen (23)

| # | Quelle | Bereich | Größe | Was sie sagt |
|---|---|---|---|---|
| 1 | BSI CERT-Bund WID (RSS) | Cyber | neue Advisories/24 h, davon kritisch | amtliche Schwachstellenlage Deutschland |
| 2 | CERT-EU Advisories (RSS) | Cyber | Advisories/72 h | EU-Lage |
| 3 | CISA KEV (JSON) | Cyber | Neuaufnahmen/7 Tage | nachweislich ausgenutzte Lücken |
| 4 | GitHub Status (JSON) | Cyber | Betriebszustand | Ausfall des für Angriffe wichtigen Ökosystems |
| 5 | GitHub PoC-Repos (`LABOR`) | Cyber | neue Repos mit CVE-Bezug/24 h | Exploit-Reife, Vorlauf |
| 6 | EPSS (FIRST, JSON) | Cyber | CVEs mit ≥ 90 % Ausnutzungswahrscheinlichkeit | Prognose, die KEV erst später bestätigt |
| 7 | NINA MOWAS (BBK, JSON) | Natur | aktive Warnungen, gefiltert auf Umkreis Hamburg | amtliche Bevölkerungs-Warnungen |
| 8 | NINA DWD (JSON) | Natur | Wetterwarnungen, gefiltert auf Umkreis Hamburg | Wetter in Bayern erzeugt hier keine Stufe |
| 9 | USGS significant earthquakes | Natur | Tagesmaximum der Magnitude | Großbeben |
| 10 | BfS Ortsdosisleistung (WFS) | Natur | Median/Maximum µg/h, 1.560 Messstellen | radiologische Lage — Vorlauf vor jeder Meldung |
| 11 | Wikipedia-Aufrufe (de) | Natur | Aufrufe 8 Krisenartikel vs. Vorwoche | Bevölkerungsreaktion, 10–60 min vor Medien |
| 12 | GDELT 15-Minuten-Export | Militär | Material-Conflict-Ereignisse, je URL entdoppelt, Landesspitze auf 25 % gedeckelt | Weltereignisse nahezu live |
| 13 | OpenSky (`LABOR`) | Militär | Flugzeuge über DE, Positionsprobe | Luftraumdichte, -sperrung fällt auf |
| 14 | Pizza-Index (`LABOR`) | Militär | – (keine Quelle) | Platzhalter, ehrlich dokumentiert |
| 15 | Märkte Öl/Gold/VIX (Yahoo) | Militär | Tagesveränderung | Risikoeinpreisung, Stunden bis Tage Vorlauf |
| 16 | Polymarket (Gamma-API) | Militär | Summe Ja-Wahrscheinlichkeiten Eskalationsmärkte | aggregierte Prognose |
| 17 | Eigene Dienste + Fremdziele + DNS | Netz | Erreichbarkeit, DNS | „nur mein Anschluss" vs. „Netz weg" |
| 18 | Telegram-Krisenkanäle (`LABOR`) | Militär | Beiträge/60 min, Krisenstichwort (Ukraine- und Nahost-Kanäle) | soziales Frühwarnsignal (Vorlauf) |
| 21 | Nachrichten-Schlagzeilen (RSS) | Militär | Schlagzeilen mit Krisenstichwort in 6 h (Tagesschau, BBC, Sky, Bild) | redaktionell geprüft, langsamer als Telegram |
| 22 | Truth Social (Archiv trumpstruth.org, `LABOR`) | Militär | Trumps Beiträge/6 h, mit Krisenstichwort | Direktaussagen des US-Präsidenten, hoher Rauschanteil |
| 23 | Pegel Elbe (`LABOR`) | Natur | Elbe-Pegel Hamburg (St. Pauli, Harburg), 7-Tage-Rang | lokaler Hochwasser-Blick |
| 19 | IODA (Georgia Tech) | Netz | Ausfallereignisse/Stunde | weltweite Störungen aus BGP/Ping |
| 20 | Cloudflare Radar (Token) | Netz | bestätigte Verkehrsanomalien/24 h | weltweite Ausfallmuster |

Alle Quellen werden **mit Begründungstext, Messwert, Stufe und Link** gespeichert und
in der Webseite/App einzeln aufklappbar angezeigt.

---

## App herunterladen

- **Direkt:** [`lagewarn-debug.apk`](https://github.com/PawelKowalsky/lagewarn/releases/latest/download/lagewarn-1.4.apk)
  (im Zweifel unter *Releases* → neueste Version → Assets)
- Oder aus dem Repo: [`docs/lagewarn-1.4.apk`](docs/lagewarn-1.4.apk)
- Release-Seite: <https://github.com/PawelKowalsky/lagewarn/releases/latest>
- Installieren: Einstellungen → *Unbekannte Quellen zulassen* → APK öffnen.
- Benötigt Android 8.0+ (API 26). Debug-Signatur, keine Play-Dienste, keine Google-Abhängigkeiten.
- Erlaubnisse: Internet, Benachrichtigungen, Vordergrunddienst, Benachrichtigung beim Gerätestart.
- Die App zeigt dieselbe Seite in einem WebView und hält parallel eine SSE-Verbindung:
  - Änderung der Stufe → sofortige Meldung (kein 60-Sekunden-Raster),
  - Stufe ≥ 2 → Alarmton und Vibration alle 15 s, bis du **Bestätigt** tippst,
  - keine Antwort des Servers → „Warnkette unterbrochen" ohne Vorwarnung,
  - 23–7 Uhr bleibt Stufe 1 still, ab Stufe 2 klingelt es,
  - Homescreen-Widget mit Stufe und Farbe.

Die App spricht mit `https://v53970.1blu.de/lagewarn` (Instanz des Autors).
Für einen eigenen Betrieb: Adresse in `AlarmService.java` (`HAUS`) anpassen und neu bauen.

---

## Selbst betreiben

Voraussetzungen: Linux, Python ≥ 3.10 (nur Standardbibliothek), SQLite, systemd;
optional Caddy/nginx für HTTPS.

```bash
sudo mkdir -p /opt/lagewarn && cd /opt/lagewarn
# sammler.py, server.py, eigene.txt, web/index.html hierher kopieren
sudo cp systemd/lagewarn.service systemd/lagewarn-sammler.service \
        systemd/lagewarn-sammler.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now lagewarn.service lagewarn-sammler.timer
sudo systemctl start lagewarn-sammler.service     # erste Messung
```

Danach läuft:
- `http://127.0.0.1:8777/lagewarn/` — Webseite und API
- ein Systemd-Timer **jede Minute**: `sammler.py` holt schnelle Quellen, langsame aus dem Cache

Reverse-Proxy (Caddy-Beispiel):

```
handle /lagewarn* {
    reverse_proxy 127.0.0.1:8777
}
```

### Umgebungsvariablen

| Variable | Bedeutung |
|---|---|
| `LAGEWARN_MAIL=1` | Alarm- und Blindmeldungen per Mail (nur die Hauptinstanz) |
| `LAGEWARN_MAIL_AN` | Empfänger für Alarme |
| `LAGEWARN_MAILSENDEN` | Pfad zu einem Mail-Skript, das `--betreff` und Text auf stdin versteht |
| `LAGEWARN_PORT` | HTTP-Port (Standard 8777) |
| `LAGEWARN_CF_TOKEN` | Datei mit Cloudflare-API-Token (Radar-Quelle) |
| `LAGEWARN_GITHUB_CRED` | Datei mit `https://user:token@github.com` (GitHub-Suche) |

Fehlen Token-Dateien, erscheinen die betroffenen Quellen als „ohne Token" und werden
nicht als Ausfall gewertet.

### Eigene Dienste einchecken

`eigene.txt` — eine URL pro Zeile. Dazu prüft Lagewarn immer google.com, cloudflare.com
und heise.de als Fremdziele sowie die DNS-Auflösung von vier Hosts. Das trennt
„mein Anschluss ist weg" von „das Netz ist weg".

---

## Datenschutz

- Keine Konten, kein Tracking, keine Cookies, keine Schrift von Dritten außer
  OpenStreetMap-Kacheln (nur im Kartenblatt) und Leaflet (CDN).
- Der Server protokolliert keine Zugriffe (`log_message` ist stumm); gespeichert werden
  nur Messwerte, die eigenständige Auswertung und deine Fehlalarm-Klicks.
- Alle Quellen sind öffentlich zugänglich; es werden keine personenbezogenen Daten verarbeitet.
- Die App sendet nur Anfragen an den in `AlarmService.java` eingetragenen Server.

## Mitwirkung

Issues und Pull Requests willkommen. Neue Quellen brauchen: eine öffentliche,
kostenlose Schnittstelle ohne Schlüssel (oder optional mit Schlüssel), eine
eindeutige Größe, eine Begründung für die Skala — und Test gegen Normalbetrieb.

## Lizenz

MIT — siehe [LICENSE](LICENSE). Die Quelldaten gehören ihren Anbietern; deren
Nutzungsbedingungen gelten weiter. Entwickelt mit [Hermes Agent](https://hermes-agent.nousresearch.com).

---

## English summary

**Lagewarn** is a small self-hosted crisis-monitoring stack: a dependency-free Python
collector that evaluates 20 open sources (BSI, CERT-EU, CISA KEV, EPSS, NINA/DWD,
USGS, BfS, Wikipedia, GDELT, OpenSky, markets, Polymarket, grid frequency, IODA,
Cloudflare Radar, plus own reachability probes) into a four-domain, five-level alert
scale per weekday/hour baseline, with log-odds fusion, tempo tracking, hysteresis,
blind-source detection and e-mail alerts. A small SSE push endpoint and an Android 8+
app (no Google services) deliver changes in seconds, repeat the alarm until
acknowledged, fall back to a second instance and warn when the chain goes silent.
APK: see Releases. Limitations are stated plainly: it is a situational picture, not
a prediction model.