# VRecorder Full RPi · toteutus ja laitetesti 14.11.2026

**PASS: Full tallentaa oikeista IMX477- ja IMX708 NoIR -kameroista.**
Tämä on toimiva ensimmäinen CSI-portti. Nykyinen FIFO ja Fullin klippien
finalisointi/julkaisumenettely säilyvät. Rengaspuskuria, C++:aa tai uutta
storage-arkkitehtuuria ei otettu käyttöön.

## Toteutus

Uusi käynnistin: `apps/capture/rpi/vrecorder-full-rpi.py`.
Se käyttää nykyisiä Pi-kameran valinta-, moodi-, kontrolli-, ROI- ja
preview-komponentteja sekä uutta `rpi_vrecorder_full`-adapteria.

Ketju on Picamera2/libcamera → nykyinen kamerabackend → omistetut pakkaamattomat BGR24-kuvat →
**nykyinen BudgetQueue** → yksi PyAV FFV1 -kirjoitussäie → **nykyinen Full
RecordGate-finalisointi**, FFmpeg-remux, PTS-/payload-/CRC-tarkistukset ja
MKV/PTS/JSON-julkaisu. Preview käyttää erillistä uusimman kuvan viitettä.
Sen ohittamat kuvat eivät ole tallennuksen jonohävikkiä.

Yhteiseen koodiin tehtiin vain kaksi pientä rajapintalaajennusta:

- `vrecorder/session.py`: valinnainen kirjoitintehdas ja CRC-tarkistimen komento.
  USB:n oletukset käyttävät edelleen alkuperäistä MuxWorkeria ja natiivitarkistinta.
- `vrecorder/finalization.py`: tarkistin voidaan antaa myös komentolistana,
  jolloin Pi käyttää omaa Python-tulkkiaan ja `rpi_vrecorder_full/crc.py`:tä.

Pi:n nykyiset Full-apubinärit olivat x86-64-muodossa. Niitä ei korvattu eikä
käännetty uudelleen. Python-CRC-tarkistin toteuttaa nykyisen `ffv1_crc.c`:n
FFV1 v3/ec=1 -otsake- ja slice-footer-tarkistuksen PyAV-demuksauksella ja
stdlib-CRC:llä. Se ei päättele CRC:n onnistumista pelkästä dekoodauksesta.
Nykyinen remuksauksen PTS-/payload-SHA256-vertailu säilyy.
Experimental-v3, USB-kaappaus, LE ja rengasprototyyppi jäivät muuttumattomiksi.

## Aikaleimat, omistus ja virheet

Nykyinen `PicameraCapture.read()` kopioi kuvan ja saman pyynnön metadatan;
kamerapyyntö vapautuu sen finally-lohkossa. FIFO saa omistetun bytes-alkion,
joka sisältää kuvan, lähdeindeksin, sensorileiman ja metadatasnapshotin.
Kirjoitin pitää datan elossa enkoodauksen ajan. Kameran lainattua muistia ei
luovuteta asynkroniseen käyttöön. Tässä vaiheessa ei tavoitella zero-copya.

`SensorTimestamp` säilyy alkuperäisenä kokonaislukuna `.NAME.sensor.jsonl`-lokissa.
Samassa lokissa ovat klipin ja jatkuvan kameraomistajan indeksit sekä hostin
monotoninen vastaanottohetki. Kirjoitin tarkistaa indeksien peräkkäisyyden ja
sensorileimojen aidon kasvun. PTS muodostuu ensimmäiseen tallennuskuvaan
suhteutetusta sensoriajasta mikrosekunteina. Lopullisen MKV:n leimat verrataan
sensorilokiin 0,501 ms toleranssilla Matroskan millisekuntikvantisoinnin vuoksi.
UTC-vastaavuutta tai valotuksen aloitushetkeä ei väitetä todistetuksi.

FIFO on sama deque/Condition-toteutus. Pi:n raakakuville oletusraja on 64 MiB
ja 64 jonotettua kuvaa; `--queue-mib` ja `--queue-frames` rajaavat sen
eksplisiittisesti. Yksi kuva ja metadatan yläraja tarkistetaan ennen aloitusta.
Kuluttajan ja tuottajan työn alla oleva data sekä kamera-/enkooderipuskurit ovat
jonobudjetin lisäksi. Ylivuoto on näkyvä BufferError ja klipin epäonnistuminen.

Lukija-, metadata-, enkoodaus-, kirjoitus- ja finalisointivirheet välittyvät
Fullin nykyiseen tilanhallintaan. Poikkeuspolun close ei hyväksy aktiivista
klippiä. Normaali käyttäjän stop/close, EOF, Ctrl+C tai SIGTERM voi finalisoida
vain hyväksytyn jakson. Resurssien sulut ovat erillisiä ja toistettu close on
turvallinen; loppuun ehtineen virhefinalisoijan kilpailutilanne käsitellään.
Epäonnistumisen alkuperäinen syy säilyy failed-JSONissa ja tarvittaessa
`session.failure.json`:ssa. Mahdollinen `.live.mkv` ja piilotettu sensoriloki
ovat diagnostiikkaa; niitä ei pidä tulkita onnistumisjulkaisuksi.

## Todelliset tulokset

Pi 5, `/opt/rpi/bin/python3` **Python 3.13.13**, NumPy 2.4.3, PyAV 14.2.0,
libcamera v0.8.0+rpt20261104 ja järjestelmän FFmpeg 7.1.5.
Kaappaus ja kirjoitin ovat kokonaan samassa `/opt/rpi`-prosessissa.
`/opt/lab314` Python 3.14.10:n natiivikirjastoja ei tuotu tähän prosessiin.
Lab314 jää erilliseksi scientific-/jälkianalyysiympäristöksi.

Kaikissa laitekokeissa kyseisen kameran sensorimoodi 0, 640×480 RGB888/BGR24,
pyyntö 10 FPS ja automaattivalotus:

| Koe | Tila | Kuvia | Sensorileimoista mitattu FPS |
| --- | --- | ---: | ---: |
| IMX477, kamera 0, 3 s | PASS | 31 | 10,000263 |
| IMX708 NoIR, kamera 1, 3 s | PASS | 31 | 10,000737 |
| IMX477 ja näkyvä preview, 2 s | PASS | 21 | 10,000280 |
| Sama avoin IMX477, klippi first | PASS | 10 | 10,000289 |
| Sama avoin IMX477, klippi second | PASS | 10 | 10,000244 |

31 kuvaa 3 sekunnissa johtuu sensorileimoihin perustuvasta rajauksesta:
myös hieman alle 3 s:n kohdalla saapuva viimeinen kuva hyväksytään. Kuvamäärää
ei pakoteta nimellisen FPS:n perusteella. Kaikki **103 hyväksyttyä kuvaa**
säilyivät järjestyksessä. Lähdeindeksit, sensoriloki, pakettimäärät, PTS:t,
CRC:t, remuksauksen payload-tiivisteet ja lopullisten videoiden täydellinen
dekoodaus läpäisivät. CRC-virheitä ja yli 1,5 nimellisjakson sensorivälien
havaintoja oli 0. Suurin jonohuippu oli noin 1,76 MiB.
Todellista kameran sisäistä hävikkiä ei voi osoittaa pelkillä vastaanotto-ID:illä:
sensorisekvenssi on tuntematon ja tämä erotetaan sovelluksen hävikistä.

Preview näytti 30 kuvaa varsinaisen tallennuksen rinnalla. Kaksi nimettyä
klippiä tallennettiin avaamatta kameraa uudelleen, minkä jälkeen tila oli
CLOSED ja capture_active=false. Ensimmäisen kahden klipin testikomennon liian
varhainen start hylättiin oikein WARMING_UP-tilassa; valmis lähde testattiin
uudestaan. Tämä oli käynnistysajoituksen testirajoitus, ei kaappausvika.

Automaattiset testit:

- **9/9 PASS Pi:llä**: oikea synteettinen FIFO/FFV1/remux/CRC/julkaisu ja
  dekoodattujen pikselien järjestys; lukijavirhe 12 kuvan jälkeen ja ennen
  ensimmäistä kuvaa; virheellinen sensorileima; ylivuoto; enkooderin/kirjoittimen
  virhe; finalisointivirhe ja osadatan säilyminen; toistuva sulku; omistettu
  frame-envelope ja CRC-vaurion tunnistus. 12 kuvan lukijavirhe tuotti
  **0 onnistumisjulkaisua**.
- **17 olemassa olevaa USB-testiä + 8 alitestiä PASS** niobiumilla.
- **2 olemassa olevaa USB-integraatiotestiä PASS**: oikea normaali
  FFV1/MKV/metadata-julkaisu ja eksplisiittisen normaalin stopin vaatimus.
  Käytettiin muuttumattomia FFmpeg 8.1.2 -apubinäärejä; build-vaihe ohitettiin.
  Fyysistä USB-kameraa ei avattu tässä tehtävässä.

## Käyttö ja säilytetty aineisto

Lähdekoodi on niobiumin Scientific Imaging -työpuussa. Pi:n kokeet tehtiin
eristetyllä RAM-kopiolla. `/opt/rpi`, `/opt/lab314`, `/opt/conda`, `/opt/sci`,
installerit ja järjestelmäasetukset jätettiin ennalleen. Pysyvää sovellusasennusta
ei tehty. Valmis lähdearkisto ja videot ovat T9:llä:

`/media/kim/T9/Codex/vrecorder-full-rpi-Wwn3Xmqs/`

Hakemistossa ovat `port-source.tgz` ja tarkistussumma, `hardware-clips.tar`
ja tarkistussumma, `hardware-results.json`, synteettisten ja USB-testien lokit,
sensorimoodit ja kamerakohtaiset ajolokit. [Tiiviit laitetulokset](vrecorder-full-rpi/hardware-20261114.json)
sisältyvät myös kehitysrepositorioon. RAM-aineisto siivotaan vasta arkistoinnin
jälkeen. Pi:n `/tmp`:tä ei oletettu RAM-levyksi.

Lyhyt toistokoe Pi:llä, asentamatta tai muuttamatta Python-ympäristöjä:

```sh
findmnt -T /dev/shm
df -h /dev/shm
REPORT=/media/kim/T9/Codex/vrecorder-full-rpi-Wwn3Xmqs
( cd "$REPORT" && sha256sum -c port-source.sha256 )
VR_SRC=$(mktemp -d /dev/shm/vrec-full-source.XXXXXXXX)
VR_RUN=$(mktemp -d /dev/shm/vrec-full-video.XXXXXXXX)
trap 'rm -rf -- "$VR_SRC" "$VR_RUN"' EXIT
tar xzf "$REPORT/port-source.tgz" -C "$VR_SRC"
export PYTHONDONTWRITEBYTECODE=1 TMPDIR=/dev/shm OPENBLAS_NUM_THREADS=1
for CAMERA in 0 1; do
  /opt/rpi/bin/python3 -B "$VR_SRC/apps/capture/rpi/vrecorder-full-rpi.py" \
    --camera "$CAMERA" --sensor-mode 0 --resolution 640x480 --fps 10 \
    --auto-exposure --preview off --headless --auto-record --duration 3 \
    --output "$VR_RUN/camera-$CAMERA"
done
# Katso record0001.json -> rpi_capture.measured_sensor_fps ja integrity.
# Säilytä halutut tulokset arkistona pysyvälle levylle ennen EXIT-siivoamista.
```

Graafisessa Pi-istunnossa korvaa `--preview off --headless` valinnalla
`--preview on`. Ilman `--auto-record`-valintaa komennot ovat `status`,
`start [NAME]`, `stop`, `preview on/off`, `recording fov/roi` ja `close`.
Odota `status`-tuloksen readiness.state=READY ennen manuaalista startia.
Samalla kameran avauksella voi tehdä useita klippejä. ROI valitaan nykyisellä
`--roi FILE --recording-mode roi` -rajapinnalla.

## Rajaus ja avoimet asiat

- **T9 on exFAT**: se ei tue Fullin metadata-commitin kovia linkkejä.
  Tallennuskohteen pitää tukea nykyistä julkaisumenettelyä (esim. tmpfs/ext4).
  Portti tarkistaa tämän eikä kierrä julkaisulupaa. Pitkiin tallennuksiin
  tarvitaan sopiva pysyvä tiedostojärjestelmä; levyn asetuksia ei muutettu.
- Laitenäyttö koskee lyhyitä 640×480/10 FPS -ajoja. Täysresoluutio,
  pitkäkestoinen kuorma, ROI-rautakoe ja yhtäaikaiset kaksi kameraa ovat
  **NOT RUN**. Muut FPS-moodit pitää testata tarpeen mukaan; pieni FPS-ero ei
  itsessään epäonnistuta klippiä. Ylivuoto tai virheellinen järjestys kyllä.
- Tämä CLI kattaa pysyvän lähteen, start/stop-klipit, keston, sensorileimat,
  FIFO/FFV1/MKV:n, preview'n ja alkuperäisen ROI-käsittelyn. USB Fullin
  camera-program/motion-ohjaus, dynaamiset moodivaihdot ja experimental-v3
  eivät ole CSI-käynnistimessä käytettävissä. Niitä ei muutettu tai korvattu.
- NoIR:n libcamera ilmoitti puuttuvista staattisista sensori-/viivetiedoista.
  Kaappaus ja kontrollien readback läpäisivät; valotuksen alkuleiman semantiikkaa
  ei tämän perusteella väitetä tunnetuksi. Historiallisia ympäristöjä ei päivitetty.

Ensisijainen tavoite on saavutettu: oikea Pi-kamera tuottaa Fullin hyväksymän
FFV1/MKV-tallenteen. Uutta optimointi-, rengaspuskuri- tai C++-vaihetta ei aloiteta.
