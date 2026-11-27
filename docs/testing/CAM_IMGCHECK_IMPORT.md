# Cam-imgcheck v0.1.2 – hallittu tuonti 13.11.2026

## Sijoitus ja säilytetty toiminnallisuus

Uusi itsenäinen ohjelma: `apps/capture/rpi/cam-imgcheck/`.
Käynnistin: `apps/capture/rpi/cam-imgcheck/cam-imgcheck.py`.
Toimituksen alkuperäinen lähdepuu on `source/`-alihakemistossa.
Kaikki 47 tiedostoa säilytettiin tavuntarkasti alkuperäisin käyttöoikeuksin;
valotus-, vahvistus-, WB-, ISP- ja kuvanmuodostuskoodia ei muokattu.
Sama varmennettu täysikokoinen main-virta tuottaa esikatselun ja stillin.
Kirkkausvastaavuus on kuvataajuutta tärkeämpi.

Repositorion nykyiset RPi-kamerat ovat `apps/capture/rpi/`-hakemistossa,
toimintokohtaiset kalibrointiohjelmat `apps/calibration/`-hakemistossa ja USB-sovellukset
`apps/capture/usb/`-hakemistossa. Sovellukset käyttävät tiedostopohjaisia Python-
käynnistimiä ja sisarmoduuleita; RPi-testit ovat pääosin `tests/rpi_*/`-hakemistoissa
ja USB-testit sovelluksen omassa `tests/`-hakemistossa. Dokumentaatiota on sekä
sovelluksissa että `docs/architecture/` ja `docs/testing/`-hakemistoissa.
Yhteisiä moduuleita on `apps/capture/usb/camera_shared/`,
`apps/capture/usb/capture_common/` ja `shared/usb-tools/camera_tests_10/`-hakemistoissa.
Yhtenäistä wheel/pyproject-paketointia ei sovelluksille ole.

Paketissa on viisi sisällöltään erilaista olemassa olevan tiedoston versiota.
Niitä ei voi turvallisesti yhdistää yhteisiin rakenteisiin pelkän nimen perusteella:

- `autoexp-rpi.py`: tilastoanalyysin siirto `camera_shared.exposure_stats`-moduuliin.
- `roi-sharpness-rpi.py`: sensorialueen laskennan `sensor_window`-apufunktio.
- `rpi_still_backend.py`: pakettituonti, saman pyynnön lores-kumppanikuva, stillin
  ajoitus ja säädettävä EV-askel.
- `capture_common/files.py`: Windowsin atominen julkaisu ilman ylikirjoitusta.
- `roi-camera-rpi.py`: still-kuvauksen vastaanottoaika ja ajoitusmittaukset.

Lisäksi `camera_shared/exposure_stats.py` on repositoriossa uusi moduuli.
22 tiedostoa ovat identtisiä nykyisten versioiden kanssa, viisi erilaisia ja
20 polultaan uusia. Jokainen vertailu koskee samannimistä alkuperäistä repopolkua;
kaikki tuodut kopiot sijaitsevat uuden ohjelman omassa `source/`-puussa.
Yksityinen lähdepuu säilyttää alkuperäiset suhteelliset latauspolut, testifixtuurit
ja asennusavun ilman yhteisten moduulien tai muiden ohjelmien muutoksia.
Mukana olevia vertailuohjelmia ei lisätä muiden ohjelmien korvaaviksi käynnistimiksi.

## Arkiston tarkistus ja tilapäistiedostot

- PASS: SHA-256 `a414c8b9fbeb289e55466939cda9b7b56b6b112448a155401032914c5fd6dcc6`.
- PASS: ZIP-CRC, 47 tavallista tiedostoa, yhteensä 712 882 tavua purettuna.
- PASS: ei absoluuttisia tai `..`-polkuja, Windows-asemapolkuja, kenoviivoja,
  kaksoispolkuja, salattuja tiedostoja, symbolisia linkkejä tai erikoiskohteita.
- PASS: `/tmp` on tmpfs; ennen purkua vapaana noin 15,9 GB.
- Purku, testiaineistot ja asennusprefiksit olivat `/tmp`-hakemistossa.
  Python-bytecodea ei kirjoitettu. Ympäristöjä tai riippuvuuksia ei asennettu.
  Testihakemistot siivottiin `TemporaryDirectory`-konteksteilla, tuonnin työtila
  siivotaan toimituskomennon `finally`-lohkossa myös virhetilanteessa.

## Paikalliset ohjelmistotestit

Ympäristö: Linux x86_64, olemassa oleva `science`-ympäristö,
Python 3.14.10, OpenCV 5.0.0, NumPy 2.5.4, Pillow 13.0.0.
Järjestelmä-Python 3.12.3:sta puuttui OpenCV; testit ajettiin valmiissa sopivassa
ympäristössä. Picamera2 ja libcamera eivät ole käytettävissä tällä koneella.

| Tila | Tarkistus | Tulos |
|---|---|---|
| PASS | Syntaksi | Kaikki 39 alkuperäistä Python-tiedostoa ja uusi käynnistin: 40/40. `ast.parse` / `compile`, ei .pyc-tiedostoja. |
| PASS | Cam-imgcheckin regressiot | 33/33 sekä erikseen puretusta ZIPistä että lopullisesta sijoittelusta. Kamerat ja GUI ovat testiajureita. |
| PASS | Runtime-importit | Entry, imgcheck-moduulit, yksityinen still-backend ja yhteiset runtime-moduulit latautuvat; Picamera2/libcamera-importit estettiin tarkistuksessa. Pakettien lähdepolut varmennettiin uuden ohjelman puun sisälle. |
| PASS | Riippuvuuspolut | Oman asentimen kaikki lähdepolut löytyvät, kohdepolut ovat yksilölliset. |
| PASS | Käynnistys | Uusi käynnistin: `--help`, `--version` (0.1.2), Python `-I`, vieras työhakemisto. |
| PASS | Oma asennusapu | Vain `/tmp`-prefiksi. Asennettu `--help`, `--version` sekä regressiotestin kamera-listaus simuloidulla Picamera2:lla; toistettava asennus. |
| PASS | Nykyiset yhteisten moduulien testit | `test_common_helpers.py`: 5/5, `test_exposure_readbacks.py`: 5/5, `test_shared_architecture.py`: 6/6. |
| PASS | Toimituksen still-kameran rajattu lisäsarja | 42 testiä läpäisee; yksi yleisasentimeen sidottu tapaus ohitettu alla kuvatusti. |
| FAIL | Still-kameran ensimmäinen rajaamaton lisäkoe | 42/43 läpäisi, yksi ERROR: `scripts/install-rpi-python.sh` puuttuu 47 tiedoston ZIPistä. Kyse on toisen ohjelman yleisasennustestistä. |
| SKIP | `test_flat_install_direct_command_and_wd_lookup` | Uusinta: 42 PASS + 1 SKIP. Puuttuvaa yleisasenninta ei kopioitu pakettiin eikä muutettu. Cam-imgcheckin oma erillinen asennin läpäisee. |
| SKIP | Aidot Picamera2/libcamera-importit | Sidoksia ei ole tällä Linux-työasemalla; ohjelman laitteistoa lykkäävät importit ja fake-ajurit testattiin. |
| NOT RUN | Raspberry Pi IMX477 / IMX708 | Ei laitteistoajoa, laiteasennuksia tai järjestelmämuutoksia. |
| NOT RUN | Fyysinen GUI, kirkkaus- ja WYSIWYG-hyväksyntä | Tarvitaan oikeat kamerat, main/still-kuvaparimittaukset ja näyttöpolun tarkistus. |
| NOT RUN | Koko repositorion raskas testisarja | Ei tarpeellinen tälle eristetylle lähdekoodituonnille. |

FAIL kuvaa lisäkokeessa havaittua toimituksen rajausta, ei 33 cam-imgcheck-testin
epäonnistumista. Alkuperäisiä tiedostoja tai testejä ei muutettu; SKIP lisättiin
vain tilapäisen testiajurin unittest-lataukseen. Alkuperäiset Windows-testiraportit
ovat historiallista lähdeaineistoa eivätkä tämän tuonnin testituloksia.
**Ohjelmistotestit eivät hyväksy WYSIWYG-vaatimusta laitteistolla.**

Toistettavat pääkomennot repositorion juuresta:

```bash
PYTHONDONTWRITEBYTECODE=1 ${CONDA_PREFIX}/bin/python -IB apps/capture/rpi/cam-imgcheck/source/tests/rpi_imgcheck/test_imgcheck.py
${CONDA_PREFIX}/bin/python -IB apps/capture/rpi/cam-imgcheck/cam-imgcheck.py --version
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=apps/capture/usb ${CONDA_PREFIX}/bin/python -B -m unittest discover -s apps/capture/usb/tests -p test_common_helpers.py -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=apps/capture/usb ${CONDA_PREFIX}/bin/python -B -m unittest discover -s apps/capture/usb/tests -p test_exposure_readbacks.py -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=apps/capture/usb ${CONDA_PREFIX}/bin/python -B -m unittest discover -s apps/capture/usb/tests -p test_shared_architecture.py -v
```

## Muutokset ja työpuun suojaaminen

Lisätty 51 tiedostoa: alkuperäiset 47 sekä ohjelman käynnistin ja README,
`docs/cam-imgcheck/README.md` ja tämä raportti.
Ainoa olemassa oleva muokattu tiedosto on juuren `README.md`: ohjelman lyhyt
esittely ja linkki käyttöohjeeseen. Vanhaa tekstiä ei poistettu.
Muita sovelluksia, testejä, asennusskriptejä tai konfiguraatioita ei muokattu.

Ennen tuontia: 690 Gitin seuraamaa tai ei-ignoroitua seuraamatonta tiedostoa,
421 `git status --porcelain=v1 -uall` -riviä (12 muokattua, 409 seuraamatonta).
Tuonnin jälkeen: samat 421 aikaisempaa tilariviä sekä README-muutos ja
51 uutta seuraamatonta tiedostoa, yhteensä 473 riviä.

PASS: kaikkien 690 aikaisemman tiedoston SHA-256 ja käyttöoikeudet vertailtiin
ennen tuontia ja sen jälkeen (README vain sallitulla lisäyksellä).
Kaikki aikaisemmat tilarivit säilyivät. VRecorder LE- ja storage-lähdekoodit,
testit ja keskeneräiset tiedostot säilyivät muuttumattomina.
Gitin HEAD ja indeksin SHA-256 säilyivät; staging-, commit- tai push-toimintoja
ei tehty. Uusien tiedostojen sisältö ja käyttöoikeudet tarkistettiin toimituksesta.

## Kaikkien 47 tiedoston inventaario

Taulukon polut ovat ZIPin sisäisiä. Tuotu kohde on jokaiselle
`apps/capture/rpi/cam-imgcheck/source/<polku>`. Tilapäisiä tai generoituja
ajotuotteita ei löytynyt; `REGRESSIOT.txt` on säilytettävä historiallinen testiloki.
Inventaario kattaa myös testifixtuurit ja toimituksen vertailuohjelmat, jotta
alkuperäinen testaus- ja latausrakenne säilyy toistettavana.

| ZIP-polku | Luokka | Vertailu nykyiseen repopolkuun | SHA-256 |
|---|---|---|---|
| `SISALTO.txt` | Alkuperäinen julkaisuinventaario | Uusi | `6a0198dc75dffb400829624c7f1614321b8ed1d65d2e12f5ef3c624db1248aad` |
| `apps/calibration/exposure/autoexp-rpi.py` | Paketin tukimoduuli / vertailuohjelma | Eri sisältö | `ad8eb86d3f76984ace39f5b724cdb975e2c6a407c148beb278b0e692f06c5adc` |
| `apps/calibration/focus/roi-sharpness-rpi.py` | Paketin tukimoduuli / vertailuohjelma | Eri sisältö | `08680b4e9eab6e0f263f10badcfd1fcfd68466c34533ca063187d64c4031006c` |
| `apps/capture/rpi/cam-imgcheck.py` | Ohjelman lähdekoodi | Uusi | `8e8394033f90f20b6a979543b4e2e6a0f551be0fd1155c6d2f1c0217c8e437ce` |
| `apps/capture/rpi/camera-rpi.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `c747053914ecfcaae8db4cb0db79f08012ba4b4f788c64689c7710ac68d163fe` |
| `apps/capture/rpi/imgcheck/__init__.py` | Ohjelman lähdekoodi | Uusi | `579374a1bdca5499a9d4b7ae789b68d021668a8ad1f3facaf8e78c1283f74221` |
| `apps/capture/rpi/imgcheck/gui.py` | Ohjelman lähdekoodi | Uusi | `597cd34aa75e6508f01658298749caa3f8fc44d842009d851ef9c1302db6eae6` |
| `apps/capture/rpi/imgcheck/photometry.py` | Ohjelman lähdekoodi | Uusi | `c925b27b5a2fd9363bfa168f11843b59ed38f92c0d2538faf220f9c093b1b594` |
| `apps/capture/rpi/imgcheck/regions.py` | Ohjelman lähdekoodi | Uusi | `2e6f0a2b33f231f91f8daf42b386bc8521ba6f98b214c90ff4dd6a36a0ce918a` |
| `apps/capture/rpi/imgcheck/review.py` | Ohjelman lähdekoodi | Uusi | `99099d80784417d769ff256091f9f07faa013c9a4a2ecb1b1796aed96992488d` |
| `apps/capture/rpi/rpi_still/__init__.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `d11c8282601b2abcd04c0fdd4e45b4b1d0a31b32c641e1a5025484303a3485f3` |
| `apps/capture/rpi/rpi_still/rpi_still_backend.py` | Paketin tukimoduuli / vertailuohjelma | Eri sisältö | `0d3ed1fb6facf5d8083ec39919d303d1b8057934e8b40f9181ef8c1b08d98552` |
| `apps/capture/rpi/rpi_still/rpi_still_deps.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `f0da76e5ef2d04487595d3997e725c22c3777dee9cc5e7058ed21550afb6ef39` |
| `apps/capture/rpi/rpi_still/rpi_still_storage.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `f4ef3bda78c8fd92ee2a1c5d8b0649be8c563b9f369825d5706d9cd8fa8e4e3a` |
| `apps/capture/usb/camera_shared/__init__.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `ed77f06d89d3c7646f9c7d3d82e834e3366772945da78a09328dd1fb95b7dd23` |
| `apps/capture/usb/camera_shared/camera_common.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `ec3cb0255f14ca291f65f186b3fc2db9e64bc6949e9b6d377a9f874c4792f84e` |
| `apps/capture/usb/camera_shared/camera_preview.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `726cd7737a062675c12318704e5c2f532a6b6fdf26be979eb9a890dfa5159021` |
| `apps/capture/usb/camera_shared/camera_session.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `e821294253044254c18a0194f2e8509883ef5fd01b94820448e13508a28b805e` |
| `apps/capture/usb/camera_shared/controls.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `52cab451f8b13ff96d943e7443d4ccab266701fbc95303cad637f737a987f720` |
| `apps/capture/usb/camera_shared/errors.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `76e5604c7be08ed0ae2f0745e8a9be8c2793a070d2a0248274e445e3fa82acfc` |
| `apps/capture/usb/camera_shared/exposure_stats.py` | Paketin tukimoduuli / vertailuohjelma | Uusi | `91a5b993ba3f6afd21368dcf25fcdde76eac1a39eed8546f2b0980f0b5e43f2e` |
| `apps/capture/usb/camera_shared/iso.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `1e2df2a3e50975bcbe6b92e52bf1f2bc098d69d7479178cbadf4e1d966558187` |
| `apps/capture/usb/camera_shared/roi.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `d637f9f132f2396aa5ad56614e35b0ec9249b176374d1ca89d79eedd2ae60b6e` |
| `apps/capture/usb/camera_shared/roi_common.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `fe84ced5eb7f2c25c07b0c3314b7027e2a5bb35807fa3235b2f0fc7fe49417f1` |
| `apps/capture/usb/capture_common/__init__.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `39bcf2788098bfd69829b866fe28cfe6b9d0082cc9dba4b4ca4229bb123bd007` |
| `apps/capture/usb/capture_common/files.py` | Paketin tukimoduuli / vertailuohjelma | Eri sisältö | `aa272a0b3b477a871090120d1611f3a3e3f4da43a84a3f3a4df96b7b51df1d82` |
| `apps/capture/usb/capture_common/logfile.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `dc252a64e69b3b2a1d0e885fe6194e2a0edfdefc4962286049992933347575cf` |
| `apps/capture/usb/capture_common/values.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `57335facc31fd13be5243ef6517f8e9e56bfc0db0e44bd7d0863d0155af514d7` |
| `apps/roi/editor/roi-camera-rpi.py` | Paketin tukimoduuli / vertailuohjelma | Eri sisältö | `d315a954e47f04f4d8b5251d2a91ae3f6931232fc538d90ae961d508d7d34716` |
| `docs/cam-imgcheck/KAYTTO.md` | Dokumentaatio / aiemmat testitulokset | Uusi | `0ddb605eb7fbb24a4e8ca2e2d59b8169715288b8189b0a78a04303eb71c9ceac` |
| `docs/cam-imgcheck/LAITETESTIT.md` | Dokumentaatio / aiemmat testitulokset | Uusi | `98816b040ed44a9d0c214410ec65de766bc2d55602270ef246baa804a21ca4c7` |
| `docs/cam-imgcheck/MUUTOKSET.md` | Dokumentaatio / aiemmat testitulokset | Uusi | `39ab312ac17e321a1e9e4a376b67095e9bddffde2f713a1312c906a965507259` |
| `docs/cam-imgcheck/REGRESSIOT.txt` | Dokumentaatio / aiemmat testitulokset | Uusi | `a778e43c851ee2df5a7ba3393e8f129870fa0251d18713ec80e94129c05d3b5f` |
| `docs/cam-imgcheck/TESTIRAPORTTI.md` | Dokumentaatio / aiemmat testitulokset | Uusi | `81dda5ae6c279159741d9b8b866459d0d718e16adddb6a7be525977a2766e1b5` |
| `docs/cam-imgcheck/WYSIWYG.md` | Dokumentaatio / aiemmat testitulokset | Uusi | `6597c6dd494a22d6dd10254a33dc01eabd9217085e5a42a5a25f7d5e37820055` |
| `examples/cam-imgcheck/roi.json` | Esimerkkikonfiguraatio | Uusi | `479d2af9b1d296faf1e4bca675e181c88ce6671c6d9eec42db3dd197258c0f3f` |
| `scripts/install-cam-imgcheck.py` | Erillinen asennusapu | Uusi | `65ca1c59bd53dc57a602cfd5f85de186bd542fb7a17c976eab4f29160364bae2` |
| `shared/usb-tools/camera_tests_10/camera_common.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `4e9ab50e013cbe4d4018bc15a97e4d91d5b771793f4130034e6a2abb83b994d7` |
| `shared/usb-tools/camera_tests_10/camera_defaults.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `7db6e1bd78fd22fc45ac66050d409d2ff4f05e41fd3c42a1f933881e6abe3e4b` |
| `shared/usb-tools/camera_tests_10/camera_rpi.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `069eee85abc5661d7cdaa6be607031b9944b6b8768337ea7e32006355e3bcd2e` |
| `shared/usb-tools/camera_tests_10/cli_input.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `a8f1f3930d849c60b61c676f4a2fc7918736062d5f7d889a87a1e0b7e3c77b2f` |
| `shared/usb-tools/camera_tests_10/roi_common.py` | Paketin tukimoduuli / vertailuohjelma | Identtinen | `0e8f0e50a7ee908ab281d12aa62d6ee07b7bcadee60466f3d6ab3ff97d441867` |
| `tests/rpi_camera/test_camera.py` | Regressiotesti / testi- tai laiteajuri | Identtinen | `3f4ee288941b87e44065095be768e2640a80d9b3c866c1864896c0a0b45c7d01` |
| `tests/rpi_imgcheck/hardware_acceptance.py` | Regressiotesti / testi- tai laiteajuri | Uusi | `b3ebd0a57def40220139f90e50de251074a8844ea9f296a06d3341c2d1d43f1a` |
| `tests/rpi_imgcheck/pi_inventory.py` | Regressiotesti / testi- tai laiteajuri | Uusi | `8bb1823d08ca2c426708968fa654407d94b7d36f20ae8a9725b451dbbb6fae01` |
| `tests/rpi_imgcheck/test_imgcheck.py` | Regressiotesti / testi- tai laiteajuri | Uusi | `6a70c892c17dc435694dfa465fb8206a4a739d3d593053198bf6c2f782394b78` |
| `tests/rpi_imgcheck/wysiwyg_acceptance.py` | Regressiotesti / testi- tai laiteajuri | Uusi | `b1ac76fc264d4b3a1c8f643f21af9eb261f3b1c280f83c88e44a43ed6c8da337` |
