# FMAI Fugleteller

Manuell kontroll på Green. Åpne appen i Home Assistant, velg privat ONNX-fil og en bilde-ZIP fra Fugleopptak. Kjør prøven én gang. Resultatet viser deteksjoner fra hvert kamera og ressursbruk. Manglende eller usikre svar må ikke regnes som null. Ingen automatisk start, ekstern port, opplasting til sky, vertskatalog, Supervisor-API eller skriving til produksjon.

Bare den forhåndsgodkjente modellens SHA-256 aksepteres. Modellen er en privat driftsfil som leveres separat til Ingress. Appen bygger og starter uten modell. Bildene slettes etter prøven. Ufullstendige overføringer, ukjørte bilder og siste rapport utløper etter 15 minutter uten aktivitet. Fjern lokale data før avinstallering eller når prøven er ferdig. Appen skal ikke brukes som arkiv.

Krever minst 950 MiB ledig ved start. Vakten kontrollerer tilgjengelig minne, systemets swapaktivitet og tidsbruk hvert 100. millisekund under kjøring. Ved under 320 MiB ledig, endret swapaktivitet eller over 45 sekunder avsluttes barnet. Det er ingen hard garanti mot minnetopper. Maks én prøve per 180 sekunder. Modellens hovedtråd kjører med lav prioritet. Ingen egen energimåler.

## Kilde og bygg

Bruk Git og Python 3.12. Fra roten av den gjennomgåtte GitHub-revisjonen kjøres
`python3 scripts/package_app.py fmai_feeder --ref HEAD --out /tmp`.
Kontroller arkiv og provenance.json. Bygg med `docker build -t fmai-feeder:0.4.3 fmai_feeder`
på ARM64 eller AMD64. Supervisor bygger for målarkitekturen. Basebildet er låst til en flerplattformdigest og Python-hjul til SHA-256. Test uten modell med `cd fmai_feeder && python3 -B -m unittest`. Ved første installasjon er tilbakeføring å stoppe og fjerne bare denne appen. Den deler ingen volum med journal eller andre apper.

## Ingress API

Bare fra Supervisor Ingress, ingen direkte port. GET /status gir versjon, arkitektur, ledig minne, ready, offsets og siste result. POST /upload krever application/json med name (model, profile eller images), offset i byte, data (base64), final (boolsk) og sha256 for hele filen ved siste del. Maks 3 000 000 byte JSON. Offset null begynner på nytt. POST /run med {} kjører én isolert analyse. POST /clear med {} fjerner filene og rapporten. Ingen nedlasting av modell eller bilder. ZIP skal inneholde 1–4 ulike HD-JPEG med samme tidsstempel i filnavn. Bestilt tid er ikke eksponering. En forhåndsvisning er alltid uverifisert.

Versjon 0.2.1 deler bare modellinngang for et par med kalibrert detaljutsnitt ved fire 16:9-bilder. Øvrige kameraer får hver sin fulle modellinngang. Privat JSON-profil per kamera-ID har size [bredde,høyde], cells med [plass,x1,y1,x2,y2] i originalpiksler og eventuelt detail med opptil fire kvadratiske utsnitt [x,y,bredde,høyde] på første kamera i hvert alfabetisk sorterte par. Samme plass betyr én fysisk sitteplass på tvers av kameraer. Uten entydig plass eller ved konflikt uteblir preview. Profil og modell må lastes på nytt etter omstart. GET /status viser cooldown_s. Bind POST /run til siste opplastede ZIP med images_sha256. Tilbakeføring bruker kilden til 0.2.1 under samme slug med ny versjon. Ingen lagrede data må migreres.

## Lokal fangst i 0.4.1

Home Assistant Core-tilgang er en bred rettighet. Koden bruker den kun til GET via Supervisor på de faste UniFi Protect-rutene for historiske JPEG eller MP4. Ingen videresending av API-legitimasjon til modellprosessen, ingen omdirigeringer, ingen abonnement, ingen skriving til Core eller Supervisor. Oppgi samme Protect-entry som entry og hver sin camera-entitet som entity per kamera i den private profilen. Oppsett fra 0.3.0 i Supervisor leses ikke lenger av appen. Ingen adresse eller kameravalg fra hendelser. Utelat entry og entity fra profilen for å deaktivere fangst.

POST /capture med round (UTC millisekunder), limits (bytegrense per K-ID) og profile_sha256 tar imot én runde fra en betrodd eier etter lyskontroll og tildeling. Ingress autentiserer brukeren. Avsender eier varige tildelinger. Aldri koble direkte til HA-sensorer. Ingen ny hendelseskilde. Bare én runde per 180 sekunder inkludert feil. Felles bestillingstid gir ingen bekreftet eksponering. Ingen publisering av telling.

Ved uttrykkelig manuell kontroll kan POST /capture med {"control":true} bestille ett felles tidspunkt 30 sekunder tilbake, avrundet ned til hele sekunder. Feltet ordered_ms kan velge en manuell kontroll fra 5 sekunder til ett døgn tilbake. Ved automatisk overlevering venter appen én gang til tidspunktet er 30 sekunder gammelt før forespørslene starter. Svaret kan ha review_key. POST /review med key, camera (K-ID) og offset i byte returnerer midlertidig kontrollbilde i deler på opptil 24 000 byte som jpeg i base64 i inntil 180 sekunder. Nøkkelen og kontrollbildene finnes ikke i status. POST /clear sletter også disse. Verken denne funksjonen eller Worker skal kjøres som en periodisk ekstra analyse.

## Tidskontroll fra video i 0.4.1

Velg kort video i Ingress eller sett clip til true ved manuell POST /capture.
Dette erstatter JPEG-hentingen med én forespørsel om ett sekund video
per kamera (fra 500 ms før til 500 ms etter ønsket tidspunkt). Grensen
på 5 000 000 byte per kamera gjelder fortsatt. Ingen ekstra bilder hentes
ved feil. Ved en betrodd tildeling kan bare en privat profil med clip
satt til true for alle fire velge video. Standard er JPEG.

PyAV velger nærmeste presentasjonstid til 500 ms før slutten på hvert
videospor. Ingen antakelse om lik start, fast bildefrekvens eller at
nærmeste nøkkelbilde er tilstrekkelig. Avstå ved manglende dekning eller
mer enn 125 ms utvalgsfeil. Tidsmålet er relativt til sporslutt.
Kameraklokke og faktisk eksponering er fortsatt ubekreftet. Video
dekodes sekvensielt i separat lavprioritetsprosess uten API-token.
Midlertidige filer slettes før inferens. Prosessen har 32 s veggtidsgrense,
30 CPU-sekunder og samme vakt mot swap og lavt ledig minne som modellen.

## Hendelseskapasitet i 0.4.1

Manuelle kontroller, ZIP og video beholder tre minutters pause.
Kun en privat profil med `burst` satt til true på samtlige kameraer
og uten videovalg kan bruke opptjent kapasitet på JPEG-hendelser.
Tjenesten starter med én plass, tjener opp én per 180 sekunder og
kan spare tre. Alle forsøk bruker plassen også ved ufullstendige svar.
En manuell kjøring tømmer oppspart kapasitet. Ingen automatisk henting
uten et innkommende oppdrag. Ingen samtidige modellprosesser.

Mellom hendelsestidspunktene kreves minst 30 sekunder. En forespørsel
som venter på forrige serielle svar må være fremme senest 30 sekunder
etter hendelsen. Kildetiden beholdes. Vanlig grense er fem sekunder.
Statusfeltet cooldown_s gjelder manuelle kontroller. Uten ledig plass
avvises forsøket uten kamerakall. Fjerde detaljutsnitt er valgfritt og
bruker en ledig del av samme modellinngang. Sett tilbake forrige profil
for å deaktivere begge funksjonene. For tilbakeføring av kode brukes
0.4.0-kilden under nytt versjonsnummer. Ingen journal må migreres.

## Måling av lysoverganger i 0.4.2

For manuell kontroll av et eksisterende opptak brukes POST /capture med
`{"control":true,"illumination":true,"ordered_ms":T}` der T er UTC-tid i
millisekunder, fra 30 sekunder til ett døgn tilbake. Én tresekunders
eksport per kamera fra T−2 s til T+1 s, med de vanlige grensene for
størrelse, prosessor, minne og pause. Hver rad i luma inneholder tid i
millisekunder i forhold til videosporets slutt og gjennomsnittlig
gråtoneverdi i fire indre kvadranter. Ingen lydanalyse, modellkjøring,
JPEG-retur eller nye triggere. Tallene beviser ikke eksponeringstid.
Fjern denne funksjonen ved å bygge 0.4.1-kilden med nytt versjonsnummer.

## Tidskontroll i 0.4.3

For YUV420 leses lysstyrken direkte fra Y-planet. Verdiene er beholdt
i kildens eget område og skal bare sammenlignes innen samme spor.
En ugyldig tidsserie har error og ingen luma. Andre kameraer kan
fortsatt returnere gyldige målinger. Feil i dekoderprosessen, lavt
minne eller tidsavbrudd stanser fortsatt hele kontrollen. Ingen
delmålinger kan brukes til å bekrefte en telling. Ingen endring av
modell eller ordinær bildevei. Forrige kilde er 0.4.2.

## Transporttid i 0.4.4

Når hele den private profilen bruker video, kan en bestilling ankomme
inntil 30 sekunder etter hendelsen. Appen venter bare resten av de
opprinnelige 30 sekundene før uttak. Tidsvinduet for opptak flyttes
aldri. Svaret viser admission_delay_ms i capture for slike bestillinger.
Fortsatt bare én bestilling på 180 sekunder ved video. Ingen automatisk
repetisjon. Ved tilbakeføring kan 0.4.3 bygges med nytt versjonsnummer
og samme profil. Last inn modell og profil etter omstart.

## Tidskompensasjon i 0.4.5

Privat profil kan angi video_shift_ms per kamera, heltall fra −1250 til
1250, normalt 0. Positiv verdi henter en senere del av opptaket ved
forsinket visuell respons. Begge ender flyttes likt for video og
lysmåling. JPEG og selve hendelsestiden forblir uendret. Ingen ekstra
forespørsler, større bytegrense eller nye modellkjøringer. target_ms
er ønsket posisjon på opptakeren. Avvik fra klippslutt er fortsatt
medietid. En profil må måles på uavhengige overganger før bruk til
telling. Fjern forskyvningene ved usikker eller endret kalibrering.

## Hendelsesstyrt bildevalg i 0.4.6

Alle kameraene i en privat videoprofil kan bruke dynamic=true.
Hver dekoder beholder inntil fem kandidater i samme ettsekundsuttak.
Et vedvarende utslag i én felles sitteplass kan justere tidspunktet
per vinkel rundt medianen, maksimalt 200 ms. Flere utslag, globale
lysvariasjoner eller for stor avstand gir ingen slik korreksjon.
Et felles steg på inntil 100 ms velges fra lokal kontrast og
tidsavvik før én inferens. alignment inneholder phase_ms,
shared_motion og adjustments_ms i sortert kamerarekkefølge.
residual_ms måles mot justert mål. Fysisk eksponering er ukjent.
En femte detaljrute for et kamera kan bruke ledig plass i samme
tensor. Ingen utvidelse av bytegrense, antall modellkall eller
lagringstid. Fjern dynamic og femte detaljrute før tilbakeføring.

## Begrenset dekoding og detaljbekreftelse i 0.4.7

Søk fra opprinnelig mål for å unngå en ekstra gruppe videobilder.
Bare tilgjengelige bilder før målet i samme gruppe brukes som
kontekst. En sjette rute på 88×88 kan bruke ledig plass i samme
tensor. Ved én entydig overlapp med et detaljutsnitt må grovbildet
støtte samme dyr med minst 0,35 og minst 0,98 samlet sannsynlighet
på dette dyret og bakgrunn. Ved usikker grovboks kreves minst
0,90 på detaljen og IoU 0,50 eller 0,98 på detaljen og IoU 0,40.
Uenighet mellom arter, flere treff, avkuttet detalj og usikre
selvstendige bokser fører fortsatt til avståelse. Ingen overføring
av tillit mellom kameraer. Fjern sjette detaljrute før tilbakeføring.

Det dynamiske valget beholder høyst ni kandidater per kamera,
med 50 ms mellom målpunktene. Kun det valgte bildet kodes og
sendes til modellen. Dekoderen har samme minne- og tidsvakter.

## Bildevalg og CPU i 0.4.8

Ved felles bevegelse må de valgte bildene i de berørte vinklene
ligge på samme side av den observerte overgangen. En blanding av
tom og opptatt sitteplass forkaster fasevalget. Uten gyldig fase
avstår hele runden. Dette kontrollerer rekkefølge, ikke fysisk tid.

Dekoderen kan stoppe når siste kandidat er dekket ved +200 ms
dersom alle sitteområder er stabile eller forløpet er for kort
til tidskorreksjon. Ved mulig endring beholdes kontekst til +350 ms.
Modellprosessen bruker én CPU-tråd. Samme krav til HD, modell,
tidsgrenser og minne gjelder. Tilbakeføring til 0.4.7 bruker samme
profilformat og krever ny innlasting av modell og profil.

## Kontroll etter avbrutt svar i 0.4.9

Ved manuell POST /capture med control og clip lik true kan klienten
sende review_key på forhånd. Generer en ny privat engangsverdi med
16 tilfeldige byte som 32 små heksadesimale tegn for hver kontroll.
Feltet er forbudt på hendelser. Ved tapt svar må klienten bekrefte
ordered_ms med GET /status før POST /review med samme nøkkel og
kamera. Ingen nøkler i status. Som før er kontrollkopiene bare i
minnet i høyst 180 sekunder og fjernes etter siste del. Ingen ny
bestilling for å hente dem. Feltet abstentions gir første årsak
per ubesvart kamera, uten nye modellkall eller endret terskel.
Ved tilbakeføring til 0.4.8 utelates review_key ved bestilling.

## Todelt vurdering og lokalt artsforslag i 0.5.0

En videobestilling kan angi origin som en K-ID i den låste profilen.
Ved manuell kontroll må review_key da være satt. Ved hendelser setter
avsenderen origin fra en tildelt kilde. Én bestilling henter de fire
opptakene og velger bilder før første vurdering. Modellinngangen med
første vinkel behandles først. Øvrige modellinnganger kjøres i én
samlet operasjon med samme sesjon. Ingen gjentakelse eller endret
tildeling. Et tomt enkeltbilde stopper aldri resten av gruppen.

HTTP 202 har first, ordered_ms, elapsed_ms og verified=false. Én GET
/status i samme sesjon venter bak pågående behandling i den serielle
serveren. Sjekk alltid tidspunktet mot result.capture.ordered_ms.
Første resultat finnes også i sluttsvaret. Ingen automatisk ny bestilling.
Vanlig POST uten origin returnerer som før det ferdige resultatet.

Valgfri fil species lastes opp via samme private mekanisme som model.
Kilden er [Birder RegNet Y 1.6G EU Common](https://huggingface.co/birder-project/regnet_y_1_6g_eu-common/tree/6c8e4b2a138e2e9a5ebfcac04a38a720ae77fec0),
Apache-2.0. Last ned regnet_y_1_6g_eu-common.pt fra denne revisjonen.
Kjør fra repoets rot med Python 3.12, torch 2.16.0+cpu,
torchvision 0.29.2+cpu, numpy 2.5.5 og onnx 1.24.0.

```sh
python scripts/export_species.py regnet_y_1_6g_eu-common.pt species
```

Eksporten bruker standard RegNet med de låste vektene, ONNX og
halvpresisjon for lagring av store konstanter. Begge filene er
kontrollert med SHA-256. Vekter distribueres ikke i kildepakken.
Én innvendig fugleboks på minst 64 piksler per side kan få ett
artsforslag. Konkurranse mot alle 707 klasser, ni tillatte koder,
ukjent ved lav skår eller liten margin. Skår er ikke kalibrert
sikkerhet. Arten teller aldri som et ekstra dyr eller verifisert
artsfunn. Ingen forespørsel til en ekstern modell.

Ved tilbakeføring til 0.4.9 utelates origin og species. Samme profil
og felles detektor kan gjenbrukes. Etter oppstart må runtimefiler
lastes inn igjen. Ingen varig journal eller automatisk HA-trigger.

## Ett bilde før opptak i 0.5.1

I Ingress velger du første kamera og korte opptak. Ved manuell kontroll
med live og snapshot satt til true setter appen tidspunkt ved mottak.
Utelat live ved historisk kontroll med ordered_ms. Ved tildelt hendelse
med snapshot satt til true brukes alltid nåbildet fra den private
profilens camera_proxy via Supervisor. Bare én GET. Bildet kan avvike
fra hendelsen og har ingen bekreftet eksponering. Opptakene beholder
tildelingens tidspunkt. Maks 2 MB og halvparten av kildebudsjettet
er tilgjengelig for bildet. Disse bytene trekkes fra kameragrensen.
Ingen ny bestilling ved feil.

Førstevurderingen bruker samme vekter i 448 × 256. Kontroller
geometrien med scripts/check_quick.py og den godkjente modellfilen
på en utviklingsmaskin med ONNX. Ingress gir 202 med first før venting
på video. Ingen treff betyr usikker. Alle fire opptak behandles også da.
Les /status én gang etter 202. Kontroller ordered_ms og first mot
kvitteringen. Modellen på opptakene kan gi et annet resultat. Ingen
publisering. Ved tilbakeføring til 0.5.0 beholdes slug og datavolum.
Last inn de samme private filene igjen etter omstart.

## 0.5.2 · Felles bevegelse og avgrenset detaljkontroll

Tidsvelgeren krever nå minst fem bilder, stabilitet på begge sider
og et varig sprang i samme kalibrerte område. Ved sammenfall gir
alignment.transition_ms en liste av intervaller i sortert kamerarekkefølge
relativt til det enkelte korrigerte målet. Null betyr ingen tidsreferanse
for denne vinkelen. Ikke bruk dette som sensortid.

Valgfri focus i en kamerabinding består av [områdenavn, plass, x, y].
Plass er 0 eller 1, hver plass kan brukes én gang. Området på 928 × 464
piksler må ligge innenfor HD-bildet. Bare når en ellers ubesvart vinkel
har overlappende, tvetydige kandidater i dette området, kjøres ett
ekstra lokalt modellbilde med opptil to utsnitt. Ingen ny kilde leses.
Gyldige tellinger og usikre funn andre steder endres ikke. focus i svaret
er null uten kjøring og ellers listen av vinkler som fikk svar.
Gjelder full analyse og snapshot-modus. Den eldre delte videoprøven
uten separat førstebilde beholder opprinnelige prediksjoner.
Ved tilbakeføring lastes 0.5.1 og den forrige profilen under samme slug.

## 0.5.3 · Svar med detaljbokser

Koordinatene fra detaljkontrollen konverteres til ordinære flyttall før
JSON-koding. Uendrede vekter, terskler, tidsvalg og kildegrenser.
Ved tilbakeføring til 0.5.2 utelates focus fra den private profilen
for å unngå den kjente feilen ved svar med gjenfunne bokser.

0.5.4 reports observed animals even if another HD view abstains on class or box. Requires four distinct views and unambiguous perch support. Missing classes remain unknown for partial estimates. No change to capture or storage. Roll back with the recorded 0.5.3 package and reload the private profile and models. No migration.

0.5.5 can select a calibrated frontal view for one observed bird.
The optional front key names one unique cell in the private camera
profile. Ambiguous detections can guide the species crop only with
a positive bird observation on that same perch and no competing class
or distinct second proposal. Species remains provisional. No extra
inference, source or migration. Roll back using 0.5.4 and its profile.

## 0.5.6 · Album and visit

An optional search origin [x,y] in each private camera profile selects
a 640-pixel square. At most one extra detector input per group is
allowed, only on an already populated bird view without squirrels.
No change to the model or the original predictions. A single photograph
can classify up to three distinct interior boxes with the same session.

An existing photograph reservation may upload one JPEG and send
POST /capture with album_sha256, origin, round, profile_sha256 and limits.
This reuses admission and cooldown. The archive name must agree with the
camera and UTC millisecond time. HTTP 202 returns the photograph result.
The app then processes one bounded group of four clips for the same
instant. GET /status shows the most recent local result for 15 minutes.
A timeout is not permission to retry. Exposure is unverified. These
estimates never overwrite official counts. No polling, subscriptions or
new credentials. Reinstall 0.5.5 with its previous profile and both
pinned models to roll back. As before, restart clears all private inputs.

## 0.5.7 · Latest album visit in FMAI

GET /visit returns metadata only for the last completed album group.
GET /visit/<id> adds the four matching JPEG thumbnails for that exact
group. Both routes require authenticated Ingress and never trigger
image collection or analysis. A replacement invalidates the prior id.
The app keeps one group in memory for up to 24 hours. Clear, profile
replacement and restart discard it. Existing private controls are
excluded by default. A historical control may explicitly request
share_visit=true with control, clip and ordered_ms. It remains marked
as historical and cannot overwrite a retained automatic visit.
No manual review key is included. Existing review expiry is unchanged.
Reinstall 0.5.6 with the same private profile and model digests for
rollback. No stored history or settings migration.

## 0.5.8 · Candidate for #334

The detail response includes bindings keyed by camera. Each binds the selected
JPEG digest to its thumbnail digest, dimensions and byte length at generation. Missing,
duplicated or mismatched previews cannot replace a visit. Summary reads omit
the bindings. Pair this version with the corresponding Worker before rollout.
Focus recovery no longer collapses distinct fine boxes below 0.70 IoU or adds
a whole bird whose box contains the centre of an existing fragment.

## 0.5.9 – gjenoppretting etter omstart

Bruk samme slug og Supervisor-volum. Før HTTP starter, opprettes den
private undermappen /data/feeder-assets med modus 0700. Prosessen slipper
deretter tilleggsgrupper og kjører serveren som uid og gid 65534.
Kun model, species og profile kan lagres der. En fil inneholder 32 byte
SHA-256 fulgt av innholdet. Serveren kontrollerer størrelsen, kontrollsummen,
modellversjonen og profilsystemet før bruk. Bilder, delopplastinger og
observasjoner blir i den midlertidige arbeidsmappen. En avbrutt opplasting
erstatter aldri en ferdig fil. POST /clear fjerner også den varige kopien.
Bruk derfor bare /clear ved bevisst sletting. Dette erstatter tidligere
beskrivelser av hva som skal slettes etter hver prøve og ved omstart.

Ved oppgradering fra 0.5.7 må de tre driftsfilene leveres via Ingress
etter installasjonen. Kontroller persistent=true, invalid=[], fire kameraer,
ready og tomme deloverføringer i GET /status. Gjenta etter omstart.
Ta vare på en privat gjenopprettingskopi utenfor Green. Ikke lagre den i Git.
Ved tilbakeføring til 0.5.7 må gamle godkjente vekter og profil leveres
på nytt. Den versjonen leser ikke den nye undermappen. Hold kontrollen
isolert fra offisielle tellinger og varsling.

0.5.9 har egne modellversjoner for lokal kontroll. Privat head-e26s er
trent med train_local.py fra FMAI feeder-replay, --context --backbone
e26s, 640 piksler og frø 334, på 64 private utviklingsbilder. Rask
variant sjekkes med scripts/check_quick.py mot samme ONNX. Artsmodellen
bruker samme låste Birder-kilde og Linux x86-64-eksport med oppgitte
pakkeversjoner. Bruk scripts/export_species.py fra samme apputgivelse.
Kontrollsummene er versjonsspesifikke. Oppbevar de sjekksumkontrollerte
originalfilene, også når treningsoppskriften er tilgjengelig.
