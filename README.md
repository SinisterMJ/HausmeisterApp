# Hausmeister-App (Prototyp)

Digitale Hausmeister-Dokumentation & Nachweis-App (PWA).
FastAPI + PostgreSQL in Docker Compose, Web-App fürs Handy mit Offline-Foto-Puffer.

**Enthalten:** Liegenschaften (Titelbild, Freikontingent, QR-Code), Segmente,
Aufgaben mit Intervallen, Saison und Foto-Pflicht, Laufweg-Reihenfolge, Übertrag aus der Vorwoche,
Zähler, die 4 Pflicht-Reiter mit „Bestätigen & Weiter“, Kommentar-Mail, Abschluss in 3 Schritten,
gesperrtes PDF (2-Spalten-Fotoraster, SHA-256), Nextcloud-Upload mit RFC-3161-Zeitstempel, anonyme CSV, Audit-Log
mit Server- und Gerätezeit, eigene Konten mit drei Rollen (Admin, Objektleitung mit einzeln vergebenen Rechten,
MitarbeiterIn), Oberfläche auf Deutsch, Englisch und Rumänisch, wöchentliche Datensicherung in die Nextcloud.

**Bewusst noch nicht drin:** Rechte je Liegenschaft (Objektleitungs-Rechte gelten für alle), GPS, Wetter,
APK/Store-App, Zähler-OCR, Drag & Drop (Sortieren per ↑/↓).

## Schnellstart

```bash
cp .env.example .env        # BASE_URL, Passwörter, COMPANY_NAME, NOTIFY_EMAIL, später Nextcloud/SMTP eintragen
docker compose up -d --build
```

Danach erreichbar unter:
- `http://<server>:8000/` – Ansicht für MitarbeiterInnen
- `http://<server>:8000/admin` – Stammdaten, Einsätze, Mail-Log, CSV, Konten (Anmeldung als `admin`)

Beim ersten Start legt `SEED_DEMO=true` die „Musterstraße 12“ an. Sie enthält 2 MitarbeiterInnen
(`Alex.Beispiel` und `Kim.Muster`, Startpasswort `demo1234`),
7 Aufgaben (davon eine mit Übertrag, eine einmalige überfällige und eine saisonal pausierte),
2 Zähler und 30 Min./Monat Freikontingent.

Ohne SMTP- und Nextcloud-Daten läuft alles lokal:
- Mails landen im **Admin → Mail-Log**.
- PDFs und CSVs liegen im Volume `appdata` unter `/data/exports` und sind im Admin-Bereich herunterladbar.

## Anmeldung und Konten

- **Admin:** Benutzername `admin`. Das Passwort kommt **ausschließlich** aus `ADMIN_PASSWORD` in der `.env` und wird
  bei jedem Start übernommen. In der App lässt es sich nicht ändern. Ändern: `.env` anpassen, Container neu starten
  (meldet `admin` überall ab). Ist `ADMIN_PASSWORD` leer, kann sich niemand als `admin` anmelden.
- **MitarbeiterInnen:** Der Admin legt Konten an (Admin → MitarbeiterInnen → Vor- und Nachname, Startpasswort).
  Der Benutzername wird `Vorname.Nachname` (Umlaute als ae/oe/ue, bei Doppelungen mit Ziffer). Beim Anmelden ist
  Groß-/Kleinschreibung egal.
- **Startpasswort:** wird beim Anlegen einmal angezeigt und muss beim ersten Anmelden durch ein eigenes ersetzt werden
  (mindestens 8 Zeichen). Passwort vergessen → Admin setzt ein neues Startpasswort. Das meldet das Konto überall ab.
- **Mein Profil** (Name oben rechts): Profilfoto hochladen oder entfernen, Passwort ändern.
- Jede/r sieht nur die **eigenen** Einsätze. Der Admin sieht alle, startet aber selbst keine.

### Rollen

| Ebene | Rolle | Darf |
|---|---|---|
| 1 | **Admin** (`admin`) | alles: Liegenschaften, Stammdaten, Titelbilder, QR-Codes, Freikontingente, Aufgaben, Zähler, Konten und Rechte, Nextcloud/Mail, Berichte, Einsätze abbrechen |
| 2 | **Objektleitung / Disposition** | Verwaltungsbereich nach Häkchen, die der Admin je Konto setzt (Admin → Konten → Rolle): Aufgaben, Intervalle & Bereiche · Zähler · Einsätze, PDFs, CSV & Mail-Log einsehen · Löschen. Neue Objektleitungen bekommen die ersten drei, Löschen nicht. Die Rechte gelten für alle Liegenschaften. Kein Einsatz vor Ort. |
| 3 | **MitarbeiterIn** | Liegenschaft öffnen, 4 Reiter, Fotos, Kommentare, Abschluss. Keine Stammdaten. |

Was nicht als Häkchen vergeben werden kann, bleibt beim Admin. Mails gehen weiterhin nur an `NOTIFY_EMAIL`.
Änderungen an Rolle oder Rechten wirken sofort, ohne neue Anmeldung.
- Ein Gerät bleibt `SESSION_DAYS` (Standard 180) Tage angemeldet. Läuft die Anmeldung ab, während Daten auf die
  Übertragung warten, bleiben sie auf dem Gerät. Nach dem erneuten Anmelden werden sie nachgeliefert.
- **Abmelden** geht nur, wenn auf dem Gerät nichts mehr auf die Übertragung wartet. Sonst würden die Daten
  später mit dem Konto der nächsten Person geschickt. Beim Abmelden werden die offline gespeicherten Seiten gelöscht.
- Nach 5 falschen Passwörtern ist das Konto von diesem Gerät für 5 Minuten gesperrt.
- **Persönliche Admin-Konten** (z. B. Geschäftsführung): Konten mit `is_admin`. Sie stehen in der Kontenliste
  als „Admin“ und ändern ihr Passwort selbst. Das generische Konto `admin` bleibt daneben bestehen.
- **Konten verwalten** (Startpasswort setzen, deaktivieren, löschen): Jeder Admin verwaltet MitarbeiterInnen und
  Objektleitungen. Persönliche Admin-Konten verwaltet nur `admin`. Das Konto `admin` selbst kann niemand über die
  Oberfläche überschreiben, deaktivieren oder löschen. Das eigene Konto löscht man nicht selbst.
- **Löschen:** Bisherige Einsätze, PDFs und CSV bleiben vollständig (der Name steht im Einsatz). Konten mit offenem
  Einsatz lassen sich erst löschen, wenn er abgeschlossen oder abgebrochen ist.
- **Passwort eines persönlichen Admin-Kontos vergessen:** `admin` setzt im Admin-Bereich ein neues Startpasswort.
  Oder per Kommandozeile: `docker exec -it hausmeister-app python -m hm.auth reset-admin <benutzername>`.

## Stammdaten ändern, ohne Nachweise zu verlieren

- **Liegenschaft deaktivieren** (Admin → Liegenschaft → Häkchen „aktiv“): Sie verschwindet von der Startseite. Über
  QR-Code oder gespeicherten Link lässt sie sich nicht mehr öffnen und kein neuer Einsatz starten. Ein schon laufender
  Einsatz bleibt erreichbar und kann normal abgeschlossen werden. Ein offline gestarteter Einsatz, der erst nach dem
  Deaktivieren ankommt, wird angenommen (die Arbeit ist ja gemacht). Im Audit-Log steht dann ein Hinweis.
- **Aufgabe löschen:** Wurde sie schon in einem Einsatz verwendet (Ergebnis vorhanden oder in einem offenen Einsatz
  fällig), wird sie nur **deaktiviert**. So bleiben „erledigt / nicht erledigt + Begründung“ alter Einsätze erhalten.
  Die Datenbank verhindert das Löschen solcher Aufgaben zusätzlich. Unbenutzte Aufgaben werden wirklich gelöscht.
  Zähler mit Ablesungen werden genauso behandelt.

## Ablauf (MitarbeiterIn)

1. Anmelden, Liegenschaft öffnen (Liste oder QR-Code) und **Einsatz starten**. Damit beginnt die Zeitmessung.
2. Die 4 Reiter abarbeiten. Ist nichts angefallen, genügt ein Klick auf **Bestätigen & Weiter**.
   In Reiter 1 braucht jede Aufgabe einen Status. Nicht abgehakte Aufgaben werden per Dialog
   mit Begründung als „nicht erledigt“ markiert und rutschen in die nächste KW.
3. **Zum Abschluss**: Zusammenfassung prüfen und den Wahrheits-Haken setzen. Dann werden das PDF
   erzeugt und gesperrt, mit Zeitstempel in die Nextcloud hochgeladen und die Mail mit der Abrechnungs-Gegenüberstellung versendet.
4. **Einsatz beenden**: Erst dieser Klick stoppt die Zeit und schreibt die CSV.

## Als App installieren (PWA)

- **Android/Chrome:** In der Kopfzeile erscheint **📲 App installieren**. Alternativ über das
  Browser-Menü „App installieren“ bzw. „Zum Startbildschirm hinzufügen“.
- **iPhone/iPad (Safari):** Teilen → **„Zum Home-Bildschirm“**. Die Startseite zeigt einen Hinweis dazu.
- Voraussetzung ist **HTTPS** (siehe unten). Danach die App nur noch über das Symbol öffnen.

## Sprachen (Deutsch, Englisch, Rumänisch)

Die MitarbeiterInnen-Oberfläche ist mehrsprachig. Umgeschaltet wird über die Flagge oben rechts. Die Wahl wird
im Cookie `hm_lang` gespeichert. Ohne Wahl entscheidet die Browsersprache, sonst gilt Deutsch.

- Texte stehen je Sprache in `app/hm/i18n/<code>.xml`. `de.xml` ist die Referenz. Fehlt ein Text, wird der deutsche verwendet.
- Neue Sprache: `de.xml` kopieren, im Kopf `code`, `name`, `locale` und `flag` setzen und eine Flagge als
  `app/hm/static/flags/<flag>.svg` ablegen (auch in `ASSETS` in `sw.js` eintragen).
- `<t key="js.…">` wird zusätzlich ans JavaScript geliefert. `<v de="…">` übersetzt gespeicherte Werte
  (Winterdienst-Tätigkeiten, Material) nur für die Anzeige. Gespeichert wird immer der deutsche Wert.
- **Immer deutsch:** Admin-Bereich, PDF-Protokoll, Mails und CSV (Nachweis-Dokumente).
- Offline gespeicherte Seiten werden beim Umschalten in der neuen Sprache neu geladen. Ohne Netz ist Umschalten
  deshalb gesperrt.

## Offline & Fotos

Jede Änderung und jedes Foto geht zuerst in eine **Outbox in IndexedDB** und wird der Reihe nach
an den Server geschickt. Ohne Netz bleibt alles liegen und wird automatisch nachgeliefert, sobald
die Verbindung zurück ist. Auslöser sind das `online`-Event, das Zurückholen der App in den
Vordergrund und ein Timer alle 20 s. Auf **Android/Chrome** überträgt zusätzlich der Service Worker
per *Background Sync*, auch wenn die App geschlossen ist. Auf iOS gibt es das nicht. Dort muss die App
mit Netz noch einmal geöffnet werden.

**Ohne Netz geht der komplette Einsatz:**

| Schritt | offline |
|---|---|
| Einsatz starten | Liegenschafts-Seite kommt aus dem Cache. Jedes Öffnen der Startseite mit Netz speichert alle Liegenschaften samt Aufgabenliste vorab. Start-ID und Startzeit kommen vom Handy. |
| Reiter, Fotos, Zähler, Material | wie bisher über die Outbox |
| Abschluss | Dialog „Abschluss ohne Verbindung“ mit Kurzübersicht und Wahrheits-Haken. Der Abschluss wird vorgemerkt und als letzter Eintrag der Outbox gesendet. Der Server erzeugt dann PDF, Nextcloud-Upload und Mail. |
| Einsatz beenden | wird mit der Uhrzeit des Klicks nachgeliefert. Die Zeitmessung endet also nicht erst bei der Übertragung. |

- Start- und Endzeit vom Gerät werden nur übernommen, wenn sie plausibel sind: nicht in der Zukunft,
  nicht älter als 7 Tage, Ende nicht vor dem Start. Sonst gilt die Serverzeit. Im Audit-Log steht
  beides, inkl. „offline gestartet“ / „offline beendet“.
- Offline gestartete Einsätze nutzen die Aufgabenliste, die auf dem Handy angezeigt wurde. Ist der
  Offline-Stand von einem anderen Tag, warnt die Seite.
- Lehnt der Server einen offline vorgemerkten Abschluss ab (z. B. weil ein Foto beschädigt ankam),
  bleibt der Einsatz offen. Dann geht eine Mail an `NOTIFY_EMAIL`, und die App zeigt beim nächsten
  Öffnen einen Hinweis.
- Die Startseite zeigt unter **„Auf diesem Gerät gespeichert“** Einsätze, die noch nicht vollständig
  übertragen sind.

- Fotos werden im Browser auf maximal 2000 px verkleinert (ca. 100–500 KB) und mit SHA-256 versehen.
  Der Server prüft die Prüfsumme und antwortet bei Abweichung mit 422.
- Alle Endpunkte arbeiten mit Client-UUIDs und sind idempotent. Eine Wiederholung erzeugt also
  nichts doppelt.
- Ein lokaler Snapshot plus Service Worker sorgt dafür, dass der Einsatz auch nach einem Reload
  ohne Netz weiterläuft. Voraussetzung: Die Seite wurde einmal mit Netz geöffnet.
- Mit Netz und leerer Outbox läuft der Abschluss wie gehabt über die Zusammenfassung vom Server.
- Im Audit-Log (Admin → Einsatz) steht pro Aktion **Server-Zeit** und **Gerätezeit**.

**Wichtig fürs Handy:** Service Worker (Offline-Reload) und `crypto.subtle` (Foto-Prüfsumme im
Browser) gibt es nur über **HTTPS** oder `localhost`. Über `http://192.168.x.x` funktioniert die
Outbox trotzdem, nur Offline-Reload und Client-Prüfsumme fallen weg (der Server hasht dann selbst).
Zum Testen bietet sich z. B. `tailscale serve`, `cloudflared tunnel` oder ein Reverse Proxy mit
echter Domain an.

## Hinter nginx unter einem Unterpfad (z. B. `/hausmeister`)

In `.env`:

```env
BASE_PATH=/hausmeister
BASE_URL=https://mydomain.example/hausmeister
APP_BIND=127.0.0.1          # nur wenn nginx auf demselben Rechner läuft
ADMIN_PASSWORD=...          # Startpasswort des Kontos „admin“ (nur beim ersten Start)
```

In der nginx-Konfiguration (`upstream` im `http`-Block, `location` im `server`-Block mit TLS):

```nginx
upstream hausmeister {
    server 127.0.0.1:8000;          # bzw. LAN-IP des Rechners mit docker compose
}

location = /hausmeister {
    return 301 /hausmeister/;
}
location /hausmeister/ {
    proxy_pass         http://hausmeister;   # OHNE Slash am Ende: Pfad bleibt /hausmeister/...
    proxy_set_header   Host               $host;
    proxy_set_header   X-Real-IP          $remote_addr;
    proxy_set_header   X-Forwarded-For    $proxy_add_x_forwarded_for;
    proxy_set_header   X-Forwarded-Proto  $scheme;
    proxy_set_header   Connection         "";   # kein "upgrade" an uvicorn weiterreichen
    client_max_body_size 20m;
    proxy_read_timeout 120s;                     # PDF-Erzeugung mit vielen Fotos
}
```

Wichtig:
- **Kein Slash am Ende von `proxy_pass`.** Die App erwartet den vollen Pfad inklusive `/hausmeister`.
  Mit `http://hausmeister/` würde nginx das Präfix abschneiden.
- **Die `proxy_set_header`-Zeilen müssen in der Location wiederholt werden.** Sobald eine Location
  eigene `proxy_set_header` hat, erbt sie keine von der Server-Ebene mehr.
- **Cookies und Offline-Speicher sind auf den Pfad beschränkt:** Cookies gelten nur für
  `/hausmeister`, IndexedDB und Service-Worker-Cache tragen das Präfix im Namen.

## Ablage in Nextcloud

PDFs und CSVs werden per WebDAV in eine Nextcloud hochgeladen, jeweils mit RFC-3161-Zeitstempel.
Ist die Nextcloud nicht konfiguriert, bleiben die Dateien nur lokal.

1. In der Nextcloud einen **eigenen Benutzer** anlegen, z. B. `hausmeister-app` (Benutzer → Neues
   Konto). Bei Bedarf ein Speicherkontingent setzen. Die App bekommt so keinen Zugriff auf deine
   eigenen Dateien.
2. Als dieser Benutzer anmelden → Persönliche Einstellungen → **Sicherheit** → **App-Passwort
   erstellen**.
3. In der `.env`:
   ```env
   NEXTCLOUD_URL=https://mydomain.example/nextcloud
   NEXTCLOUD_USER=hausmeister-app
   NEXTCLOUD_APP_PASSWORD=xxxxx-xxxxx-xxxxx-xxxxx-xxxxx
   ```
4. **Admin → Nextcloud testen.** Damit wird der Ordner `Hausmeister-App` angelegt.

**Nicht erreichbar?** Scheitert ein Upload (Nextcloud down, TSA-Fehler), wird er vorgemerkt.
Ein Hintergrund-Job prüft alle `UPLOAD_RETRY_SECONDS` (Standard 300 s), ob die Nextcloud wieder
erreichbar ist, und lädt PDFs (inkl. `.tsr`) und Tages-CSVs dann nach. Bei Dauerfehlern verlängert
sich der Abstand bis auf 6 h. Im Admin-Bereich steht beim Einsatz „wird automatisch wiederholt“.
**Upload wiederholen** geht weiterhin von Hand.
5. Den Ordner `Hausmeister-App` vom Benutzer `hausmeister-app` aus mit den Personen **teilen**, die die Protokolle lesen sollen
   (lesend reicht).

Struktur: `Hausmeister-App/Protokolle/<Liegenschaft> (L<Nr.>)/JJJJMMTT_L<Nr.>_….pdf` und
`Hausmeister-App/Arbeitszeiten_Liegenschaften/JJJJMMTT_L<Nr.>_….csv`, z. B.
`Protokolle/Musterstraße 12 (L3)/20261128_L3_Musterstrasse-12.pdf`. Die CSV wird bei jedem Einsatzende
überschrieben.

**Laufen Nextcloud und App im selben Compose:** nginx bekommt im gemeinsamen Netz die öffentliche
Adresse als Alias. So erreicht die App `https://mydomain.example/nextcloud` intern über
nginx, mit gültigem Zertifikat und ohne Umweg über den Router:
```yaml
  nginx:
    networks:
      proxy-net:
        aliases: [mydomain.example]
```

## Datensicherung

Einmal pro Woche (Standard: Sonntag 3 Uhr) sichert die App alles Nötige in die Nextcloud, mit demselben Benutzer
wie die Protokolle. Voraussetzung ist nur die Nextcloud-Anbindung oben.

Ziel ist der Ordner **`Hausmeister-App-Backup`**, absichtlich *neben* `Hausmeister-App`. Den Protokoll-Ordner teilst
du mit Lesenden, die Sicherung enthält aber alle Konten (Passwort-Hashes) und das Audit-Log. **Diesen Ordner nicht
teilen.** Liegt `BACKUP_FOLDER` im Protokoll-Ordner, verweigert die App die Sicherung.

| Datei | Inhalt |
|---|---|
| `JJJJMMTT_HHMM_datenbank.dump` | komplette Datenbank (`pg_dump`, Custom-Format) |
| `JJJJMMTT_HHMM_bilder.tar.gz` | Titelbilder und Profilfotos |
| `Fotos/<einsatz-id>/` | Einsatz-Fotos. **Inkrementell:** jedes Foto wird nur einmal hochgeladen, nichts wird gelöscht |
| `LIESMICH.txt` | Kurzanleitung zur Wiederherstellung |

PDFs (mit `.tsr`) und CSVs werden nicht noch einmal gesichert, sie liegen schon in `Hausmeister-App/Protokolle/` und
`…/Arbeitszeiten_Liegenschaften/`. Von Datenbank und Bildern bleiben die letzten `BACKUP_KEEP` Stände (Standard 8,
also zwei Monate), ältere löscht die App. Zusätzlich hält die Nextcloud gelöschte Dateien im Papierkorb.

- **Status:** Admin → Datensicherung zeigt die letzte erfolgreiche Sicherung, den nächsten Termin und ggf. den
  Fehler. **Jetzt sichern** startet sofort eine Sicherung. Beim allerersten Start mit Nextcloud läuft sie nach einer Minute.
- **Container zur geplanten Zeit aus?** Die Sicherung läuft nach, sobald die App wieder läuft.
- **Fehler** (Nextcloud nicht erreichbar, Speicher voll …): stündlich neuer Versuch, eine Mail pro Termin an
  `NOTIFY_EMAIL`.
- **Von Hand:** `docker compose exec app python -m hm.backup run`
- Einstellungen in `.env`: `BACKUP_ENABLED`, `BACKUP_FOLDER`, `BACKUP_WEEKDAY` (0 = Mo … 6 = So), `BACKUP_HOUR`, `BACKUP_KEEP`.

**Wiederherstellen** (z. B. auf einem neuen Server, `.env` wie vorher):

```bash
docker compose up -d db                      # nur die Datenbank starten
docker compose exec -T db pg_restore -U hausmeister -d hausmeister --clean --if-exists --no-owner \
    < 20261129_0300_datenbank.dump
docker compose up -d app                     # legt das Volume appdata an
docker compose cp Fotos/. app:/data/photos/  # Ordner Fotos aus der Nextcloud
tar xzf 20261129_0300_bilder.tar.gz && docker compose cp titles/. app:/data/titles/ && docker compose cp staff/. app:/data/staff/
docker compose cp "Protokolle/<Liegenschaft> (L<Nr.>)/." app:/data/exports/pdf/   # optional: PDF-Downloads im Admin-Bereich
docker compose exec -u 0 app chown -R app /data   # docker cp legt Dateien als root an
```

Die Downloads aus der Nextcloud gehen am einfachsten über den Desktop-Client oder „Herunterladen“ im Browser
(Ordner kommen als ZIP).

### Zeitstempel (RFC 3161)

Vor jedem Nextcloud-Upload holt die App einen RFC-3161-Zeitstempel für genau diese Datei und lädt
ihn als `<dateiname>.tsr` in denselben Ordner (`bericht.pdf` → `bericht.pdf.tsr`). An den
Zeitstempeldienst (TSA) geht nur der SHA-256 der Datei, die Datei selbst verlässt den Server nicht.
Jede Antwort wird vor dem Upload geprüft (Status, Hash, Nonce, `openssl ts -verify`). Eine
ungeprüfte `.tsr` wird nie hochgeladen.

- Standard ist der kostenlose DigiCert-Dienst (`http://timestamp.digicert.com`). Er ist **nicht
  eIDAS-qualifiziert**. Für einen qualifizierten Anbieter ändern sich nur `TSA_URL` und ggf.
  `TSA_USERNAME`/`TSA_PASSWORD`.
- HTTP ohne TLS ist in Ordnung: Die Antwort ist selbst signiert.
- `TSA_REQUIRED=true` (Standard): Ohne gültigen Zeitstempel wird nichts in die Nextcloud geladen.
  Der Fehler steht im Einsatz (Admin → Einsatz), **Upload wiederholen** versucht es erneut.
  Mit `false` wird das Original trotzdem hochgeladen und der Stempel beim nächsten Upload
  nachgeholt (er belegt dann den späteren Zeitpunkt).
- Die `.tsr` zu PDFs bleibt in `/data/exports/pdf/` neben dem PDF liegen. Scheitert nur ihr Upload,
  verwendet **Upload wiederholen** sie erneut, statt neu zu stempeln.
- Die CSV wird bei jedem Einsatzende neu geschrieben und deshalb jedes Mal neu gestempelt.
  Die Nextcloud-Versionierung behält ältere Paare.
- Jeder Stempel steht im Log (`docker compose logs app | grep hm.timestamping`) mit Dateiname,
  SHA-256, genTime, Seriennummer und TSA-URL, bei PDFs zusätzlich im Audit-Log des Einsatzes.
- FreeTSA als Fallback (`TSA_FALLBACK_URLS=https://freetsa.org/tsr`) hat eine eigene CA, die nicht
  im System-Truststore liegt. Dafür das System-Bündel und FreeTSAs `cacert.pem` zu einer Datei
  zusammenfügen (`cat /etc/ssl/certs/ca-certificates.crt freetsa-cacert.pem > tsa-ca.pem`), diese
  per zusätzlichem Volume in den Container einbinden (z. B. `./tsa-ca.pem:/etc/hm/tsa-ca.pem:ro` in
  `docker-compose.yml`) und `TSA_CA_FILE=/etc/hm/tsa-ca.pem` setzen.

Alle Variablen mit Standardwerten stehen in `.env.example` (Abschnitt „Zeitstempel“).

**Prüfen**, z. B. nach dem Download aus der Nextcloud:
```bash
# Gültigkeit prüfen, erwartete Ausgabe: "Verification: OK"
openssl ts -verify -data bericht.pdf -in bericht.pdf.tsr -CAfile /etc/ssl/certs/ca-certificates.crt

# Inhalt anzeigen: Zeitpunkt, Seriennummer, Hash, Nonce
openssl ts -reply -in bericht.pdf.tsr -text

# Gleiche Prüfung über das Modul (im Container)
docker compose exec app python -m hm.timestamping verify /data/exports/pdf/bericht.pdf /data/exports/pdf/bericht.pdf.tsr
```
Eine veränderte Datei ergibt `Verification: FAILED … message imprint mismatch`. Meldet die Prüfung
`unable to get local issuer certificate`, fehlt ein Zwischenzertifikat. Den Aussteller zeigt
`openssl ts -reply -in x.tsr -token_out | openssl pkcs7 -inform DER -print_certs -noout`. Dieses
Zertifikat herunterladen und `TSA_UNTRUSTED_FILE` darauf setzen. DigiCert liefert die Kette derzeit
mit, das war bei der Einrichtung nicht nötig. Ist das TSA-Zertifikat irgendwann abgelaufen, alte
Stempel mit `-attime <Unix-Zeit des genTime>` prüfen.

## Dateinamen & CSV

- **`L<Nr.>`** ist die feste Nummer der Liegenschaft in der App (`L3` = Liegenschaft 3, siehe Adresse `/admin/l/3`).
  Sie macht Ordner und Dateien eindeutig, auch wenn zwei Liegenschaften gleich (oder ähnlich, z. B. „Straße“/„Strasse“)
  heißen. Nach einer Umbenennung landen neue Protokolle in einem neuen Ordner. Am gleichen `(L<Nr.>)` erkennt man,
  dass er zur selben Liegenschaft gehört. `/` und `\` im Namen werden im Ordnernamen durch `-` ersetzt.
- PDF: `JJJJMMTT_L<Nr.>_Name-der-Liegenschaft.pdf`. Weitere Einsätze am selben Tag bekommen `_2`, `_3` usw.
- CSV: `JJJJMMTT_L<Nr.>_Name-der-Liegenschaft.csv` mit allen abgeschlossenen Einsätzen dieses Tages.
  Die Datei wird bei jedem Einsatzende neu geschrieben und in der Nextcloud ersetzt. Spalten:
  `Datum;Liegenschaft;Startzeit;Endzeit;Dauer_Minuten;Status`, **ohne Namen oder IDs**.

## Freikontingent Kleinreparaturen

| Modus | Rechnung |
|---|---|
| 0 Min. | alles berechenbar |
| pro Einsatz | Reparaturminuten minus Freiminuten |
| pro Monat | Minuten aller gesperrten oder beendeten Einsätze des Kalendermonats werden vorher abgezogen |

Das Ergebnis steht im PDF und in der Mail („WEITERBERECHENBAR AN KUNDiNNEN“).

## Wiederholungslogik

- Die KW-Ansicht (Mo–So) zeigt alles, was in dieser Woche fällig ist.
- Tagesintervalle zeigen die letzte Fälligkeit bis heute.
- **Übertrag:** Ist die letzte Fälligkeit vor dieser Woche nicht erledigt, landet die Aufgabe ganz
  oben (grün markiert). Das gilt für einmalige Aufgaben und für Intervalle ab einer Woche, aber erst
  ab dem Anlagedatum der Aufgabe.
- Saisonfenster funktionieren auch über den Jahreswechsel (z. B. Nov–Feb).

## Tests

**Unit-Tests** (ohne laufende App, SQLite statt PostgreSQL, ca. 2 s): Wiederholungslogik (KW, Saison über den
Jahreswechsel, Monatsenden, Übertrag), Freikontingent inkl. Monatsgrenze in Ortszeit, Rechte im Verwaltungsbereich
und ein Rundgang durch die Admin-Seiten. Laufen auch bei jedem Push auf GitHub (`.github/workflows/tests.yml`).

```bash
pip install -r requirements-dev.txt
pytest
```

**Durchläufe gegen eine laufende App** (Browser bzw. HTTP):

```bash
pip install playwright httpx pillow && playwright install chromium
# frische DB mit SEED_DEMO=true, App auf :8000
BASE_URL=http://127.0.0.1:8000 python tests/e2e_browser.py      # kompletter Durchlauf inkl. Offline-Phase
BASE_URL=http://127.0.0.1:8000 python tests/api_second_visit.py # 2. Einsatz: Monatskontingent, _2.pdf, CSV
BASE_URL=http://127.0.0.1:8000 python tests/e2e_offline_pwa.py  # Start, Abschluss und Ende komplett offline
BASE_URL=http://127.0.0.1:8000 python tests/e2e_offline_accounts.py # online gestartet → offline weiter; Kontowechsel → offline starten
BASE_URL=http://127.0.0.1:8000 python tests/e2e_language.py     # Sprachen: Browsersprache, Flaggen-Umschaltung, offline
BASE_URL=http://127.0.0.1:8000 python tests/e2e_login.py        # Anmeldung, Profil, Abmelden mit wartenden Daten
BASE_URL=http://127.0.0.1:8000 python tests/api_roles.py        # Rollen: Objektleitung mit Rechten, Sperren
BASE_URL=http://127.0.0.1:8000 python tests/api_property_inactive.py # deaktivierte Liegenschaft
```

Datensicherung gegen eine **Test**-Nextcloud. Der Test legt alte Stände an und erwartet, dass sie wegrotiert
werden. `BACKUP_KEEP` muss zum Server passen:

```bash
BASE_URL=http://127.0.0.1:8000 NC_URL=https://cloud.example NC_USER=… NC_APP_PASSWORD=… BACKUP_KEEP=2 \
    python tests/nextcloud_backup.py
```

Die Tests melden sich mit den Demo-Konten an (siehe `tests/hmtest.py`). Der Testserver braucht
`ADMIN_PASSWORD=admin-test-1` (oder dasselbe `ADMIN_PASSWORD` beim Testlauf setzen). `e2e_language.py` und
`e2e_login.py` brauchen jeweils eine frische Datenbank.

```bash
python tests/timestamping_local_tsa.py   # Zeitstempel offline gegen lokale Test-TSA (braucht openssl, asn1crypto, httpx)
```

## Ohne Docker entwickeln

```bash
cd app && pip install -r requirements.txt
DATABASE_URL=postgresql+psycopg://user:pw@localhost:5432/hausmeister DATA_DIR=./data uvicorn hm.main:root --reload
```

## Struktur

```
app/hm/main.py        Routen (MitarbeiterInnen, Einsatz-API, Admin)
app/hm/models.py      Datenmodell (Tabellen werden beim Start angelegt, keine Migrationen)
app/hm/schedule.py    Intervalle, Saison, Übertrag
app/hm/services.py    Einsatz-Logik, PDF, Abschluss, CSV
app/hm/nextcloud.py   Nextcloud-Upload (WebDAV) inkl. .tsr
app/hm/timestamping.py RFC-3161-Zeitstempel (DigiCert), Prüfung per openssl
app/hm/backup.py      Wöchentliche Datensicherung (pg_dump, Bilder, Fotos) in die Nextcloud
app/hm/mailer.py      SMTP bzw. Mail-Log
app/hm/i18n.py        Mehrsprachigkeit (lädt app/hm/i18n/*.xml)
app/hm/auth.py        Anmeldung: Konten, Passwörter (scrypt), Sitzungen, Notfall-Reset
app/hm/static/        outbox.js (Offline-Puffer, auch im SW), visit.js (4 Reiter), sw.js, pwa.js, CSS, flags/
app/hm/templates/     Jinja-Templates inkl. pdf.html (WeasyPrint)
```
