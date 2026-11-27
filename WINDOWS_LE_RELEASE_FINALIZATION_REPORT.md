# Windows VRECORDER LE Release Finalization

14.10.2026. Scoped Windows LE implementation/integration-finalization: **READY** hyväksytyillä rajoituksilla.

## Snapshot ja Git

Paikallisesti löydetty Windows-tested archive: scientific-imaging-windows-20261013.tar.gz. SHA-256: `1ae7294c514cb3ebeb8948f12c3d9bb5ce6fe8ef34f80dbb680f1ddcd4121811`. Ulkoisen Windows-koneen lähdettä tai D:-backupia ei avattu verkon yli. Lähdevertailu tehtiin archive-byteista ilman bulk-copyä.

Working repository ja Windows-snapshot: master, unborn; repositoryssä ei ole vielä commitia eikä HEAD-revisionia. Kaikki lähdetiedostot olivat ennestään untracked. Tästä syystä complete diff/protection perustuu ennen-passia SHA-256-manifestiin ja tiedostokohtaiseen unified diffiin, ei olemattomaan Git HEADiin. Commit/pushia ei tehty.

Snapshot: 195 non-Git/cache fileä vs 193 local fileä. Muuttuneet lähteet: le.py, le_cli.py, windows_le_smoke.py. Lisäykset ovat vain kaksi .bak-tiedostoa (ei integroitu). Ei poistoja. 159 Git/cache fileä jätettiin pois. Muiden lähteiden sisältö oli sama. Vertailu raportoitiin ennen integraatiota; rajattu comparison/evidence on ignored repo-build-reports/windows-le-release-20261014 -hakemistossa.

## Integroidut korjaukset

1. Windows --fps type=float, muu CLI-contract säilyy.
2. Local discovery report camera-discovery.json; legitimate camera.json shared discovery ja public ZIP camera.json pysyvät ennallaan.
3. Actual final Windows negotiated-input regex integroitu sellaisenaan. FourCC-hex ei ole geometry. Input-only fence ja strict geometry/codec/FPS/raw format verification säilyvät; lavfi synthetic preflight toimii.
4. Narrow diagnostic correction: drop_pkts_on_overflow-option name poistetaan vain drop-keyword-testistä. Real DirectShow buffer/drop-message säilyy; recording/preview output/lifecycle ei muutu.

FPS-reporting-schemaa ei uudistettu. requested_fps ja packet-derived measured_fps säilyvät; smoke PASS tarkoittaa functional completionia. Arbitrary tolerancea, FPS mismatch -fatal erroria, performance optimizationia tai camera-controls-implementationia ei lisätty.

## Testit ja suojaus

Authoritative starting baseline: 1268 tests +242 subtests PASS; Windows LE/smoke 192 PASS. Tässä passissa lisättiin **32** release-regressiota: numeric/invalid FPS, config report collision/valid config, MJPEG/YUYV/UYVY/NV12 ja FourCC-hex, kolme geometry/FPS-tapausta, synthetic input, strict mismatch rejection, output-only fence, source-drop classification sekä local/public report naming.

Ensimmäinen focused: 222 PASS, 2 FAIL /34.70 s. Molemmat uudet fixtuurit alustivat observed-statea väärin; korjaus rajoittui fixtureen (start polun observed=None). Final focused **224 PASS /34.85 s**, 0 FAIL, 0 SKIP. Full available regression **1300 PASS +242 subtests PASS /226.67 s (3:46)**, 0 FAIL, 0 SKIP. Hardwarea ei ajettu; ei soakia eikä performance optimizationia.

Linux full regression käyttää preexisting native-binäärejä, ei uutta C-buildia. Sama ulkoinen read-only prebuilt harness estää vain täsmällisen build.sh-kutsun ja tarkistaa binäärien hashit; native-testit eivät ole skipped. Kaikki tämän passin testit ja log/temp-tiedostot pidettiin repositoryn ignored repo-build-reports-hakemistossa.

SHA-256 baseline:193 preexisting files. Täsmällisesti viisi sallittua preexisting fileä muuttui, kaksi lisättiin; **188 preexisting fileä unchanged**, after-count195 (Git/cache/ignored validation excluded). Camera_shared, capture_common/Coordinator, tlcam, kaikki Linux full VRECORDER -moduulit, ROI/PTS/integrity/readiness/playback ja native source/build/binaries unchanged. Production development directoryä ei muutettu.

Complete unified diff reviewed; local documentation links resolve. New publishable files contain no raw hardware logs, actual instance IDs, credentials or environment-private paths. Synthetic fixtures use fake IDs. Executable hashes/source diff/test logs remain ignored local evidence. Git revision unavailable because branch has no commit; no commit/push performed.

## Windows hardware summary ja hyväksytty rajoitus

Käyttäjän Windows 11 -tulokset 13.10.2026: ELP 32e4:5234 FOV/ROI/preview/MKV/PTS/cleanup toimivat. 640×480 MJPG requested 200 → noin34.37 fps; 1280×720 MJPG requested200 → noin34.37; 1920×1080 MJPG requested120 → noin24.78. DirectShow-to-null ilman FFV1:tä: 344 framea/10.05s, noin34 fps. Limit ei ole osoitettu pelkäksi encoder-bottleneckiksi eikä kameran 34fps-capiksi.

LifeCam Studio 045e:0772 advertised 1920×1080 YUYV@30: FOV preview off noin19.26/19.80 fps, on noin19.13; 466×240 ROI+FOV-preview noin29.95. Full-resolution runs: buffer/drop diagnostics; toimitetussa ROI-diagnostiikassa ei actual source-drop-messagea. Ei claimia exact bottleneckistä.

A–I läpäisivät erillisissä Windows-ajoissa, ei yhdessä uninterrupted acceptance-ajossa. Hardwarea ei ajettu Linuxissa uudelleen. Lisätiedot, install/dependencies/use/troubleshooting ja future options ovat päivitetyn existing LE-planin release-lisäyksessä ja smoke-ohjeessa.

High-FPS limitation on hyväksytty, deferred ja non-blocking tähän scoped LE-releaseen. Ei claimia delivered200 tai FHD120-fps-tuesta. UVC/DirectShow/image processing ovat hypoteeseja; Media Foundation/GStreamer/nativeC++/alternativeUVC ovat future work, eivät taattuja ratkaisuja.

## Tunnetut non-blocking issues ja release-scope

Reduced native CRC localization; controls applied/readback incomplete; mahdolliset Qt QThreadStorage shutdown-warnings; GUI cadence unknown; täydellinen nested-job/fault/power-loss qualification puuttuu. Integrity warnings säilyvät visibleinä ja usable payload julkaistaan current contractilla. Linux full VRECORDER unchanged ja Windows LE independent of project C/native helpers.

Tämä READY/NOT READY arvio koskee Windows LE:n tämän rajatun implementation/integration-finalizationin valmiutta hyväksytyillä rajoituksilla. Se ei myönnä repository-wide license/public GitHub publication -hyväksyntää eikä Git-commit-authorizationia.

## Complete modified-file list

- apps/capture/usb/vrecorder/le.py
- apps/capture/usb/vrecorder/le_cli.py
- apps/capture/usb/tools/windows_le_smoke.py
- apps/capture/usb/tests/test_windows_le_release.py (new)
- docs/testing/WINDOWS_LE_HARDWARE_SMOKE_TEST.md
- docs/architecture/VRECORDER_WINDOWS_LIGHT_EDITION_PLAN.md
- WINDOWS_LE_RELEASE_FINALIZATION_REPORT.md (new)

Ignored local validation artifacts: before-manifest, comparison report, automated logs/temp fixtures, unified diffs ja final protection summary repo-build-reports-hakemistossa. Raw Windows hardware logs/configs/recordings, private instance IDs tai .bak-sourceja ei sisällytetä julkaistavaan aineistoon.

## Recommendation ja blockers

**READY** tämän tehtävän scoped LE-release-finalizationiin. Ei jäljellä olevaa tämän implementation/integration/test-contractin blockeria. Hyväksytty FPS-rajoitus, reduced verification coverage ja controls-readback gap ovat näkyviä non-blocking release-rajoituksia. Repository-wide license/publication review ja ensimmäinen Git commit jäävät erilliseen käyttäjän valtuuttamaan työhön.
