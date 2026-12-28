# FMAI reporting

Standalone MQTT client to isolate radio control from the original journal and its ACK and storage. No HA state subscription, inbound commands or host mounts. Requires the Green journal v2 publication metadata, last_seen with timezone, Zigbee2MQTT 2.14.3 and Supervisor MQTT service. Only a matching live read of measuredValue, ZCL int16 for temperature or uint16 for humidity, enables configure. Units are seconds and hundredths. A device publication proves contact, unchanged composite values do not prove attribute reports.

Use Python 3.11+ and Git from the repository root. Run the tests and create the release from the reviewed GitHub SHA.

```
(cd fmai_reporting && python3 -B -m unittest)
python3 scripts/package_app.py fmai_reporting --ref "$SHA" --out /tmp
sha256sum /tmp/fmai_reporting-*/fmai_reporting-*.tar.gz
```

Check provenance.json against that SHA and the Supervisor repository before installation. Supervisor builds Dockerfile. The first release defaults to one pilot per model. Compare readbacks, attempts and wire time in the app log before enabling all. Observe disables commands. Stop and disable auto start for rollback, retaining /data/status.db. Never stop the broker or the journal. Only FMAI should consume the private retained status and acknowledge archived revisions. Restrict broker access to trusted clients.

Version 0.1.3 requires recent channel-specific readback, including after a delayed retry. In all mode only one pending repair per model, firmware and metric can proceed within a six-hour check window. A missing ACK does not release peers. Reads remain independent. MQTT delivery errors are not evidence of unsupported ZCL. Use Supervisor logs for radio latency, repair timestamps and local backlog. To roll back, stop this app and restore the verified predecessor with its existing volume. All 0.1 releases share the same database schema.

## 0.1.4 candidate for issue #6

Observation only by default. The nine SP names have separate local counters
in the existing snapshot, outside temperature/humidity rows and incidents.
A repeated vector means equal power, current, voltage, energy and relay
state. Other attributes may differ. Publication counts require a new
journal sequence in the same epoch. They do not count RF packets, archive
ACKs or unique Gold points. Reconnects and the periodic status checkpoint
can leave gaps. No publication is altered or dropped from the journal.

Keep plug_pins empty for passive observation. A private runtime pin for
a physical read must exactly match friendly name, lowercase IEEE without
0x, endpoint 1, Z2M vendor, model and software build. Set repair false.
Use unknown for undocumented scales. Only all mode can send plug reads.
Observe and pilot modes send no plug commands. Allow six hours after
discovery. Check only on fresh contact. Firmware changes invalidate
the match. Do not enrol a new device by name alone.

No physical writes are enabled in this revision. VERIFIED_SCALES is
empty by design. Before enabling any write, independently verify the
multiplier and divisor on each physical attribute, confirm the converter
mapping, gate dispatch on a durably recorded attempt and repeat recovery
tests in workerd/Green as applicable. A synthetic test profile cannot
be used as installation evidence. SP04 and SP08 require separate
investigation of actual cadence. Never infer successful healing from a
configure ACK or a rounded value. Rollback to 0.1.3 keeps the same
status.db and journal. The prior reader ignores the extra status key.

### 0.1.5 – lokal trafikk (#6)

FMAI_TRAFFIC viser en delprøve etter tilkobling og topp 12 ved time- og døgnskifte UTC. I hver rad står kort navn, modell, nye publikasjoner og lik nyttelast. Kilden er den eksisterende MQTT-abonnenten etter Z2M. Den ser ikke radioframes, lokalt undertrykte meldinger eller skyens ACK. Journalmarkøren brukes til klassifisering, signaturkontrollen ligger fortsatt i journalen. Ny betyr her ikke-retained publication med samsvarende enhet og emne og annen identitet enn forrige publikasjon. Identisk innhold uten journalfelt, last_seen og linkquality kan være legitimt. Ingenting filtreres. Tellere per felt angir tilstedeværelse og endring mot forrige sammenlignbare felt. Broens logg og MQTT publish telles separat.

Bare aggregater i eksisterende current (id 2), ved første status per time. Ingen ny MQTT-publisering. Ved frakobling eller omstart er berørt tidsrom ufullstendig og siste deltime kan mangle. Sammenligningsverdier lever bare i minnet. To hele påfølgende timer med minst 120 publikasjoner og 60 % like gir én lokal high. To timer med minst 30 og under 90 publikasjoner eller under 40 % like (minimum 30) gir én recovered etter high. Dette er en diagnostisk terskel, ingen ZCL-profil. Bare eksisterende modellregler kan utløse fysisk kontroll. Tilbakeføring til 0.1.4 beholder ordinær tilstand i første rad og historikk. Ingen endring i journal, schema eller valg.

Kjør python3 -B -m unittest i appmappen. Pakk fra publisert revisjon etter repoets README.

### 0.1.6 – kanalfordeling i lokal logg (#6)

Ved døgnskifte UTC viser FMAI_TRAFFIC channels én rad per enhet med trafikk, også utenfor topp 12. Bruk start (ms UTC), label og model. Flere anonyme enheter kan ha samme modell og label other. Behold da separate rader. day gjelder hele vinduet og last_hour siste UTC-time i det samme døgnet. Kontroller complete og hour_complete separat før sammenligning. null betyr at det mangler en tilhørende rad. Ikke fyll ut med null målinger.

Begge listene viser i rekkefølge MQTT, med journalmarkør, nye publikasjoner, likt innhold, gjentatt siste identitet, retained, DUP og kanalfordeling. Hver oppført kanal viser antall forekomster og endringer siden forrige sammenlignbare melding, også over timegrensen. Bare felter fra CHANNELS med lokal teller vises. Dette er brokerens fulltilstand og sier ikke hvilken Zigbee-attributt som utløste meldingen. Ingen nye abonnementer, skriverettigheter eller persistens. Ved tilbakeføring til 0.1.5 er eksisterende tellerformat uendret.

### 0.1.7 – automatisk oppdagelse av målekanaler (FMAI #519)

Ingen modelliste for temperatur og fuktighet. Ved eksisterende
`bridge/devices`-oppdatering velges entydig publisert numerisk
`temperature` / `humidity` med samsvarende standard ZCL input-cluster
og fysisk endpoint. Nye modeller som SNZB-02LD blir dermed oppdaget uten
kode- eller konfigurasjonsendring. Manglende/ambivalente exposes eller
endpoint, koordinatorer, deaktiverte enheter og blandede
aktuator-/presence-/kontakt-/effekt-/sikkerhetsenheter konfigureres ikke.
Uklar eller uferdig intervjuet enhet får ingen kommando. Pilot velger
automatisk én støttet kandidat per modell, all omfatter alle kvalifiserte
kanaler, observe sender ingenting.

Cache er bare et hint: første handling på fersk naturlig kontakt er
fysisk ZCL read; skriv kun ved bekreftet avvik på samme IEEE, endpoint,
kluster, attributt og datatype. 30/300/10 for temperatur, 30/300/100 for
fukt. Etter configure kreves ny fysisk readback før friskmelding. Ved
utilgjengelig/ikke støttet attributt holdes eksisterende backoff og
modell/firmware-sperre. En modell uten standard kanal får ikke antatt
profil. Ingen ekstra MQTT-abonnement, polling, statusfrekvens eller
Cloudflare-lagring, ingen endring i journal eller pluggstyring.

Før release: avstem eksisterende kanaler mot faktisk Z2M-inventory og
bevar `status.db`, verifisert 0.1.5/0.1.6-returkilde og samme runtime
scope. Koordiner med DO-målevindu FMAI #139 og det sammenhengende
kildedøgnet Green #6. Ikke omstart midt i kontrollvinduet. Etter støttet
Supervisor-oppdatering: verifiser at T35 får temperatur-rad på korrekt
IEEE/endpoint, kontrollert fysisk readback og eventuell korrigering
30/300/10, samt fersk FMAI-status, eksisterende kanaler og arkivflyt.
Tester bruker syntetiske Z2M-metadata og er ikke fysisk releasebevis.

### 0.1.8 – sammenlign siste observerte kanal (#6)

Etter at Z2M cachefiltrering gir sparsomme publikasjoner, skal en endring
i temperatur, fukt eller annen kjent kanal sammenlignes med siste
observerte verdifelt for samme enhet, selv om mellomliggende
publikasjoner mangler feltet. Identiske hele publikasjoner måles som før.
Kun hash for fast CHANNELS-allowlist beholdes i minnet, aldri råverdier
eller ny persistens. Tilkobling på nytt og bortfalt enhet nullstiller
sammenligningsgrunnlaget; behold complete/hour_complete-kontrakten.
Ikke-retained, markert publication og siste identitetskontroll er uendret;
dette er ikke fysisk ZCL-bevis eller eksakt dedup over vilkårlig replay.

Feltendringstelleren i 0.1.7 kunne underregistrere endringer når et felt
manglet i mellomliggende publikasjon. Forekomst-, MQTT-, identisk
nyttelast- og loggtellere er uendret, men sammenlign ikke gammel og ny
feltendringsteller som identisk målemetode. Hold 25.12
11:41:03 UTC–26.12 11:41:03 UTC-segmentet på 0.1.7; ikke installer
kandidaten før målevinduet er bevart og ordinære kilde-/rollbackporter
er avklart. Ingen endring i rapporteringskommandoer, journal, radio,
sikkerhet, energi, relé, Gold eller skyjobber.

## 0.1.9 – #6 physical traffic

Use FMAI_TRAFFIC plugs (five-minute UTC start in ms), hour or day.
Compare complete windows only. The existing QoS 0 subscription counts
SP01–10 and fmai/plug-readings before validation. wire.live includes
every new delivery including physical republish, recovery and mirrors.
Retained subscription replay is separate. DUP is a flag, not another packet.
This measures broker fanout to one client, not publisher ingress or TCP retries.
plug_mqtt includes retained, wire.live excludes it. Logging is separate.
For device attribution add direct packets to sum(groups[name][size]/size)
in windows without retained, unknown or unregistered traffic. This allocates
a shared send equally across participating devices. Never sum participation
counts. mirror includes projections without series such as recovery.
Nested records add observations only, with discovery and sequence checks
and bounded inflation. fresh is a passive classifier, not signature proof.
Ignore __fmai_zcl for same. The controller never wakes on a shared packet.
No change to radio policy, subscriptions, cloud output or database schema.
Rollback to 0.1.7 using the matching Supervisor backup and existing volume.

### 0.1.10 – SP04 Namron 4512789

Tell én fysisk levering på zigbee2mqtt/SP04. En gyldig komprimert serie
bidrar med én observasjon per original, uten ekstra observasjon for den
ytterste visningsverdien. Bare den registrerte måleren godtas. Feil i en
serie avviser hele serien fra observasjonstallene. Brokerleveringen teller
fortsatt. Signaturkontrollen ligger i journalen. Ingen nye abonnementer.
0.1.9 kan gjeninnsettes med samme volum, men teller da for få originaler.
Merk målevinduet som inneholder omstart som ufullstendig.
