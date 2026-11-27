# Windows VRECORDER Light Edition – Milestone 1

13.10.2026. Tallennusydin toteutettu. **Windows-laitteistohyväksyntä tekemättä. Ei valmis koko LE-tuote.**

## Rajaus ja tulos

Uusi `apps/capture/usb/vrecorder_le.py` käyttää erillistä pientä application-owned tallennuspolkua. Linux Sessionia tai yhteistä program-moottoria ei kopioitu eikä muokattu. M1 sisältää DirectShow-identiteetin/moodin valinnan, yhden FFmpeg-ownerin per clip, start/stop/status/close, valinnaisen keston, FFV1 v3/ec1 Matroskan, hallitun sulkemisen, copy-remux-candidaten tarkistukset, pakollisen packet-PTS-sidecarin sekä JSON-last-julkaisun.

Uusin tehtävä aikaistaa Windows LE:n toteutuksen tähän passiin: tämä syrjäyttää vanhan suunnitelman toteutusjärjestyksen ja P3-aikataulun. Ubuntu/Raspberry Pi OS säilyvät strategisina P1-alustoina. Raspberry Pi -työtä ei aloitettu; sen suunniteltu aloitus on 16.10.2026. Täyttä Windows-porttia ei toteuteta tässä.

## Lisätyt tiedostot

| Tiedosto | Vastuu |
|---|---|
| `apps/capture/usb/vrecorder_le.py` | Ohut uusi entrypoint |
| `apps/capture/usb/vrecorder/le.py` | Mode, exact advertised-mode validation, DirectShow/input-output command builder, Recorder, probe/remux/manifests/decode/PTS/julkaisu |
| `apps/capture/usb/vrecorder/le_process.py` | WindowsJob, spawn, bounded shutdown |
| `apps/capture/usb/vrecorder/le_cli.py` | Windows-only admission, shared config/discovery, valinta ja komento-loop |
| `apps/capture/usb/tests/test_vrecorder_le.py` | Uudet kamerattomat yksikkö- ja FFmpeg-integraatiotestit |
| `docs/architecture/VRECORDER_WINDOWS_LE_MILESTONE1_IMPLEMENTATION.md` | Tämä rajattu toteutusraportti |

Yhtään ennestään olemassa olevaa tiedostoa ei muutettu. Ei common-refaktorointia, asennuksia, uusia C-komponentteja, Git-committia, pushia tai versionumeromuutoksia.

## Uudelleenkäyttö ja API

- `camera_usb.discover_cameras`: nykyinen Windows PnP-discovery.
- `camera_usb_windows._directshow_device`: instance_id/interface-aware exact alternative moniker, ei friendly-name/index fallbackia.
- Nykyinen DirectShow mode parser säilyttää vain ilmoitetut endpoint-moodit; ei min/max-interpolointia. LE:n oma pieni `choose_mode` välttää Linuxin V4L2-formaattirajauksen myös H264-inputissa.
- `config_discovery.camera_tree`, `video_config.load`, `config.load_settings`: GP/P/WD ja explicit/CLI-overlayt; camera.json/video.json pysyvät samoina formaatteina. Windows instance_id tulee camera.jsonista/CLI:stä. Ei le.jsonia.
- `runtime.pts_rows`: sama Decimal-algoritmi. `extract_pts`-funktiota ei kutsuta sellaisenaan sen Windows-tempfile-virherajan vuoksi.
- `finalization.compare_manifests`: nykyinen suhteellisten packet-PTS:ien/count/payload-SHA:n vertailu, `collect_changes=True`. Native-CRC:n validatoria ei kutsuta.
- `capture_common.files.atomic_bytes/json_bytes`: olemassa oleva fsync/no-overwrite metadata commit.
- Shared prompts: kameran ja moodin valinta. Kameraa ei avata OpenCV:llä.

`Recorder(camera, mode, output, ...)` tarjoaa `start(stem, duration)`, `poll()`, `stop()`, `status()`, `close()`. `start` palauttaa STARTING-tilan, ei väitä Popenia onnistuneeksi tallennukseksi. RECORDING vaatii progress-frame-evidencen sekä FFmpeg input-stream-diagnostiikasta varmennetut codec/resolution/FPS/pixel-format-tiedot. Puuttuva/mismatching evidence, 15 s startup timeout tai 15 s stalled-progress-raja on hard failure. Host progress-observation ei ole kameran first exposure -aikaleima.

Tilat: IDLE → STARTING → RECORDING → FINALIZING → COMPLETED_WITH_INTEGRITY_WARNINGS; hard failure → FAILED. Normaalisti seuraava manuaalinen clip voidaan aloittaa samalla UI-controllerilla uuden FFmpeg-ownerin kautta. FAILED-controller ei restarttaa hiljaa. Close finalisoi aktiivisen clipin; Ctrl-C käyttää samaa polkua.

## Käyttö ja kontrollirajoitus

Windowsissa jo asennettu Python ja FFmpeg/FFprobe sekä nykyisten shared-importtien riippuvuudet. Ei automaattista asennusta. Esimerkiksi projektin USB-hakemistossa:

```powershell
python vrecorder_le.py -i --output C:\research\recordings
python vrecorder_le.py --instance-id 'USB\VID_32E4&PID_5234\INSTANCE' --width 1920 --height 1200 --fourcc MJPG --fps 120 --duration 30 --auto-record --output C:\research\recordings
```

INSTANCE on valittava kyseisen Windows-laitteen todellisesta PnP-tunnisteesta; esimerkki ei väitä kamerapolun toimivuutta. Komennot: `start`, `start duration SECONDS`, `stop`, `status`, `close`/`exit`/`quit`. Duration-auto-record ei pääty stdin-EOF:iin ennen kestoa. Warning-completed/normal close → exit 0; hard failure → exit 1. Linuxissa entrypointin `--help` toimii, tallennus käynnistyksen yritys hylätään selkeästi.

**M1 ei vielä sovella kamerakontrolleja.** Requested defaults tallennetaan, actual exposure/gain/WB on null/unknown, tästä annetaan näkyvä varoitus. Manuaalinen exposure/WB/gain-pyyntö configissa hylätään ennen source-openia; sitä ei jätetä hiljaa soveltamatta. Exposure käyttäjäyksikkönä pysyy ms; pure strict validation testaa `exposure_ms <= 1000/fps` ilman clampia. Tämä ei korvaa tulevaa Windows-controls/readback- ja reopen-persistence-hyväksyntää. Driverin käyttämät asetukset ovat M1:ssä erikseen käyttäjän varmennettavia. Älä käytä Linux-kameraprofiilin manuaalista exposure-arvoa Windowsissa vahingossa.

Preview ja ROI ovat pakollisia myöhempiä milestoneja, **eivät M1:ssä toteutettuja**. Configin ROI recording request hylätään; preview-preferenceistä kerrotaan M3-rajoitus. Repeated-auto-record/motion-resources hylätään. Program/trigger/preview/ROI-komennot eivät tee mitään eikä niille ole runtimea.

## FFmpeg ja supervisor

Input/output argv muodostetaan erikseen, shell=False. Exact alternative moniker `video=@device_...`, dshow/video_size/framerate ja vcodec=mjpeg/h264 tai raw pixel_format. Output: `ffv1 -level 3 -slicecrc 1`, Matroska, `copyts/start_at_zero`, `fps_mode passthrough`, encoder timebase 1 µs. Ei output `-r`, fps-filteriä eikä `setpts=N/FPS`-gridiä. Matroskan todellinen stream-timebase säilytetään metadataan; synteettisissä testeissä se on 1/1000.

Kaksi bounded-line diagnostics-readeria drainaa stdout-progressia ja stderr-lokia. Ne eivät suorita lifecycleä tai muuta kameraa. CLI ingress kulkee 16-elementtisen queuen kautta; calling thread omistaa start/stop/pollin. Ei kamera-, program- tai mutation-workeria. Stderr-diagnostiikka on levyssä, status-esimerkit rajattu 20:een; drop/error-message counts eivät ole exact dropped-frame counts.

Normal stop: stdin `q\n`, wait max 15 s, tarvittaessa terminate/kill 3 s + 3 s. Pakotettu stop estää normaalin publicationin, vaikka tiedosto näyttäisi luettavalta. Windows käyttää CREATE_NEW_PROCESS_GROUP ja ctypes Job Object KILL_ON_JOB_CLOSE: assignment-virhe reappaa lapsen ja failaa. Ei pass_fds, select(pipe), killpg tai time-wrapperia. Jobin konkreettinen Win32-käyttäytyminen/nested-job-policy jää Windows-hyväksyntään; kamerattomat testit todentavat supervisor-wiringin/virheet, eivät oikeaa Windows-kerneliä.

## Finalization, PTS ja integrity

Private `.recordNNNN.pending/recording.mkv` → graceful exit/return-code → finite stream-copy candidate → FFprobe one FFV1 video stream/Matroska/geometry/timebase/count → live/candidate encoded payload manifests → relative packet-PTS/count invariants → read-only decoder → final candidate packet-derived .pts → SHA256/metadata → no-overwrite MKV/PTS links → atomic JSON last.

PTS on `# timecode format v2`, millisekunteina kuudella desimaalilla, yksi rivi per lopullinen video packet. FFV1: yksi packet/frame. Ensimmäinen packet normalisoidaan nollaan; sidecariin ei rakenneta nominal FPS-gridiä. Duplikaatit ja gapit säilyvät; nonfinite/decreasing/missing PTS tai count mismatch failaa. Measured FPS `(N-1)/(last-first)`; <2 framea/zero span → null. Raw origin ja final stream-timebase kirjataan. Temp-handlet suljetaan ennen unlink/link-operaatioita. Exact sensor missing_frames=null, authoritative sequence unavailable; ei sensor exposure-start -väitettä.

Read-only decode ei korjaa eikä muuta julkaistavaa payloadia. Decoderin corruption-diagnostiikka sekä remuxin payload-SHA-muutokset ovat varoituksia ja säilyttävät affected-packet-evidencen. PTS/count/structure/probe/mux/output-write/commit/forced-termination-failures pysyvät hard failureina. Unknown decoder failure ei peity warningiksi.

Verification coverage: full file SHA256, container/geometry/count/packet-PTS, live/candidate payload comparison ja read-only decoder. **Ei complete native FFV1 CRC frame/slice mappingia.** Exact corrupt count/fraction null, partial diagnostic examples säilyvät. Tästä syystä onnistunut M1-julkaisu on aina COMPLETED_WITH_INTEGRITY_WARNINGS, ei koskaan fake CLEAN. Verification gap ja detected anomaly ovat eri evidencet. Linuxin corruption-threshold/publication-policy ei muutu.

Lokit, manifestit ja decode/remux-diagnostiikka säilyvät private evidence directoryssa. Normaalisti redundant private video linkit poistetaan; payload-change-tapauksessa live säilytetään. Candidate/final SHA, PTS SHA ja FFmpeg/FFprobe executable path/build hash/version tallennetaan.

## Julkaisu ja metadata

Same stem: `record0001.mkv/.pts/.json/.log`. UI valitsee seuraavan numeron huomioiden sekä aiemmat lopulliset tiedostot että failed/private-varaukset; uudelleen käynnistetty ohjelma ei jää yrittämään vanhaa record0001-identiteettiä. Existing files eivät ylikirjoitu; exclusive private directory reservaa output identityn. Julkaisu tarvitsee hard-link-capable filesystemin (Windowsissa NTFS hyväksytään erikseen); unsupported filesystem on hard error, ei silent unsafe fallback. JSON on completion marker; multi-file commit ei lupaa power-loss-atomicityä. Commitin virheessä poistetaan vain itse luodut final links; private video/evidence sekä failure.json jäävät. Riippumattomia olemassa olevia tiedostoja ei poisteta. Post-commit evidence-cleanup-virhe ei muuta jo committed tallennetta failediksi.

Metadata sisältää application/name/backend, exact PnP/alternative moniker, requested/verified mode ja negotiation evidence scope, controls requested/actual/unknown, launch/start/frame-progress/stop evidence, builds, count/timing/PTS, spatial FOV/source/recorded geometry, integrity coverage/diagnostics/payload comparison, config source hashes/CLI overrides ja publication status. `session_status`, `capture_context.requested_mode`, `pts.frames`, `spatial`, `integrity.status` säilyttävät nykyisen playback-lukijan yhteensopivuuden; sille on oikean synteettisen clipin testi. Linux-only owner/gate/sequence-kenttiä ei täytetä keksityillä arvoilla.

## Testaus ja suojattu puu

Ympäristö: Linux, Python 3.14.7, OpenCV 5.0.0, mamba FFmpeg/FFprobe 8.1.2. Testien PATH alkaa `${CONDA_PREFIX}/bin`; Python samaan hakemistoon. PYTHONDONTWRITEBYTECODE=1, pytest cache disabled, ei hardwarea eikä soak-testia.

Ensimmäinen full regression -yritys muuttamattomassa repositoryssä: **1027 passed, 49 setup errors, 242 subtests passed, 78.46 s**. Setup kutsui native/build.sh:ta ja kaatui suojatun puun buildiin. Mitään native-muutosta ei syntynyt. Jatkossa ulkoinen tilapäinen pytest-harness estää täsmälleen build.sh-kutsun ja tarkistaa molempien jo olemassa olevien binäärien SHA:t; varsinaiset native/session/integrity/spatial-testit ajavat niitä normaalisti. Vanhoja testejä ei muutettu eikä skippattu. Tästä raportoidaan **prebuilt-native regression**, ei uusi native build -hyväksyntä.

Ensimmäinen vihreä full/prebuilt: **1119 passed (1076 vanhaa + 43 uutta), 242 subtests passed, 185.41 s**. Uudet testit laajenivat yhteensopivuus-/virhepolkutarkistuksilla: focused **60 passed, 4.36 s**. Väli-full 1134 passed + 242 subtests, 188.34 s. Viimeisellä 60 uuden testin ajolla tuli yksi aiemman Linux-testin epäonnistuminen: 1135 passed, 1 failed, 242 subtests, 208.45 s. Testi oli `test_camera_program_video_adapter.py::AdapterTests::test_true_to_true_same_mode_fresh_clip_same_owner`, reason `program-owned clip failed`; se tapahtui ennen LE-testien suoritusta. Syytä ei väitetä varmistetuksi. Erillinen muuttamaton adapter-joukko läpäisi **50/50, 32.49 s**. Lopullinen ajo ilman rinnakkaisia testiajoja: **1136 passed, 242 subtests passed in 187.71s (0:03:07)**. Kaikki 1076 aiempaa testiä, 60 uutta LE-testiä ja 242 alitestiä läpäisivät. Yhtään testiä ei skippattu. Kaikki ajolokit säilyvät evidencenä.

Covered: exact moniker/formats/fractional builder, no interpolated mode, exposure bounds, bounded q/terminate/kill, WinJob wiring/assignment failure, finite/manual duration, next manual clip, mode mismatch, FFmpeg failure, remux failure, unusable probe, mandatory PTS, duplicate/gap/missing/decreasing/count mismatch, real nonuniform synthetic timeline, payload preservation, Unicode, no-overwrite/race rollback, metadata failure, warning publication, Ctrl-C, headless EOF, no program/ROI/preview dispatch, existing playback reader.

Ennen muutoksia SHA256-manifesti **182 ennestään olemassa olevalle repository-tiedostolle**, mukaan lukien C/lähteet/native-binäärit/docs/common/program/Linux-timing. Vertailussa **0 muutosta / 0 poistoa**. Lisäämiset rajattu yllä olevaan kuuteen uuteen tiedostoon. Evidence: `${EVIDENCE_ROOT}/windows-le-m1/`, baseline/before manifest, focused/full logs, external prebuilt harness ja final protection comparison.

## Tunnetut rajoitukset ja seuraava milestone

Windows hardware/DirectShow device negotiation/driver timestamps/real controls/nested Jobs/NTFS file locks **NOT RUN**. Ei väitettä ELP:n Windows-toimivuudesta, delivered FPS:stä tai sensor timestamp -oikeellisuudesta. Windows-build-feature/portable dependency qualification kuuluu oikeaan Windows-testiin.

Ei M1-previewtä, ROI:ta, kontrolleja soveltavaa polkua, startup frame-exclusionia, persistent owner/gatea, program/phase/trigger/motion runtimea, automaattisia FPS/ROI-siirtymiä, reconnectiä tai full-CRC-map-takuuta. Kaikki M1-framejen ajoitus on finalized packet timingia. Tämä on ensimmäinen tallennusydin, ei koko Windows LE:n hyväksyntä.

**Milestone 2**: lataa nykyinen erillisellä skriptillä tuotettu roi.json; shared schema/resolution/alignment validation, idle-only FOV/ROI selection, täsmällinen software crop ilman resizea sekä geometry/resource/hash metadata ja off-origin synthetic pixel-correctness. Ei omaa editoria eikä Linux Sessionin refaktorointia. Source/output builder -raja säilyy niin, että M3 voi lisätä splitin ennen ROI-cropia.

**Milestone 3**: pakollinen Preview Kyllä/Ei; sama FFmpeg-source split, täysi FOV ja ROI-outline tallennuksen aikana, preview-only loss/isolation; ei toista OpenCV camera owneria. **Milestone 4**: Windows-hardware controls/readback/source-timing/process/NTFS ja short USB acceptance. Kontrollit on toteutettava ja varmennettava ennen koko LE-tuotteen hyväksyntää. Ei Windows-full-porttia, RPi-työtä tai releasea tästä passista.
