# VRecorder Full: Python-rengaspuskuriprototyyppi · 14.11.2026

**Suositus: säilytä nykyinen FIFO.** Tässä kokeessa rengas poisti toistuvat
suuret kohdekuva-allokaatiot lainatusta lähteestä, mutta ei tuonut käytännöllistä
FFV1/MKV-suorituskyky- tai muistietua. Jo omistetulla lähdekuvalla lisäkopio
heikensi puskuritestin läpimenoa noin 42 %. C++-toteutukselle ei ole perusteita.
Tuotannon kaappaus-, storage-, preview- tai julkaisupolkuja ei muutettu.

## Nykyinen Full

`apps/capture/usb/vrecorder/session.py` sisältää seuraavan ketjun:
FFmpeg-kameraomistaja → packet_bridge-demux → Python RecordGate/BudgetQueue →
feeder/FFmpeg tai muxer → live-MKV → nykyinen finalisointi ja eheystarkistukset.

- **Omistus:** FIFOon tulee omistettu, muuttumaton `bytes`-paketti. Jonoon lisätään
  viite; kuluttajan paikallinen viite säilyttää datan jonosta poiston jälkeen.
  NumPy-kuvaslotteja ei kulje nykyisessä tallennusjonossa.
- **Allokaatiot:** `read_exact` kokoaa bytearrayn ja muodostaa bytesin;
  otsakkeen ja payloadin yhdistäminen tekee uuden bytesin. `_send`-silmukan
  `item[offset:]` voi kopioida jäljellä olevan hyötykuorman osittaisissa
  putkikirjoituksissa. Nämä ovat jonon ulkopuolisia kustannuksia.
- **Synkronointi/rajat:** `deque + threading.Condition`, oletuksena 64 pakettia
  ja 16 MiB. Ylitys nostaa välittömästi BufferErrorin ja RecordGate epäonnistuttaa
  klipin. Normaali sulku tyhjentää hyväksytyn jonon; abortti poistaa jonotetut
  paketit. Kuluttajan jo ottama ja tuottajan juuri lukema paketti eivät kuulu
  jonon tavulaskuriin. Wire-paketin 32 MiB katto voi ylittää jonon 16 MiB rajan.
- **Laskurit/leimat:** session `count`, `accepted_packets`, ensimmäinen/viimeinen
  omistaja-PTS ja FIFO-huiput. PTS/DTS/duration tulevat FFmpeg-paketeista;
  aikakanta kuuluu virtaotsakkeeseen. Ne eivät osoita sensorin valotuksen alkua.
  V3:lla on erilliset wire-/owner-/clip-indeksit ja host-vastaanottohavainto.
  Yleistä CSI-sensorisekvenssiä nykyinen Full ei saa.
- **Preview:** erillinen pudottava FFmpeg-haara ja LatestFrame; tallennusjonoa
  ei jaeta preview-kuluttajalle. Yhteinen dekoodaus, värimuunnos ja muistikaista
  voivat silti kuormittaa kaappausta.
- **Mahdolliset pullonkaulat:** dekoodaus/FFV1, putkisiirrot ja yllä kuvatut
  pakettilohkojen kopiot, storage-I/O sekä preview. Ne eivät poistu vaihtamalla
  jonon säiliötä. Työpuun CSI Full -backend puuttuu; Pi:n CSI LE on eri polku.
  Experimental-v3:een ja keskeneräisiin eheyskorjauksiin ei koskettu.

## Prototyyppi ja mittauksen rajat

Uudet tiedostot:

- `apps/capture/usb/vrecorder/ring_buffer_prototype.py`: noin 180 riviä,
  NumPy-slotisto, vapaat/valmiit indeksit, yksi Condition ja yksiselitteiset
  tilat `free → writing → ready → held → free`.
- `apps/capture/usb/tools/benchmark_ring_buffer.py`: yksi erikseen ajettava
  synteettinen vertailuohjelma; ei tuotantovalitsinta tai uutta testikehystä.
- `apps/capture/usb/tests/test_ring_buffer_prototype.py`: 12 omistus-/eheystestiä.
- Mittaus-JSON säilytetään testikoneella.

Slotit ja tavubudjetti tarkistetaan ennen varausta. `put` ottaa lainatusta
NumPy-kuvasta yhden kopion ja metadatasta oman deepcopyn; kuvan kopiointi tapahtuu
lukon ulkopuolella. Yksi tuottaja vahvistaa kuvat FIFO-järjestyksessä.
`get` luovuttaa read-only-näkymän ja käyttöoikeuden; `retain` mahdollistaa toisen
kuluttajan/asynkronisen enkooderin omistuksen. Slotti vapautuu viimeisestä
`release`-kutsusta. Pieniä metadatan ja käyttöoikeuksien olioallokaatioita jää.
Ylivuoto nostaa virheen, sulkee sisäänoton ja säilyttää virheen myös `close`:ssa;
jo hyväksytyt kuvat saa tyhjentää, minkä jälkeen lukija saa alkuperäisen virheen.

**Omistussopimus:** jokaisen kuluttajan on säilytettävä käyttöoikeus niin kauan
kuin sen ndarray-näkymää käytetään. Python ei peruuta käyttöoikeuden vapauttamisen
jälkeen ulos vuotanutta ndarray-viitettä. Asynkronisessa enkooderissa vapautus
vaatii todellisen valmistumis-/kopiointitakuun. Benchmarkin os.write on kopioinut
kaikki tavut putkeen ennen vapautusta. Metadata on pieni, read-only-sopimuksella
käsiteltävä snapshot; slotiston tavubudjetti ei kata metadatan, kameran, preview'n
tai enkooderin muistia. 8 slottia on 640×480 BGR24:llä 7,03 MiB,
IMX477:n 4056×3040:llä 282,22 MiB. Täysi 8 GiB Pi-sovellus ei saanut laitehyväksyntää.

FIFO-vertailu käyttää **oikeaa BudgetQueue-luokkaa** ja raakakuvan nbytes-painon
antavaa sovitinta. Lainattu lähde kopioidaan FIFOlle omistetuksi taulukoksi;
jo omistettu lähde voidaan jonottaa sellaisenaan. Rengas kopioi myös jälkimmäisen.
Molempien yhteinen benchmarkin BoundedSemaphore rajaa jonotetut **ja kuluttajalla
olevat** kuvat samaan N slotin budjettiin. Se ei muuta tuotannon FIFOa.
`throughput`-tila odottaa kapasiteettia pysäytettävällä synteettisellä lähteellä;
`fail`-tila keskeyttää täyttymiseen. Odotus ei ole näyttö kameran kyvystä pysähtyä.

Tallennusvertailu sisältää raakakuvan kopion/jonon, putken, FFV1 level 3:n,
BGR0:n ja MKV:n sulkemisen. Molemmilla on sama lähde, encoder threads=1 ja
asetukset. Kaikki tuloskuvat dekoodattiin ja verrattiin alkuperäisiin pikseleihin
ja ID-järjestykseen; myös PTS:t tarkistettiin (MKV:n 1 ms kvantisointi huomioiden).
Se on **synteettinen raakasyötevertailu**, ei nykyisen MJPEG-pakettipolun tai
tuotannon finalisointi-/julkaisumoottorin läpimenomittaus. Rawvideo-syöte tuottaa
CFR-PTS:t; alkuperäinen metadata testataan erikseen muuttumattomana. Tämä
harness ei todista vaihtelevan sensorileiman säilymistä lopulliseen MKV:hen.

## Mitatut tulokset: niobium, x86_64

Ryzen 9 9950X, Python 3.14.10, NumPy 2.5.4, tallennuskokeissa FFmpeg 9.0.2.
Kolme parittaista toistoa, vuorotteleva ajojärjestys, 8 slottia, 640×480 BGR24.
Luvut ovat mediaaneja. Mikrotestit ovat lyhyitä ja työasema jaettu; pieniä
eroja ei tulkita vakaiksi eduiksi. JSON sisältää kaikki toistot ja vaihtelun.

| Mittaus | FIFO | Rengas |
| --- | ---: | ---: |
| Vain puskuri, lainattu lähde, 10 000 kuvaa: kuvaa/s | 47 339 | 48 198 |
| Sama: Python CPU, % yhdestä ytimestä | 130,5 | 136,7 |
| Sama: Python peak RSS, MiB | 138,8 | 143,0 |
| Sama: suuret kohdekuva-allokaatiot | 10 000 | 1 slotisto |
| Sama: Pythonin eksplisiittiset pikselikopiot, GB | 9,216 | 9,216 |
| Omistettu lähde: kuvaa/s | 52 300 | 30 319 |
| Omistettu lähde: pikselikopiot lähteen muodostus mukaan lukien, GB | 9,216 | 18,432 |
| FFV1/MKV, 120 kuvaa, syöttö 60 FPS: kirjattuja kuvia / seinäkellosekunti | 59,54 | 60,02 |
| Sama: Python CPU / Python peak RSS, % / MiB | 1,34 / 129,0 | 1,25 / 133,7 |
| FFV1/MKV, syöttöä ei tahdisteta: kirjattuja kuvia/s | 81,75 | 81,38 |
| Sama: Python CPU / Python+enkooderi CPU, % | 1,85 / 105,2 | 1,88 / 105,4 |
| Sama: Python / enkooderi peak RSS, MiB | 133,3 / 126,2 | 133,6 / 126,7 |
| Sama: täyden budjetin odotuskertoja / odotusta yhteensä, ms | 112 / 1 150 | 112 / 1 157 |

Lainatun lähteen puskurin FPS-vaihteluvälit olivat FIFO 46 251–53 385 ja
rengas 45 940–54 685: pieni mediaaniero jää vaihtelun sisään. 60 FPS:n
tallennuksessa kummankin vaihteluväli oli 59,54–60,02. Enkoodattu aikajana oli
noin 60 FPS, mikä on eri suure kuin seinäkelloläpimeno. Lähdeleimaväli oli
16,666667 ms ja dekoodatun MKV:n väli 16/17 ms. Host-toimitus- ja kuluttajavälien
min/mediaani/p95/max kirjataan erikseen JSONiin. CPU voi ylittää 100 % usean
säikeen/prosessin vuoksi; erillisiä RSS-huippuja ei lasketa samanaikaiseksi summaksi.
Kaikissa 12 tallennusajossa kaikki 120 kuvaa varmistettiin pikselitasolla.

Ylikuormakoe: 200 FPS:n lähde, kuluttajalle 10 ms lisäviive, 4 slottia.
Kaikki 6 ajoa päättyivät odotetusti eksplisiittiseen FAIL/BufferErroriin:
1 hylätty tarjous, loput aloittamattomat kuvat raportoitu, hyväksytyt kuvat
luettiin loppuun. Ei hiljaista pudotusta tai väärää PASSia. Lisäksi kahdessa
200 kuvan lähdeaukkokokeessa tunnistettiin 11 tarkoituksellista lähde-ID-aukkoa
ja **0 puskurissa kadonnutta hyväksyttyä kuvaa**. Luvut ovat simuloituja,
eivät fyysisten kameroiden hävikkimittauksia.

Testit: **12 uutta testiä PASS**, lisäksi **17 nykyistä Full-testiä + 8 alitestiä
PASS**. Tarkistettiin myös nykyisen BudgetQueuen rajat, paketit/PTS/manifesteja,
normaali portin elinkaari ja nykyinen FFV1/MKV-seek/CRC-tarkistus. Native-binäärejä
ei rakennettu uudelleen. Kaikkien ennestään olemassa olleiden tarkastelualueen
lähde-/testi-/binääritiedostojen sisältötiivisteet varmistettiin muuttumattomiksi.

Päätökseen on riittävä näyttö: lainatun kuvan esivaraus vähentää allokaatioita,
mutta nykyinen paketti-FIFO tekee jo viitesiirron. FFV1-kokeen Python-osuus on
pieni ja putki/enkoodaus rajoittaa läpimenoa. Rengasta ei kytketä tuotantoon,
eikä C++- tai uutta optimointikierrosta aloiteta.

## Toistaminen

Niobiumilla käytä NumPy-ympäristöä ja valitse FFmpeg/FFprobe eksplisiittisesti,
jos haluat samat versiot. Kokeet tehdään peräkkäin, jotta ne eivät kuormita toisiaan.

```sh
PY=${CONDA_PREFIX}/bin/python
BENCH=apps/capture/usb/tools/benchmark_ring_buffer.py
FF=${CONDA_PREFIX}/bin/ffmpeg
FP=${CONDA_PREFIX}/bin/ffprobe
findmnt -T /tmp
df -h /tmp
WORK=$(mktemp -d /tmp/vrecorder-bench.XXXXXXXX)
trap 'rm -rf -- "$WORK"' EXIT
export PYTHONDONTWRITEBYTECODE=1
"$PY" -B "$BENCH" --frames 10000 --output "$WORK/borrowed.json"
"$PY" -B "$BENCH" --source owned --frames 10000 --output "$WORK/owned.json"
"$PY" -B "$BENCH" --mode record --frames 120 --paced --ffmpeg "$FF" --ffprobe "$FP" --output "$WORK/record-paced.json"
"$PY" -B "$BENCH" --mode record --frames 120 --ffmpeg "$FF" --ffprobe "$FP" --output "$WORK/record-throughput.json"
# Odotettu exit 1: JSONissa eksplisiittinen ylivuoto, ei onnistunut tallennus.
"$PY" -B "$BENCH" --policy fail --paced --fps 200 --consumer-ms 10 --slots 4 --frames 100 --output "$WORK/overflow.json"
"$PY" -B "$BENCH" --source-gap-every 17 --width 160 --height 120 --frames 200 --repeats 1 --output "$WORK/gaps.json"
# Kopioi pienet JSON-raportit haluamaasi pysyvään hakemistoon ennen EXIT-siivoamista.
```

Raspberry Pi 5 8 GiB: **NOT RUN**. Sama kameraton koe voidaan ajaa lähdecheckoutissa
`PY=/opt/lab314/bin/python` ja jokaisessa komennossa `--tmp-root /dev/shm`.
Tarkista ensin `findmnt -T /dev/shm; df -h /dev/shm` ja tallenna JSONit T9:lle.
Älä oleta Pi:n `/tmp`:tä tmpfs:ksi. Slotiston oletusbudjetti on 256 MiB,
sallittu yläraja benchmarkissa 512 MiB. 8 täyskoon IMX477-slottia vaatii
`--max-mib 512`; aloita pienemmällä resoluutiolla. Videokoe tarkistaa
kapasiteetin ja hylkää yli 512 MiB:n tai yli puolet vapaasta tilasta vaativan
arvion. Tilapäinen video poistuu TemporaryDirectoryn kautta myös poikkeuksessa.

Fyysisen Linux USB Full -vertailutason komento, **NOT RUN tässä tehtävässä**:
varmista ensin ARM64-native-apureiden FFmpeg-ABI ja kameran ilmoittama moodi.
Valitse DEVICE, W, H ja FPS oman laitteen todellisista tiedoista.

```sh
v4l2-ctl -d "$DEVICE" --list-formats-ext
/opt/lab314/bin/python apps/capture/usb/vrecorder-usb.py \
  --device "$DEVICE" --width "$W" --height "$H" --fourcc MJPG --fps "$FPS" \
  --auto-record --duration 10 --headless --preview off --output "$SESSION"
```

SESSION on uusi tarkoitukseen varatun levyn hakemisto; arvioi videolle vapaa
kapasiteetti etukäteen. Tämä mittaa nykyisen Fullin FIFO-polkua. Prototyypille
ei ole tuotannon kameravalitsinta. CSI Full -ring/FIFO-laitemittausta ei voi
väittää tehdyksi tämän rajauksen sisällä. USB-PTS-aukko yksin ei todista sensorin
tarkkaa kuvahävikkiä: kamera-/ajuritoimitus ja sovelluksen hyväksyntähävikki on
raportoitava erillisinä, tarvittaessa kameran sekvenssi tuntemattomaksi.
