# Linux VRECORDER LE — release finalization

14.10.2026. Linux/V4L2 LE:n ohjelmistototeutus valmis. Sama Python Recorder,
FFV1/MKV, packet-PTS, exact ROI, preview-transport ja transactional publication
palvelevat DirectShow- ja V4L2-lähteitä. Ei uutta tallennusengineä.

## Valmiustilat

| Tunniste | Tulos |
|---|---|
| LINUX_LE_SOFTWARE_READY | YES |
| LINUX_LE_HARDWARE_VALIDATED | NO — **HARDWARE ACCESS BLOCKED** |
| ARM64_HARDWARE_VALIDATED | NO — NOT RUN |
| WINDOWS_LE_REGRESSION_STATUS | PASS — kaikki 224 aiempaa LE/smoke-testiä mukana vihreässä ajossa |

Ohjelmistovalmiudelle ei ole jäljellä tunnettua estettä. Fyysisen Linux-kameran
moodi/kontrolli/GUI/timing-validointia ei väitetä tehdyksi. Repositoryn yleinen
lisenssi- ja julkaisuarvio on erillinen asia, eikä tämä raportti anna commit/tag/push-valtuutusta.

## Lähtötila ja baseline

Työ tehtiin vain scientific-imaging-repositoryssä. Haara `master`, HEAD
`8810f26af194bc3fa9cc498f2623972a206566b2`; työpuu oli alussa puhdas.
Aiempi [Windows release report](WINDOWS_LE_RELEASE_FINALIZATION_REPORT.md)
luettiin kokonaan. Sen unborn-tila on historiallinen tieto edellisestä passista;
nykyinen Git-tila tarkistettiin erikseen. Windows-lähteitä ei tuotu uudelleen.

Authoritative Windows-baseline: 1300 testiä +242 alitestiä PASS, focused 224 PASS.
Ennen koodimuutoksia ajettiin focused-baseline: **224 PASS /35.31 s**.
Ensimmäinen kutsu repojuuresta tuotti viisi import/collection-virhettä; oikea
USB-paketin työhakemisto korjasi ajoasetuksen. Baselinea tai vanhoja testejä ei muutettu.
SHA-256 ennen-manifesti kattoi 195 aiempaa tiedostoa, myös olemassa olevat native-binäärit.

## Arkkitehtuuri ja reuse

Uusi pieni `vrecorder/le_linux.py` omistaa Linux-lähdeargumentit, LE:n Linux-discovery-
rajauksen, input-diagnostiikkaparserin ja shared-kontrollien lifecycle-kytkennän.
Se ei omista streamia, scheduleria, native-helperiä tai rinnakkaista recorderia.

Reuse muuttamattomista komponenteista:

- `camera_shared.backends.usb.camera_usb`: capture/metadata-node-erottelu,
  fyysinen deduplikointi, by-id/serial-identiteetti, diskreetit moodit ja capabilityt.
- `CameraControls`, `control_names`, shared exposure quirks; fixed_fps-opt-in säilyy.
- `vrecorder.config`: puhtaat select_camera/load_settings/prepare_controls-helperit.
- Nykyinen `le_spatial`, shared ROI-schema/crop-validointi, `le_preview`, HighGUI-
  eristys, rajattu latest-frame/FIFO, `le_process`-supervisio.
- Nykyinen LE-finalisointi, puhtaat packet-manifest/PTS-helperit sekä config foundation.
- Linux-smoke käyttää Windows-smoken alustariippumattomia artifact/PTS/pump/preview-
  tarkistuksia. Windows-smoke itse ei muuttunut.

Linux Fullin Session/TransitionEngine/readiness/program/PTS/integrity/preview-
toteutuksia ei muutettu. Shared API:t eivät muuttuneet. LE ei käynnistä eikä rakenna
packet_bridge- tai ffv1_crc-apuohjelmia. Ei CUDA- eikä x86-riippuvuutta.

## V4L2-discovery ja moodit

Shared discovery erottaa videon metadata-nodesta ja deduplikoi saman fyysisen
kameran nodet. `--device` (myös by-id), `--camera-key` ja `--serial` ovat explicit
valitsimia. Ei `/dev/video0`-oletusta eikä friendly-name-fallbackia.
Konflikti/epäselvyys/tukematon tai saavuttamaton kamera hylätään näkyvästi.
Ennen jokaista oikeaa owner-openia tarkistetaan device/key sekä saatavilla oleva
serial/path-identiteetti: kierrätetty device-polku ei hiljaa vaihda kameraa.

Vain ilmoitetut diskreetit MJPG/H264/YUYV/UYVY/NV12 moodit ovat valittavissa.
Continuous/stepwise-moodia ei interpoloida. CLI säilyttää fractional FPS:n desimaalina;
Mode/API hyväksyy Fractionin. Jaetun v4l2-ctl-listauksen ilmoitustarkkuutta ei
väitetä tarkaksi sensorikelloksi.

Input on `-f v4l2 -input_format ... -video_size ... -framerate ... -i SELECTED_DEVICE`.
FFmpegin Input #0 -diagnostiikasta tarkistetaan codec, koko, raw pixel format ja FPS.
MJPG/mjpeg, YUYV/rawvideo-yuyv422 sekä vastaavat todelliset aliasmuodot hyväksytään.
FourCC-hex ei ole geometria; myöhemmät Input/Output-rivit eivät korvaa ensimmäistä
lähdettä. Windowsin verrattu regex säilyi. FPS-diagnostiikan olemassa oleva 0.005 fps
tekstitarkkuusraja ei ole suorituskykyhyväksynnän toleranssi.

## Kontrollit ja metadata

Linuxin CLI: `--auto-exposure`, `--exposure MS`, `--gain N`, `--ct K`, `--auto-wb`.
Valotuksen pyydetty sekä shared-mappingin tuottama arvo validoidaan frame-periodiin
ennen writeä. Exposure-argumentin tekstityyppi korjattiin floatiksi.
Shared UVC:n absolute-exposure-yksiköt ja capability-guardattu LifeCam-mapping
säilyvät; tuntemattoman vendor-kontrollin yksiköitä ei arvata.

Kontrollit valmistellaan ilman writejä, sovelletaan ennen kutakin owneria ja
luetaan takaisin streamin ollessa käynnissä. Vaaditun readbackin muutos/puuttuminen
on näkyvä hylkäys. Jos lyhyt lähde ehtii päättyä ennen live-readbackia, jälkikäteen
luettua tilaa ei kutsuta stream-verifiediksi. Puuttuva automaattinen AE/AWB tuottaa
warningin/unknown-tilan, ei väitettä sovelletusta tilasta. Tukematon manuaalinen
pyyntö hylätään. Kontrollit ovat asetuksia, eivät mitattua sensorin integraatioaikaa.

Clip-JSONin backend on `linux-le-v4l2`; Windowsin `windows-le` säilyy.
Kontrollien requested/native-requested/pre-open/live-readback, mapping/notices ja
verification-status tallentuvat. Julkaistun kontrollisnapshotin kopiointi estää
idle-previewn uudelleenavauksen muuttamasta valmiin clipin runtime-resultia.
Config-provenance, mode, spatial/ROI, preview, PTS ja integrity pysyvät olemassa
olevassa samassa metadata-contractissa.

## CLI, ROI, preview ja cleanup

Sama `vrecorder_le.py` valitsee DirectShow/V4L2-polun alustasta. Vanhoja Windows-
komentoja ei poistettu. Linux Fullin `vrecorder-usb.py` on koskematon.

FOV ja tarkka ROI, idle-preview sekä FOV-preview FOV/ROI-recordingin aikana käyttävät
samaa LE-corea. Crop säilyttää source-koordinaatit; recording-resizea ei lisätty.
ROI outline on GUI-only. FFV1:n olemassa oleva pixel-format-konversio säilyy.
Recordingilla on yksi FFmpeg-camera-owner; preview splitataan siitä. Idle-handoff
on peräkkäinen reopen, ei väite Fullin persistent ownerista tai startup-warm-upista.
Preview-window/consumer failure eristyy tallennuksesta. Headless toimii ilman GUI:ta.

Linuxissa FFmpeg saa oman prosessiryhmän. SIGINT/SIGTERM käsitellään LE:n
normaalina rajattuna cleanup/finalizationina; SIGTERM ei keskeytä commitia keskeltä.
Close-virhe ei enää jää tavallisen komennon rejection-looppiin, ja cleanup-virhe
palauttaa nonzero-koodin. Windows Job/Object-koodi ja sen spawn-flags säilyivät.
Varsinaiset SIGINT/SIGTERM-prosessitestit varmistavat julkaisun ja childin reapingin.
Forced termination pysyy hard failurena, ei onnistuneena warning-clipinä.

## PTS ja integrity

PTS kirjoitetaan edelleen finalisoidun videon video-paketeista. Ei FPS:stä
syntetisoituja aikoja, frame duplicationia, aukkojen puristamista tai sensor-time-väitettä.
JSON erottaa requested_mode, verified_source_mode ja timing.measured_fps.
Smoke tarkistaa packet/sidecar/metadata-countin ja first/last/min/median/max intervallit,
duplikaatit sekä gap-alertit. Exact missing-frame-count pysyy nullina.

SHA-vertailu, FFV1/MKV, read-only decode, no-overwrite ja JSON-last-julkaisu säilyvät.
Alennettu native CRC-localization näkyy integrity-warningina; ei parity-väitettä Fulliin.
Corruption ei yksin estä käyttökelpoisen clipin publicationia. Hard source/structure/
I/O/commit-failure säilyttää `.pending`-evidenssin ja estää väärän successin.

## Lisätyt regressiot ja tulokset

Uusi `tests/test_linux_le.py`: **61 parametrisoitua testiä**. Kattaa V4L2-discoveryn,
metadata-filterin, fyysiset duplikaatit, stable selectionin, fractional FPS:n ja viisi
format-mappingia; realistiset MJPEG/H264/YUYV/UYVY/NV12 input-logit, strict mismatchit,
input/output/FourCC-fencen ja source/preview-drop-erottelun; exposure/native-frame-period-
validoinnin, LifeCam-reusen, unsupported/control-readback-failuren ja no-write preflightin.

Todellinen synteettinen FFmpeg kattaa FOV, ROI+preview, peräkkäiset clipit, packet-PTS,
manual/timed stop, ennenaikaisen source EOF:n, evidence retentionin ja child cleanupin.
Mukana oikeat CLI-aliprosessit SIGINT/SIGTERM-signaaleilla, close failure exit,
immutable controls-snapshot, device-identity fence sekä smoke BLOCKED/NOT RUN -tulkinta.
Vanha 224 testin kokonaisuus kattaa lisäksi preview-window/pipe/FIFO-failure isolationin,
exact crop pixels, PTS-gapit, finalisointi-/publication-faultit ja Windows-CLI/parserin.

| Ajo | Tulos | Kesto |
|---|---|---|
| Ennen muutoksia LE/Windows baseline | 224 PASS | 35.31 s |
| Viimeinen focused Linux + olemassa oleva LE/Windows/smoke | **285 PASS**, 0 FAIL, 0 SKIP | **45.94 s** |
| Koko saatavilla oleva repositoryn automaattinen suite | **1361 PASS +242 subtests PASS**, 0 FAIL, 0 SKIP | **236.73 s** |
| Linux smoke preflight-only | Ympäristö/publication/synteettinen graph onnistui; hardware A–I NOT RUN | Lyhyt, ei laiteavausta |
| CLI --help | PASS | Ei kameraa |

Kaikki repositoryn testit sijaitsevat USB-paketissa. Täysi ajo tehtiin sen juuresta
`pytest --rootdir=. -q -p no:cacheprovider -p le_m1_prebuilt`.
Sama ennestään olemassa oleva read-only prebuilt-harness varmisti native-binäärien
hashit ja korvasi vain build.sh-kutsun; native-testit ajettiin eikä niitä skipattu.
LE-focused ei tarvitse tätä harnessia eikä native-buildia.

Väliajojen löydökset: väärä testityöhakemisto korjattiin; 271 PASS/1 FAIL osoitti
exposure-argumentin tyyppivirheen. Cleanup-fault-testin jumi johti sulkuvirheen
fataaliin käsittelyyn; kyseinen keskeytetty väliajo ei ole hyväksyntänäyttöä.
Thread-fixtuurin stdin-race ja Python 3.14:n finally-return-varoitus korjattiin.
Lopullisissa focused/full-ajoissa ei ollut varoituksia. Vanhoja testejä ei muokattu.

Testiympäristö: Ubuntu 24.04.5 LTS, x86_64, Python 3.14.7, OpenCV 5.0.0,
FFmpeg/FFprobe 8.1.2. PATH alkoi py314-opencv5-cuda-ympäristön bin-hakemistolla;
CUDA ei ole LE:n riippuvuus eikä tämän testin käyttöehto.

## Hardware: pääsy estetty, ei fyysisen puuttumisen väitettä

Käyttäjä vahvisti Logitech C920:n olevan kytketty niobiumiin. Read-only-tarkistukset:

- `hostname`: niobium; kernel 7.0.0-38-generic, Ubuntu x86_64.
- `/sys/class/video4linux/video0` ja `video1`: **HD Pro Webcam C920**, video0 major/minor 81:0.
- Ajoprosessin `/dev/video*`, by-id ja /dev/char/81:0 eivät olleet näkyvissä.
- `/proc/self/mountinfo`: host-devtmpfsin päällä erillinen `nodev` tmpfs `/dev`-mount.
- Prosessinäkyvyys oli sandboxin oma. `systemd-detect-virt` palautti none; se ei
  kumoa havaittua filesystem/device-eristystä eikä tarkoita vapaata host-device-pääsyä.

**HARDWARE ACCESS BLOCKED**. Ei privileged hardware-avausta, chmodia, laiteoikeuksien
muutosta tai muiden prosessien tappamista. Ei väitettä “NO CAMERA CONNECTED”.
Linux-smoke erottaa sysfs-visible/dev-hidden-tapauksen BLOCKED-tilaksi.

| Fyysinen smoke | Tila |
|---|---|
| A idle-preview | BLOCKED |
| B FOV ilman previewtä | BLOCKED |
| C FOV + preview | BLOCKED |
| D ROI + FOV-preview | BLOCKED |
| E kaksi peräkkäistä camera-recordingia | BLOCKED |
| F fyysisen kameran CLI-duration | BLOCKED |
| G todellisen GUI-ikkunan sulkeminen tallennuksessa | BLOCKED |
| H fyysinen ownership/release | BLOCKED |
| I host-kameran moodi/admission | BLOCKED; camera-free admission-regressiot PASS |

Erikseen ajettu **preflight-only** ei pyydä hardware-vaiheita, joten sen omassa
summaryssä A–I ovat tarkoituksella NOT RUN. Se ei muuta yllä kuvattua access-blockeria.
Synteettiset testit eivät osoita kamera-FPS:ää, control-firmwarea tai GUI-cadencea.
ARM64-laiteajo on NOT RUN; ei arkkitehtuurikohtaista validointiväitettä.

## Tiedostot ja suojaus

Muuttuneet aiemmat tiedostot (5):

1. `README.md` — variantti-/smoke-linkit.
2. `apps/capture/usb/vrecorder_le.py` — alustaneutraali entry point -kuvaus.
3. `apps/capture/usb/vrecorder/le.py` — V4L2/source/control boundary ja snapshot.
4. `apps/capture/usb/vrecorder/le_cli.py` — Linux-valinta/controls, signaalit ja cleanup-exit.
5. `apps/capture/usb/vrecorder/le_process.py` — POSIX child process-group isolation.

Lisätyt tiedostot (6):

1. `apps/capture/usb/vrecorder/le_linux.py`
2. `apps/capture/usb/tools/linux_le_smoke.py`
3. `apps/capture/usb/tests/test_linux_le.py`
4. `docs/architecture/VRECORDER_LIGHT_EDITIONS.md`
5. `docs/testing/LINUX_LE_HARDWARE_SMOKE_TEST.md`
6. `LINUX_LE_RELEASE_FINALIZATION_REPORT.md`

Ennen 195, jälkeen 201 tiedostoa (Git/cache/ignored test-evidence pois).
**190 aiempaa tiedostoa unchanged**, viisi yllä lueteltua muutosta, kuusi lisäystä,
ei poistoja. camera_shared, capture_common/Coordinator, tlcam, Full VRECORDER,
PTS/readiness/integrity/finalization/playback, native lähteet/build/binäärit ja
Windows release report/smoke ovat hash-ennallaan. Production-kehityspuuhun ei kirjoitettu.

Complete diff, before/after manifest, suojausvertailu, CLI-help, testilokit ja
synteettiset/temp-artefaktit ovat ignored `repo-build-reports/linux-le-release-20261014/`
-hakemistossa. Uusi smoke tallentaa paikalliset raportit; ei julkaise raakaa device-
identiteettiä tai mediaa automaattisesti. Uusissa versionoitavissa tiedostoissa ei ole
credentials-, real serial/moniker-, private home-path- tai hardware-media-tuontia.
Dokumenttilinkit ja dependency-declarations tarkistettu. Ei commit/merge/tag/pushia.

## Rajat ja seuraava vaihe

Hyväksytyt rajat: LE:n suppeampi CRC-paikannus, laitekohtainen control-tuki,
Windows high-FPS -rajoitus, USB/driver/recording-load-vaikutus todelliseen FPS:ään,
ARM64-validoinnin puuttuminen. Ei automaattista reconnectia, ohjelmia, motionia,
FPS/ROI-transition-engineä, timestamp-fabrikaatiota tai native-optimointia.

Seuraavaksi aja [lyhyt Linux LE smoke](docs/testing/LINUX_LE_HARDWARE_SMOKE_TEST.md)
niobiumin host-terminaalista C920:lla. Sen jälkeen erillinen Raspberry Pi OS ARM64
smoke. [Käyttö-/arkkitehtuuriohje](docs/architecture/VRECORDER_LIGHT_EDITIONS.md)
kuvaa asennuksen, moodit, kontrollit, ROI:n, previewn ja known limitations.
Ei pitkää soakia eikä automaattista julkaisemista tässä passissa.

LINUX VRECORDER LE SOFTWARE READY
