# Windows VRECORDER Light Edition – Milestone 2: FOV/ROI

13.10.2026. **M2:n kameraton toteutus ja validointi. Windows-laitteistohyväksyntä edelleen NOT RUN.**

## 1. Tulos ja rajaus

LE lataa nykyisen erillisellä skriptillä tuotetun roi.jsonin, validoi sen lähdekoon/alignmentin, näyttää resurssin tilan ja tallentaa valitun FOV:n tai täsmällisen ROI:n. Uutta ROI-schemaa, editoria, config-järjestelmää tai Linux-runtimea ei tehty. Preview kuuluu M3:een, kontrollien soveltaminen ja todellinen Windows/DirectShow/NTFS-hyväksyntä M4:ään.

## 2. Tiedostot

Muutettu:

- `apps/capture/usb/vrecorder/le.py`: spatial-valinta, idle-admission, clipin geometry snapshot, output crop ja recorded-geometry-check.
- `apps/capture/usb/vrecorder/le_cli.py`: CLI/config-valinta, recording/ROI-komennot ja startup-summary.
- `apps/capture/usb/tests/test_vrecorder_le.py`: yksi namespace-testi päivitetty M2-contractiin. Missing-ROI-pyyntö hylätään nyt oikealla Recorderilla mockin sijaan; 60 M1-testiä säilyvät. Muita vanhoja testejä ei muutettu.

Lisätty:

- `apps/capture/usb/vrecorder/le_spatial.py`: pieni LE-owned resource snapshot; ei shared-geometry-kopio.
- `apps/capture/usb/tests/test_vrecorder_le_roi.py`: 45 kohdennettua M2-testiä.
- Tämä `docs/architecture/VRECORDER_WINDOWS_LE_MILESTONE2_ROI_IMPLEMENTATION.md`.

Entrypoint ja le_process.py pysyvät muuttumattomina. Ei C/build-, Git-, release-, asennus- tai hardware-toimia.

## 3. Yhteisten helperien käyttö

`config_discovery.select_roi(video=True)` hoitaa nearest WD/P/GP-resurssin, explicit override -polun, schema-/bounds-tarkistukset sekä EXACT / RELATIVE_RESOLVED / NOT_FOUND / UNAVAILABLE_INCOMPATIBLE / INVALID -tilat. Sen sisäinen `compatible_roi` sallii eri lähdekoon vain olemassa olevan `relative_enabled=true`-opt-inin avulla. Shared mapping käyttää rationaalisia suhteita ja lähintä integer-pikseliä, puolikkaat ylöspäin; tämä on eksplisiittinen resolution mapping, ei alignment-rescue. Alkuperäinen ja resolved document säilyvät metadatassa. Pariton resolved geometry hylätään.

`roi_common.validate_roi` validoi inclusive x1/y1-konvention, positiiviset mitat ja boundsin. `roi.bounds` ja `Spatial` validoivat resolved source-size-geometrian ja vaativat **x0, y0, width, height kaikki parillisiksi**. `Spatial.load` käyttää kopiota eikä grow/shrink/round-korjausta. `crop_filter` tuottaa nykyisen exact-suodattimen. Näitä yhteisiä moduuleja ei muutettu.

LE lukitsee resurssin ladatuksi snapshotiksi; tiedoston muuttuminen myöhemmin ei muuta clipin geometrya. Alkuperäisen dokumentin lukuvaiheessa tarkistetaan lähteen SHA:n ja dokumentin yhdenmukaisuus; ristiriita hylätään, ei yhdistetä kahden revision provenancea.

## 4. Valinta ja käyttö

CLI:

```powershell
python vrecorder_le.py -i --recording-mode roi --roi C:\experiment\roi.json --output C:\experiment\recordings
python vrecorder_le.py -i --recording-mode fov --output C:\experiment\recordings
```

Nykyinen video.json edelleen: schema_version `1.0`, program `vrecorder-usb.py`, settings.recording.view = `fov`/`roi`, settings.recording.roi = resurssipolku. Polku ratkaistaan config-dokumentin hakemistosta. CLI ohittaa vastaavan config-kentän; ilman explicit resourcea nearest roi.json voittaa. camera.json/video.jsonin GP→P→WD-discovery ei muutu. Ei le_roi.jsonia.

Komennot:

```text
recording fov
recording roi
roi show
roi load FILE
status
start [duration SECONDS]
stop
close / exit / quit
```

`roi load` hyväksyy myös välilyöntejä sisältävän polun ja ympäröivät lainausmerkit. Resurssi validoidaan ennen nykyisen valinnan korvausta. Epäkelpo lataus/ROI-valinta säilyttää aiemman tilan. FOV toimii ilman kelvollista ROI:ta; startup/status näyttää puuttuvan/invalid/incompatible-resurssin syyn eikä keksi cropia.

Valinta ja reload sallitaan vain idle UI-periodissa: IDLE tai onnistuneen clipin COMPLETED_WITH_INTEGRITY_WARNINGS. STARTING/RECORDING/FINALIZING hylkäävät myös same-value-valinnan. FAILED/CLOSED eivät salli muutoksia. Aktiivinen komento ei stoppaile, splitkaa tai reopenaa kameraa. Stop-finalisoinnin jälkeen seuraavan clipin view voidaan valita normaalisti.

## 5. FFmpeg ja geometria

Source argv säilyttää täyden lähdekoon ja requested format/FPS:n. Output-only `-vf crop=w:h:x0:y0:exact=1` lisätään ennen FFV1-enkoodausta vain ROI-moodissa; FOV:ssä ei crop-suodatinta. Ei recording-scalea, fps-filteriä, output-r:ää tai nominal-setpts-gridiä. FFV1 v3/slicecrc, passthrough timestamps, encoder timebase ja Matroska säilyvät.

Negotiated input diagnostic verrataan edelleen **source modeen**. Final FFprobe geometry verrataan clipin snapshotin **recorded geometryyn**, ROI w/h tai FOV source W/H. ROI-outputin koko ei esitä kameran neuvoteltua lähdekokoa. Epäkelpo final output geometry on hard failure, private evidence säilyy eikä normaalia julkaisua tehdä.

## 6. Metadata ja provenance

`spatial` sisältää:

- recording_mode, source_width/height, recorded_width/height;
- roi: nykyinen resolved shared-schema-document inclusive x0/y0/x1/y1/width/height;
- crop_bounds ja roi_coordinates;
- roi_resource.status/source/reason, source.path/sha256, original_roi ja resolved_roi;
- validation = VALIDATED_FULL_FOV / VALIDATED_EXACT_CROP;
- crop_filter = null / täsmällinen suodatin.

Alkuperäisiä camera/config/source/hash/controls/PTS/integrity/status-kenttiä ei poisteta. FOV-moodissa mahdollinen ROI on configured resource, ei merkki rajatusta videosta: recording_mode, crop_filter ja recorded dimensions yksilöivät toteutuneen valinnan. Snapshot kirjataan jo startissa, joten myös failure-evidence voi tunnistaa pyydetyn rajauksen.

Nykyinen playback reader hyväksyy molemmat moodit, säilyttää source_spatial-tiedot ja lukee packet-derived .pts:n. Linux-only persistent-owner/gate/sequence-kenttiin ei lisätty keksittyjä arvoja.

## 7. PTS, finalisointi ja julkaisu

M1:n remux, SHA/payload comparison, read-only decode, mandatory packet-derived .pts, no-overwrite reservation/link-julkaisu ja JSON-last completion marker säilyvät. ROI ei muokkaa timing-algoritmia. Containerin mitattu time_base on testissä 1/1000: dokumentoitu 1 ms Matroska-kvantisointi; fixture-pisteet osuvat tähän tarkasti, FOV/ROI-erolle ei tarvittu lisätoleranssia.

Todellinen synteettinen FFmpeg-source tuottaa suhteelliset packet-PTS:t **0, 100, 100, 500, 600, 700 ms**. Sekä FOV että ROI julkaisevat kuusi FFV1-pakettia ja kuusi samansisältöistä .pts-riviä. Duplicate PTS säilyy, 400 ms gap säilyy, measured FPS tulee (N−1)/spanista. Source-testi rakentaa tarkoituksella epätasaiset PTS:t; tuotannon recording-command ei rakenna nimellistä aikajanaa. Live/candidate count/relative PTS/payload-SHA säilyvät.

Exact missing frames on edelleen null ilman sequencea. PTS on packet/container-timing, ei sensor exposure-start. Reduced CRC-verification pysyy näkyvänä COMPLETED_WITH_INTEGRITY_WARNINGS-statuksena, ei fake CLEAN. ROI decoder-warning julkaisee normaalit MKV/PTS/JSON/log-artifactit; hard geometry/finalization/publication-virheet pysyvät hard failureina. Ei frame-repairia, droppingia tai interpolationia.

## 8. Pikselitesti ja testitulokset

Deterministinen NV12-kuva: luma = (x+3y) mod 256, interleaved chroma tunnettu vakio. ROI x0=32,y0=24,w=32,h=24 päättyy source 64×48:n oikeaan/alimpaan pikseliin. Oikea LE-command-builder + FFmpeg + FFV1 + decode-to-NV12 todentavat koko luma/chroma-alueen tavut, output(0,0)=source(32,24) ja output(31,23)=source(63,47). RGB-väriavaruusmuunnoksista ei oleteta identtisyyttä.

Annettu M1-baseline: **1136 passed + 242 subtests**, LE **60 passed**. Tätä lähtö-full-countia ei mitattu uudelleen ennen muutoksia. M2:n vanhat 60 testit ajettiin uusien rinnalla.

Kohdennettu tulos: **105 passed, 6.38 s**, joista M1 60 ja M2 45. Ei skippejä. Coverage: invalid JSON/schema/inclusive/source/bounds/zero/odd, explicit relative opt-in ja odd resolved rejection, nearest/explicit discovery, CLI/config precedence, valid-state preservation, idle-only admission, real active clip rejected mutations, seuraava ROI-clip, exact filter/pixels/output/source geometry, packet counts/duplicates/gaps, metadata/playback, reduced warnings ja no-overwrite.

Ensimmäinen focused invocation lab-rootista kaatui collectioniin puuttuvan package import rootin vuoksi (2 collection erroria, 0 testejä suoritettu). Korjattiin työskentelyhakemisto isolated USB stageen. Ensimmäinen varsinainen ajo: 100 passed / 1 failed, 5.10 s; rawvideo-fixture ilmoittaa tbr eikä negotiated-input fps, joten se ei sovellu M1:n input-negotiation-verifieriin. Pixel-fixture muutettiin käyttämään oikeaa output command builderia ja probe/decodea suoraan; erillinen lavfi Recorder integration testaa negotiated source vs recorded geometryn. Verifieriä ei heikennetty. Korjattu focused 101 passed, 5.13 s; lopullinen laajennettu 105 passed yllä. Sama fixture-virhe toistui kerran ennen testimuutoksen valmistumista. Ei tunnettua tuotantobugia peitetty testimuutoksella.

Koko isolated-stage-regressio: **1181 passed, 242 subtests passed, 189.93 s**. Kaikki 1076 aiempaa Linux-testiä, 60 M1-testiä ja 45 M2-testiä läpäisivät. Ei epäonnistumisia eikä skippejä tässä lopullisessa full-ajossa.

Full regression käyttää samaa ulkoista prebuilt-native-harnessia kuin M1: se estää täsmälleen protected native/build.sh:n setup-kutsun ja tarkistaa valmiiden packet_bridge/ffv1_crc-binäärien SHA:t. Varsinaiset Linux/native/session-testit suoritetaan olemassa olevilla binääreillä; testejä ei muuteta/skippata. Tämä on **prebuilt-native regression**, ei fresh-build acceptance. PATH alkaa mamba py314-opencv5-cuda/bin, Python 3.14.7, FFmpeg/FFprobe 8.1.2; ei system-FFmpeg-fallbackia. Bytecode/cache kirjoitus pois käytöstä.

## 9. Suojattu puu

Ennen muutoksia SHA-256-manifesti **183 ennestään olemassa olevalle repository-tiedostolle** (.git/cache/bytecode pois; native-binäärit mukana). Tarkistus ennen promotionia: 0 muutosta, 0 poistoa. Toteutus valmisteltiin ja testattiin erillisessä lab-stage-kopiossa. Promotion sallii vain kolme yllä mainittua LE/test-tiedoston päivitystä ja kolme lisäystä. Kaikki muut preexisting tiedostot suojataan SHA-tarkistuksella ennen/asennuksen jälkeen.

Lopputarkistus: **180/180 suojattua preexisting tiedostoa muuttumattomia**, 0 poistoa. Kolme tarkoituksellista muutosta ovat le.py, le_cli.py ja yksi M1-testin namespace-adaptation; kolme lisäystä ovat le_spatial.py, uusi ROI-testimoduuli ja tämä raportti. Linux runtime/shared ROI/C/native binaries säilyivät hash-identtisinä. Promootion skripti tarkistaa tämän ehdon ennen ja jälkeen kirjoituksen; manifest comparison on evidence-hakemistossa.

Evidence: `${EVIDENCE_ROOT}/windows-le-m2/`: manifestit, diff/protection comparison ja focused/full lokit. Ei Git-committia eikä pushia.

## 10. Rajoitukset ja M3-liitospiste

Windows hardware, DirectShow driver, oikea kameran timestamp-käyttäytyminen, controls/readback, Job Objects ja NTFS-lock/publication ovat **NOT RUN**. Linux synthetic FFmpeg-validointi ei korvaa niitä. Controls edelleen unknown/not-applied M1-contractin mukaan, manual request hylätään. Ei previewtä, ROI-editoria, program/phase/trigger/motionia, runtime automaattisia FPS/ROI-siirtymiä, persistent packet gatea, full CRC mapia tai RPi-porttausta.

M3:n seuraava rajattu työ: Preview Kyllä/Ei ja FOV myös ROI-tallennuksen aikana yhdestä FFmpeg-ownerista. Source args ja output crop ovat erilliset; split lisätään **ennen recording cropia**, preview saa full FOV:n. Clip spatial snapshot tarjoaa saman source-coordinate geometryn myöhemmälle display-only outline-overlaylle. Previewn scale/throttle/FIFO/drop-isolation eivät saa muuttaa recording count/PTS/payloadia. Yleistä filtergraph-frameworkia ei toteutettu M2:ssa. M3:aa ei aloitettu.
