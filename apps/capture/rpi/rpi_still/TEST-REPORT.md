# Camera RPi v1.0 – ohjelmallinen testaus

Päiväys: 29.10.2026. Tila: ohjelmistotestattu; valmis erikseen hyväksyttävään
laitteistotestaukseen. Fyysisiä kameroita ei avattu eikä laitteistotestejä ajettu.

## Ympäristö

`envrun rpi` käyttää `/opt/rpi/bin/python`-tulkkia. Kamerakirjastot ja OpenCV
löytyvät järjestelmän pakettilähteistä, NumPy/Pillow RPi-ympäristöstä.

| Komponentti | Todettu versio |
|---|---|
| Python | 3.13.13 |
| Picamera2 | 0.3.37 |
| libcamera-paketit | 0.7.2+rpt20260817-1 |
| OpenCV | 4.10.0 |
| NumPy | 2.4.3 |
| Pillow | 12.2.0 |

Paketteja ei asennettu. `lab314`-ympäristöä ei käytetty.

## Tulokset

| Tarkistus | Tulos |
|---|---|
| `envrun rpi tests/rpi_camera/test_camera.py -v` | **36/36 PASS**, viimeinen ajo 1,528 s |
| `envrun rpi tests/rpi_roi_camera/test_roi_camera.py` | **94/94 PASS**, 2,365 s |
| Uusien viiden Python-tiedoston AST/syntaksitarkistus | PASS |
| `camera.py --help` ja `--version` | PASS, ei kameraa |
| Import/CLI toisesta työhakemistosta, Picamera2/libcamera estettynä | PASS, osana uutta testisarjaa |
| Uusien Python-tiedostojen loppuvälilyönnit | Ei havaintoja |

`envrun` ottaa toiseksi argumentikseen skriptipolun: `envrun rpi -m unittest ...`
ei sovellu tähän wrapperiin. Testit ajettiin yllä olevilla skriptikomennoilla.

ROI Cameran olemassa oleva testisarja tulosti GDAL/libavif-version
ristiriitavaroituksen (build 1.2.1 / runtime 1.4.1). Sarja läpäisi; tämä ei
aiheuttanut JPEG/PNG-stilltestien virhettä. Paketteihin ei tehty muutoksia.

## Mitä mock-testeillä varmennettiin

- CLI, ristiriidat, äärelliset arvot, yksiköt, `--once`, AF:n manuaalitilan
  päättely ja puuttuvien kirjastojen turvallinen import/help.
- Indeksit 7 ja 3 testikameroilla: kennomallia ei päätellä indeksistä tai
  listapaikasta. Virheellinen indeksivalinta hylätään.
- Raportoidut sensorimoodit, kuvauskoon rajat, kameran muuttaman geometrian
  hylkääminen. Täysresoluutioinen main ja pienempi lores ovat erillisiä.
- Tallennuksen pikselit ja metadata samasta pyynnöstä; previewssa eri pikseliarvo
  paljastaa vahingossa esikatselusta tehdyn tallennuksen. Kaikki requestit vapautuvat.
- Tuoreet aikaleimat ja kontrollien jälkeinen valotus; vanhoja kuvia ei hyväksytä.
- Millisekunti/mikrosekuntimuunnos, kameran valotus/gain-rajat, pitkien valotusten
  FrameDurationLimits, suhteellinen askellus ja AE:n manuaaliohjauksen vapautus.
- WB Auto/Manual, gain-pari, readback, virheestä palautus.
- AF auto/lock/raw/distance, dynaamiset rajat, AF-tuen puuttuminen, nimellinen
  etäisyys ja ääretön. Manuaalinen Idle hyväksytään.
- LensPosition 0, 0.01, 0.1, 1, 14 ja 15; ensimmäinen osuma kuvassa 16 saa
  kaksi vahvistuskuvaa. Muun manuaalikontrollin virhe ei peity oikean LensPositionin alle.
- AF-virhe palaa valikkoon; edellinen varmennettu 0 D voidaan palauttaa.
  Kameran rajoista poikkeavat interaktiiviset valotus/gain/WB-asetukset voidaan korjata.
- ROI JSON 1.0, suhteellinen muunnos, kuvasuhteen validointi, FOV, V-näkymän
  riippumattomuus tallennusrajauksesta, kierto, grayscale ja inverse.
- PNG/JPEG ja Artist, SHA256, requested/actual-erottelu, rpicam-konfiguraation
  periytyminen ja CLI-etusija, JSON-snapshot ja CSV-baseline/rivit.
- Jatkuva numerointi, viimeinen numero, timestamp/name-hakemisto,
  ylikirjoituksen esto sekä force-arkistointi.
- Pakkausvirhe, kuva/metadata-parin osittainen julkaisu, CSV-lisäyksen virhe
  ja rollback, edellisen force-kuvan palautus.
- SAVING-tila, GUI:n tapahtumien käsittely pakkaamisen aikana, Q/Ctrl+C/ikkunan
  sulkeminen, työntekijän valmistuminen ennen kameran sulkemista.
- Kameran avausvirhe, timeout, requestin taulukkovirhe ja idempotentti sulkeminen.

Testien Picamera2-, tunnistus- ja GUI-rajat on korvattu mockeilla. Testit
käyttävät oikeita NumPy/OpenCV-kuvamuunnoksia, Pillow-pakkausta ja väliaikaisten
tiedostojen julkaisu-/rollback-toimintoja. Testit eivät todista fyysistä
optista tarkennusta tai sensorin todellisia ajoituksia.

## Rajaukset ja hyväksynnässä varmistettavat asiat

- Pi 5:n RGB888-lores, täysresoluutioinen main, muistinkulutus ja esikatselun
  suorituskyky oikeilla IMX477/IMX708-moodeilla.
- ScalerCrop ja ROI:n optinen näkökenttä; pelkkä ROI JSON ei tunnista eri
  kuvauskokoonpanojen sensorirajausta.
- Todellisten asetusten viive, pitkät valotukset ja AF/WB-readback. Manuaalinen
  tarkennus ei edellytä Focused-tilaa eikä metadatavarmennus todista terävyyttä.
- GUI:n fullscreen/ikkunan sulku sekä SSH-terminaalin A/W-fokus.
- Päävirta on jatkuvasti still-resoluutiolla. Pitkä tavallinen preview-request
  voi odottaa valotusta; tallennus odottaa ja kirjoittaa erillisessä työntekijässä.
- Yksi kuvaus/tallennus kerrallaan. Samanaikaisten istuntojen yhteistä output-
  hakemistoa eikä sähkökatkon yli atomista monen tiedoston transaktiota luvata.
- AF-konfiguraatio on CLI-/istuntokohtainen: yhteiseen rpicam.json-skeemaan ei
  lisätty uutta AF-asetuslohkoa.

Komennot ja kahden kameran hyväksyntäjärjestys ovat [README.md](README.md)-tiedostossa.

## Työpuun rajaus

Luodut tiedostot:

- `apps/capture/rpi/camera/camera.py`
- `apps/capture/rpi/camera/rpi_still_deps.py`
- `apps/capture/rpi/camera/rpi_still_backend.py`
- `apps/capture/rpi/camera/rpi_still_storage.py`
- `apps/capture/rpi/camera/README.md`
- `apps/capture/rpi/camera/TEST-REPORT.md`
- `tests/rpi_camera/test_camera.py`

USB-, VRecorder-, EXP-, AWB-, ROI Sharpness- ja ROI Camera -lähteitä ei
muutettu. Työpuussa oli valmiiksi USB/VRecorder-muutoksia ja seuraamattomia
hakemistoja; niitä ei palautettu, siirretty tai siivottu. AGENTS.md-ohjetta
ei löytynyt tarkistetuista repositorion/ylähakemistojen poluista.
Git-indeksiä tai committeja ei muutettu.

## ISO and AF-lock follow-up, 2026-11-01

The original 2026-10-29 report above describes the initial offline-only
implementation. The following limited acceptance was performed later.

- `--iso` and `--ISO` now share one argparse destination and use
  `camera_shared.iso.iso_to_analogue_gain`. They conflict with `--gain`.
  Interactive startup accepts `auto`, an analogue multiplier, or `ISO N`.
  Requested ISO is saved separately in `session.options.requested_iso`;
  analogue and digital gain readbacks remain separate.
- The existing AF control path provides continuous Auto, one-shot AF lock,
  and verified manual LensPosition in both the CLI and A menu. Lock requires
  a successful AF cycle, `AfState=Focused` during search, an in-range
  LensPosition, and a matching readback after switching to Manual. The saved
  frame records the method and its own LensPosition. Manual `Idle` alone is
  never treated as proof that AF search succeeded.
- One device attempt on IMX708 failed before capture because libcamera's
  native `Transform` object cannot be deep-copied. Only the diagnostic
  configuration copy was changed to JSON-safe values. A regression test
  reproduces an uncopyable native object.
- The corrected IMX708 one-shot capture passed (ISO 200, 1280x720 JPEG,
  AF lock): `af_search_success=true`, `verified=true`, locked and reported
  LensPosition 1.307863 D, reported AnalogueGain 2.0, DigitalGain 1.0000745.
  The saved-frame AfState was Idle after Manual lock, as expected.
- IMX477 one-shot capture passed (ISO 100, 1280x720 PNG, no AF controls):
  reported AnalogueGain 1.0 and DigitalGain 1.000173. Both final images had
  matching SHA256, synchronized request metadata, and no failed required
  control checks. Both cameras reopened and closed without streaming.
- Offline: `tests/rpi_camera/test_camera.py` 41/41 PASS;
  `tests/rpi_roi_camera/test_roi_camera.py` 94/94 PASS;
  shared ISO helper 2/2 PASS. These tests include AF failures, missing
  Focused metadata, Manual readback mismatch, ISO conflicts, and gain limits.

Device images, snapshots, and application logs:
`${EVIDENCE_ROOT}/camera-rpi-iso-af-20261101/`.
The IMX708 command was run once before and once after the configuration-copy
fix; IMX477 was run once after the fix:

```bash
timeout -s INT -k 5s 90s /opt/rpi/bin/python apps/capture/rpi/camera/camera.py \
  --camera 1 --resolution 1280x720 --af-lock --iso 200 \
  --auto-exposure --auto-wb --once --fov --format jpg \
  --output-dir ${EVIDENCE_ROOT}/camera-rpi-iso-af-20261101/imx708
timeout -s INT -k 5s 90s /opt/rpi/bin/python apps/capture/rpi/camera/camera.py \
  --camera 0 --resolution 1280x720 --ISO 100 \
  --auto-exposure --auto-wb --once --fov --format png \
  --output-dir ${EVIDENCE_ROOT}/camera-rpi-iso-af-20261101/imx477
```

These one-shot captures do not establish optical focus quality or verify the
entire live GUI key matrix on hardware. The initial failed attempt produced
no image; its application log is retained alongside the successful attempt.

## Flat installation and interactive follow-up, 2026-11-01

**Installation verification: PASS in a temporary tree.** The current
`scripts/install-rpi-python.sh` now installs the executable program at
`<root>/camera-rpi.py`, still-only helpers at `<root>/rpi_still/`, ROI
camera helpers at `<root>/rpi_preview/`, and the existing shared packages
at `<root>/camera_shared/` and `<root>/capture_common/`. The shebang remains
`#!/usr/bin/env python3`. No file was written to the real
`/opt/scientific-imaging` tree, where `camera-rpi.py` is not yet present.

The staged direct command, `--help`, imported helper paths, and hybrid
interpreter were checked from another working directory without repository
`PYTHONPATH`. The imported application/helper files all came from the
temporary tree, while Picamera2 and libcamera came from the system packages.
Automatic and explicit working-directory config/ROI lookup and relative
output paths passed. A clean-shell `conda activate /opt/rpi` selected
`/opt/rpi/bin/python3`; an inherited Codex PATH with `/opt/conda/bin`
ahead of `/opt/rpi/bin` did not, so the exact interpreter was verified.
The staged install regression is in `tests/rpi_camera/test_camera.py`.

**One interactive IMX708 session: incomplete.** Camera identity and the
absence of another camera capture process were checked. The staged program
opened on the local display with a centered 320x240 ROI configured in the
working directory. Startup prompts and the A focus menu appeared. Selecting
`lock` reported a successful autofocus cycle and verified Manual lock at
1.3277 D. The user saw the live image, reported it was already very small
in FOV view, and confirmed that V changed the view. The 120-second watchdog
then ended the session before Space/Enter saved an image or Q provided a
normal exit. Exit code 124 and the application log record this interruption.
No image or per-image metadata exists for this session, so image cleanliness,
same-request metadata, requested/reported capture values, and optical focus
quality are not accepted from this run. A no-stream IMX708 reopen passed
after the interruption, proving the camera was released.

The still preview had retained a normal window size based only on the screen,
while FOV and ROI have different aspect ratios. Its window sizing now follows the
displayed image aspect ratio, using the same bounded geometry as the
existing RPi preview; this affects display only. An offline regression
checks FOV/ROI resizing and that no capture pixels are created by toggling
the view. The change has **not** had another device run: a new hardware
session requires a separately agreed continuation. The user's small-image
observation is therefore not yet resolved on the local display.

After these changes, the targeted still-camera offline suite passed 43/43.
The earlier ROI camera 94/94 and ISO helper 2/2 passes were not rerun.
Commands, session log, WD config and ROI, and detailed status are retained in
`${EVIDENCE_ROOT}/camera-rpi-install-ui-20261101/REPORT.md`.
