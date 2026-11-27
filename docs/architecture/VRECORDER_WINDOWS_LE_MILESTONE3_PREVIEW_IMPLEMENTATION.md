# Windows VRECORDER LE Milestone 3 — FOV-preview

Päivä: 2026-10-13. Kohde: Scientific Imaging, `apps/capture/usb/vrecorder_le.py`.

## 1. Tulos ja tiedostot

M3 toteuttaa FOV-esikatselun ennen tallennusta, FFV1-tallennuksen aikana sekä onnistuneen finalisoinnin jälkeen. Tallennus voi olla FOV tai täsmällinen ROI. Previewn sulkeminen, hidas vastaanotto, GUI-prosessin jumitus ja preview-putken virhe on testattu tallennuksesta eristettynä. Windows-laitteistovalidointia ei ole tehty.

Muutetut:

- `apps/capture/usb/vrecorder/le.py`: rajattu haaroitus, progress-tiedosto, preview-lifecycle ja metadata.
- `apps/capture/usb/vrecorder/le_cli.py`: preview-asetukset, komennot ja startup/status.
- `apps/capture/usb/vrecorder_le.py`: M3-entrypointin kuvaus.
- `apps/capture/usb/tests/test_vrecorder_le.py`: yhden namespace-testin sopimus päivitetty: preview on on nyt sallittu; preview view roi, program ja motion ovat edelleen kiellettyjä. Kaikki 60 M1-testiä säilyvät.

Lisätyt:

- `apps/capture/usb/vrecorder/le_preview.py`.
- `apps/capture/usb/tests/test_vrecorder_le_preview.py` (45 testiä parametrisaatioineen).
- tämä raportti.

`le_process.py`, `le_spatial.py`, Linux Session/RecordGate/MuxWorker/TransitionEngine/preview sekä shared-helperit ja native-komponentit pysyvät muuttumattomina.

## 2. Preview-arkkitehtuuri

Idle-preview käyttää FFmpegiä ja samaa exact DirectShow source-argv:tä kuin tallennus. OpenCV:n camera-openia ei käytetä: näin alternative device monikerin identiteetti ja M1:n prosessivalvonta säilyvät. OpenCV HighGUI on vain näyttökerros.

Tallennuksessa yksi FFmpeg avaa lähteen. `split` on ennen recording-haaran ROI-cropia. Previewn raw-vastaanottaja on blocking-reader-thread, GUI on erillinen spawn-prosessi ja niiden välissä on yksi bounded latest-frame-slot. GUI ei saa FFmpeg-putkea eikä kamerakahvaa. LE hyödyntää olemassa olevia portable `LatestFrame`/`GuiStop`-primitiiivejä sekä shared `PreviewWindow`- ja preview-validointihelpereitä. Linuxin POSIX-readeria tai kamera-runtimea ei kutsuta.

## 3. Filtergraph ja outputit

Preview off säilyttää M2:n suoran FOV/exact ROI -tallennuspolun.

Preview on:

```text
source -> split -> recording: null / exact crop -> FFV1 v3/ec1 -> MKV
                -> preview: time-select -> aspect scale -> BGR24 -> tee/FIFO -> stdout
```

Recording käyttää edelleen copyts/start_at_zero, passthrough-timingia, microsecond encoder timebasea ja samoja FFV1-asetuksia. Recording-haarassa ei ole FPS-resamplausta, setpts-gridiä, interpolointia eikä resizea.

Preview valitsee lähde-PTS:n perusteella näyttöframeja ennen skaalausta. Rawvideo käyttää passthrough-PTS:ää. Vain preview-output käyttää `tee`, `use_fifo=1`, `queue_size=2`, `drop_pkts_on_overflow=1`, `onfail=ignore`. Null-slave pitää preview-teen hengissä rikkoutuneen stdout-haaran jälkeen. Recording-output on erillinen suora MKV-output, jolla ei ole drop/onfail-ignore-policyä.

## 4. Raw-transport ja progress

Sovittu raw-muoto on packed BGR24: `width * height * 3` tavua ilman row-paddingia. Blocking read1/read kerää partial-readit enintään yhden framen puskuriin. Kesken framen tuleva EOF ja reader-exception kirjataan; reader sulkee vain preview-pipe-endin. Latest-slotin publish ei odota GUI:n lukkoa.

FFmpeg stdin on q-stop, stdout on ainoastaan binary preview, stderr on diagnostiikka. Preview on -tilassa progress on erillinen recording-private `progress.txt`; poll lukee inkrementaalisesti rajatut 64 KiB erät ja säilyttää partial-rivin. Preview off säilyttää M1:n stdout-progressin. Unicode/spaces-polku on Linuxin FFmpegillä testattu.

Ei pass_fds-, select(pipe)- tai killpg-kutsuja. LE:n aiempi Windows Job Object / bounded shutdown säilyy. Windowsin anonyymiputkien ja tiedoston samanaikaisen lukemisen toiminta vaatii M4:n kernel/hardware-testin.

## 5. GUI ja käyttöliittymä

Oikea HighGUI-toteutus käyttää `PreviewWindow('vrecorder LE preview')` -ikkunaa, kuvasuhteen säilyttävää display-width-skaalausta ja näyttö-FPS-throttlea ennen latest-frame-kopiota ja resizea. q/Esc/window-close lopettaa vain GUI:n; raw-reader jatkaa turvallista drainausta. GUI-startup/exception/abrupt-exit näkyy degraded-statussa. GUI-prosessi suljetaan bounded join/terminate/kill-polulla.

Komennot:

```text
preview on
preview off
preview status
preview width PIXELS
preview fps VALUE
```

CLI: `--preview on|off`, `--preview-width`, `--preview-fps`, `--headless`. Existing `video.json` preview.enabled/width/fps on lähtöasetus; CLI ohittaa sen. Built-in intent on True / 640 / 10. View on aina FOV; preview.view ei vaihda LE:n näkymää. Headless estää GUI:n, mutta pyydetty preview-transport voi silti toimia ja drainata.

Width on 64…3840; derived height enintään 2160, aspect ratio säilyy. FPS on shared policyllä 1…30. Transportin width/height/FPS lukitaan startupissa. Runtime FPS saa olla enintään startup-ceiling. Runtime width muuttaa vain näyttökokoa: se ei lisää jo skaalatun raw-transportin pikselitarkkuutta.

Runtime off sulkee renderöinnin, mutta aktiivinen preview-transport jatkaa. Runtime on toimii olemassa olevalla haaralla; jos tallennus alkoi off-tilassa, on valitsee seuraavan tallennuksen intentin ja ilmoittaa sen. Tallennusta ei lopeteta eikä graphia rakenneta uudelleen.

## 6. Owner handoff ja stop

Ennen record-spawnia idle-owner pysäytetään M1:n bounded q/terminate/kill-polulla, reap varmistetaan, diagnostics-thread ja raw-reader joinataan ja GUI vapautetaan. Epävarma idle-ownerin vapautus estää uuden record-openin.

Recording-stop lopettaa FFmpegin hallitusti; raw-readerin stop-signaali annetaan ennen shutdownia ja EOF vapauttaa blocking readin ownerin poistuttua. Finalization ja publication tapahtuvat ennen idle-previewn palautusta. Session close estää palautuksen. Jo julkaistu tulos säilyy onnistuneena myös idle-previewn palautusvirheessä; virhe näkyy preview-statussa ja epävarma idle-owner jää seuraavan startin vapautusfencen piiriin.

Idle -> recording -> idle -vaihdossa on näkyvä katkos; sitä ei kirjata clipin timelineen. Ei persistent packet-gatea eikä väitettä yhdestä fyysisestä openista koko LE-session aikana.

## 7. Recording-isolation

Ohjelmistotesteissä käytettiin oikeita synteettisiä FFmpeg-tallennuksia:

- FOV ja ROI preview off/on: sama packet count, relative PTS, .pts-rivimäärä, geometry ja decoded NV12-pikselit.
- Epätasainen lähde: 0, 0.1, 0.1, 0.5, 0.6, 0.7 s. Duplicate ja todellinen gap säilyvät molemmissa haaroituksissa.
- Hidas, suljettu, broken ja stalled raw-reader: tallennus julkaistaan count/PTS-invarianteilla.
- Todellinen FIFO overflow: 320×240 @120 fps, yksi sekunti, preview @30 fps, reader viivästetty 0.8 s. FFmpeg FIFO-ylivuoto havaittiin; recordingin 120 pakettia ja 120 PTS-arvoa säilyivät, preview menetti omia framejaan.
- Erillinen jumissa oleva GUI-kuluttajaprosessi ei estä bounded stopia/publicationia.
- GUI-startup/close/abrupt-exit jättää readerin drainaamaan ja recordingin etenemään.
- Hard recording-source-failure pysyy FAILED eikä julkaise vääriä final-artifakteja.

Preview tee/FIFO -diagnostiikka tallennetaan erilliseen bounded summaryyn (20 esimerkkiriviä); sitä ei lasketa recording/source-dropiksi. Varsinainen stderr säilyy lokissa ja todelliset source-drop-observations säilyvät erillisinä.

Tämä todentaa ohjelmiston backpressure/failure-eristyksen. Split/conversion/scale kuluttaa silti jaettua CPU:ta: testi ei lupaa, ettei preview koskaan vaikuttaisi kameradriverin suorituskykyyn. GUI-FPS ei ole scientific timing guarantee.

## 8. FOV/ROI ja overlay

Recording ROI on M2:n validated exact source-coordinate crop ilman automaattista siirtoa/resizea. Preview näyttää koko FOV:n kaikissa recording-moodeissa. ROI-määritykset tulevat edelleen erillisestä skriptistä ja nykyisestä roi.jsonista.

Display-only ROI-rectangle on toteutettu: outline-koordinaatit muunnetaan preview-transportin kokoon, ja piirto tehdään GUI:n omaan kopioon. Shared raw-pikseleitä tai tallennusframeja ei muuteta. Idle ROI reload päivittää vain outlinea, ei avaa lähdettä uudelleen. Preview ei ole ROI-editori.

## 9. PTS, metadata, finalization ja integrity

M1/M2:n packet-derived PTS, duplicate/gap-semantics, yksi final FFV1-stream, candidate payload comparison, structure/count/decode-checkit, no-overwrite transaction ja JSON-last completion marker säilyvät. Encoder-byte-identtisyyttä ei vaadita; decoded-pixel-identtisyys todetaan.

Metadata lisää preview-snapshotin: requested intent, headless, transport, display width/FPS, channel, degraded/error, receiver/frame/slot counters, preview-diagnostic summary ja recording_branch_available. Clipin geometry/spatial/PTS/integrity-arvoja ei korvata preview-tiedoilla. Seuraava preview-off clip ei peri aiemman preview-readerin laskureita.

Reduced CRC verification on edelleen rehellisesti ilmoitettu; M3 ei lisää native CRC verifieria Windowsiin eikä merkitse sitä täydelliseksi. M1:n warning-status säilyy nykyisen LE-contractin mukaisena.

## 10. Testitulokset

Authoritative lähtötaso: M1 60 + M2 45 =105 LE-testiä; full 1181 testiä +242 alitestiä PASS. Lähtötason full-ajoa ei toistettu ennen tätä staging-muutosta; aiemmat 105 LE-testiä ajettiin tässä passissa useita kertoja.

Lopullinen focused staging-ajo: **150 PASS / 28.24 s**: M1 60, M2 45, M3 45. Ei skippejä.

Koko regressio: **1226 testiä +242 alitestiä PASS / 212.73 s (3:32)**, ei skippejä. Lähtötasoon nähden +45 M3-testiä.

Full ajo käyttää preexisting `packet_bridge`/`ffv1_crc`-binäärejä. Ulkopuolinen acceptance-harness `/tmp/le_m1_prebuilt.py` estää vain testien täsmällisen `sh native/build.sh` -uudelleenkäännöskutsun ja tarkistaa binäärien SHA-256:t. Native-testejä ei skipata, testisourcea/build.sh:ta ei muuteta. Python 3.14.7, OpenCV 5.0.0, FFmpeg/FFprobe 8.1.2; mamba PATH ensimmäisenä. Ei hardwarea eikä soakia.

Repositoryyn siirron jälkeisen 150 LE-testin varmennus ja kesto kirjataan evidence-hakemiston `focused-repository.txt`-lokiin. Siirrettyjen source/test-tavujen on oltava identtiset full-testatun staging-version kanssa; hash-vertailu kirjataan erikseen.

GUI-metodien rendering-kutsut testattiin HighGUI-helperin mockeilla; lisäksi oikea erillinen prosessi ja real FFmpeg/raw-pipe/FIFO testattiin Linuxissa. Fyysistä Windows-ikkunaa ei ole nähty tässä passissa, eikä mocktestiä esitetä Windows-hardware-PASSina.

## 11. Suojatun puun tarkistus

Before-manifest sisältää 186 preexisting repository-tiedostoa. Sallittu muutosjoukko on neljä yllä mainittua LE-tiedostoa ja kolme lisäystä. Muut **182 preexisting tiedostoa** säilyvät SHA-256-identtisinä, mukaan lukien shared/helperit, Linux-runtime, native source/build/binaries ja M2-testit. Manifestin odotettu after-count on 189. Promotion-script tarkistaa koko before-manifestin ennen kirjoitusta ja tarkistaa täsmällisen muutosjoukon jälkeen; tiedostojen katoaminen tai muu muutos keskeyttää tarkistuksen.

Evidence/logit: `${EVIDENCE_ROOT}/windows-le-m3/`. Before/after SHA-256 manifestit ja scoped promotion-verification säilytetään siellä. Työ toteutettiin ensin erillisessä staging-kopiossa; repositoryyn siirretään vain testatut sallittujen tiedostojen tavut. Git-commit/push/release/install/native-build-toimia ei tehty.

## 12. Windowsissa vielä validoimaton

M4:ssa testataan real DirectShow owner-release/moniker, Windows multiprocessing spawn/HighGUI, raw-pipe broken/slow/EOF, tiedosto-progressin sharing/Unicode-path, Job Object cleanup ja FFmpeg-buildin tee/FIFO-parametrit. Preview on/off vertailut tehdään samalla kameramoodilla sekä FOV/ROI:lla; stop varmistetaan GUI-close/fault/stall-tiloissa. Driverin todelliset recording-dropit kirjataan eikä niitä korjata/piiloteta.

## 13. Toteuttamatta ja rajaukset

Ei controls implementation/readback/persistence, canonical Program/Phase, motion, automatic FPS/ROI transitions, persistent packet gate, pre-roll, ROI-editor, dynamic graph rebuild, uutta GUI-frameworkia tai Windows-native C-apuohjelmaa. Ei RPi:tä, hardware-kampanjaa, ympäristön muutosta tai pitkää soakia.

## 14. M4 readiness ja seuraava työ

M3 tarjoaa liitospisteet: explicit preview config/status, owner-handoff, Recorder.open_preview/start/poll/stop/close sekä recorded-output validation. M4 jatkaa kamera-controls/readback/persistencea ja bounded Windows USB hardware acceptancea. Unsupported/manual control request hylätään edelleen; requested/actual/unknown erotellaan eikä verifioitua readbackia keksitä. Exposure-unit pysyy ms.

M3 on ohjelmistototeutuksena valmis M4:ään. Preview-eristys ja recording-invariantit on osoitettu kamerasta riippumattomilla testeillä. Windows-hardware acceptance on edelleen tekemättä.
