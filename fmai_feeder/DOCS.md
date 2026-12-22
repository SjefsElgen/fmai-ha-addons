# FMAI Fugleteller

Manuell kontroll på Green. Åpne appen i Home Assistant, velg privat ONNX-fil og en bilde-ZIP fra Fugleopptak. Kjør prøven én gang. Resultatet viser deteksjoner fra hvert kamera og ressursbruk. Manglende eller usikre svar må ikke regnes som null. Ingen automatisk start, ekstern port, kameratilgang, opplasting til sky, vertskatalog, Supervisor-API eller skriving til produksjon.

Bare den forhåndsgodkjente modellens SHA-256 aksepteres. Modellen er en privat driftsfil som leveres separat til Ingress. Appen bygger og starter uten modell. Bildene slettes etter prøven. Ufullstendige overføringer, ukjørte bilder og siste rapport utløper etter 15 minutter uten aktivitet. Fjern lokale data før avinstallering eller når prøven er ferdig. Appen skal ikke brukes som arkiv.

Krever minst 950 MiB ledig ved start. Vakten kontrollerer tilgjengelig minne, systemets swapaktivitet og tidsbruk hvert 100. millisekund under kjøring. Ved under 320 MiB ledig, endret swapaktivitet eller over 45 sekunder avsluttes barnet. Det er ingen hard garanti mot minnetopper. Maks én prøve per 180 sekunder. Modellens hovedtråd kjører med lav prioritet. Ingen egen energimåler.

## Kilde og bygg

Bruk Git og Python 3.12. Fra roten av den gjennomgåtte GitHub-revisjonen kjøres
`python3 scripts/package_app.py fmai_feeder --ref HEAD --out /tmp`.
Kontroller arkiv og provenance.json. Bygg med `docker build -t fmai-feeder:0.1.0 fmai_feeder`
på ARM64 eller AMD64. Supervisor bygger for målarkitekturen. Basebildet er låst til en flerplattformdigest og Python-hjul til SHA-256. Test uten modell med `cd fmai_feeder && python3 -B -m unittest`. Ved første installasjon er tilbakeføring å stoppe og fjerne bare denne appen. Den deler ingen volum med journal eller andre apper.

## Ingress API

Bare fra Supervisor Ingress, ingen direkte port. GET /status gir versjon, arkitektur, ledig minne, ready, offsets og siste result. POST /upload krever application/json med name (model eller images), offset i byte, data (base64), final (boolsk) og sha256 for hele filen ved siste del. Maks 3 000 000 byte JSON. Offset null begynner på nytt. POST /run med {} kjører én isolert analyse. POST /clear med {} fjerner filene og rapporten. Ingen nedlasting av modell eller bilder. ZIP skal inneholde 1–4 ulike HD-JPEG med samme tidsstempel i filnavn. Bestilt tid er ikke eksponering. API-et returnerer ikke sammenslått telling.
