# CamPreview RPi v1.0 – testausraportti

Päiväys: 29.10.2026. Ohjelmallinen hyväksyntä: **PASS**.
Laitteistohyväksyntä odottaa erillistä lupaa. Fyysistä kameraa ei avattu,
kameroita ei luetteloitu oikealla laitteistolla eikä laitteistotestejä ajettu.

## Vertailukoodi ja rajaus

Portin lähtökohta on nykyinen `apps/calibration/camera-characterization/campreview-usb.py`
v0.11 (2015 riviä). ROI Camera ja Camera RPi toimivat kameraohjausten ja
resurssien käsittelyn vertailukohtina. Vanhaa PiCamera-esikatselua käytettiin
vain toiminnalliseen vertailuun. C++ `cam-preview` säilyy muuttamattomana.

AF/WB-kontrollit, etäisyysmuunnokset, readback-toleranssit, kameran tunnistus,
rpicam-konfiguraatio ja ROI JSON -validointi käytetään nykyisistä moduuleista.
Previewn asynkroninen seuranta on rajattu sovitus: se ei kutsu ROI Cameran
blokkiin jäävää still-varmennussilmukkaa. Ohjauslogiikan alkuperäisiä ohjelmia
ei muutettu. 40 vertailulähteen ennen/jälkeen SHA256-tiivisteet ovat samat.

## Ympäristö ja komennot

Testit ajettiin `envrun rpi` -ympäristössä:

- Python 3.13.13, `/opt/rpi/bin/python`.
- Picamera2 0.3.37.
- libcamera 0.7.2+rpt20260817-1 (järjestelmäpaketit).
- OpenCV 4.10.0, NumPy 2.4.3.

Paketteja ei asennettu. `lab314`-ympäristöä ei käytetty.

| Tarkistus | Tulos |
|---|---|
| `envrun rpi tests/rpi_preview/test_campreview.py` | **47/47 PASS**, viimeinen ajo 1,302 s |
| `envrun rpi tests/rpi_roi_camera/test_roi_camera.py` | **94/94 PASS**, 2,570 s |
| `envrun rpi tests/rpi_camera/test_camera.py` | **36/36 PASS**, 1,711 s |
| Uusien viiden Python-tiedoston AST/syntaksi | PASS |
| Loppuvälilyönnit uusissa Python-tiedostoissa | Ei havaintoja |
| `campreview.py --help` / `--version` | PASS, ei kameraa |
| Help/import toisesta työhakemistosta ilman Picamera2/libcamera-moduuleita | PASS, osana esikatselutestejä |
| Suojattujen vertailulähteiden tiivisteet | 40/40 muuttumattomia |

Olemassa oleva ROI Camera -testisarja tulostaa GDAL/libavif-yhteensopivuusvaroituksen
(build 1.2.1, runtime 1.4.1). Sarja läpäisee; ympäristöpaketteja ei muutettu.

## Testattu ilman kameraa

- CLI, parametrien ristiriidat, indeksivalinta ilman mallioletusta.
- Sensorimoodien/resoluutioiden valinta, oletuksen kohtuullinen koko,
  eksplisiittinen MAX, FPS-fallback ja strict-rajaus.
- Konfiguraation periytyminen ja CLI-etusija.
- Ensimmäinen kuva poikkeavan tai puuttuvan readbackin aikana: ei odota
  useita kuvia, WB:tä, valotusta tai AF:n valmistumista.
- Yhden uusimman kuvan puskuri: 100 saapunutta kuvaa ennen pump-käsittelyä
  tuottaa viimeisimmän kuvan ilman kasvavaa työjonoa.
- Callbackin kopioitu kuva/metadatapari ja lainatun requestin omistajuus.
- Vanha SensorTimestamp ei julkaise uutta kuvaa tai varmennusta.
- Ohjausta edeltävät kuvat näkyvät varmentamattomina eivätkä edistä varmennusta.
- Asynkroninen kolmivaiheinen osumavarmennus, myöhemmän poikkeaman aiheuttama
  varmennuksen peruminen, ERROR-aikaraja ja palautuminen.
- ExposureTime-yksiköt, analoginen gain, AE:n vapautus, kameran rajat,
  FrameDurationLimits ja pitkän valotuksen kokonaisvarmennusbudjetti.
- WB Auto/Manual, parivaatimus ja hyväksytyn ROI Cameran float32-readback.
- AF Auto/Lock/Distance/Raw, epäonnistuminen/timeout, Restore, nolla ja ääretön.
- LensPosition 0 ja 15: myöhäinen osuma kuvassa 16 saa vahvistukset kuvissa
  17–18. Manuaalinen AfState=Idle on sallittu; optista terävyyttä ei väitetä
  varmennetuksi. Muiden manuaalikontrollien ehdot säilyvät erillisinä.
- AF-tehtävän aikana saadaan esikatselukuvia; AF:n valmistumista ei odoteta
  kamera-callbackissa tai GUI:ssa.
- ROI JSON 1.0, prioriteetit, keskitetyt ROI-moodit, FOV, referenssiresoluutio,
  ScalerCrop-muunnos, uusi virrakohtainen ScalerCrops ja kameraprovenienssi.
- Puuttuva/epäsopiva fyysisen ROI-referenssin tieto ei johda hiljaiseen siirtoon.
- ROI/FOV, kierto, grayscale, inverse, osoittimeen keskitetty zoom ja freeze.
- Freeze säilyttää kuvan oman metadatan ja kamera jatkaa uusien kuvien vastaanottoa.
- Näyttöpikanäppäimet eivät kirjoita kameraohjaimia; fullscreen paluu
  asentaa hiiricallbackin uudelleen.
- E/W/A:n virheellinen syöte, epäonnistunut komentopyyntö ja jatkaminen.
- Terminaalivalikko ei pysäytä GUI:ta; Q peruu odottavan terminaalisyötteen.
- Ikkunan sulku, Ctrl+C, epäonnistunut start, virheellinen frame ja idempotentti release.
- FPS lasketaan kuvien aikaleimoista eikä kopioida moodin ilmoitetusta FPS:stä.
- SensorTemperature-varoitus on erikseen asetettu diagnostiikkaraja.
- Preview-istunto ei luo kuvia tai session tiedostoja.

Testit estävät oikean kameratehtaan, kameratunnistuksen ja oikean GUI-ikkunan
avaamisen. Mock-kamera tuottaa kuvakohtaista metadataa ja NumPy-kuvia;
OpenCV:n geometria/kuvamuunnokset suoritetaan oikeasti. Testiajat ovat
mock-sarjojen aikoja, eivät fyysisen esikatselun suorituskykymittauksia.

## Tunnetut rajat ja seuraava hyväksyntä

1. Varsinainen FPS, käynnistysaika, sensorimoodien näkökenttä, kanavajärjestys
   ja CPU-/muistikuorma on mitattava Raspberry Pi:n kameroilla.
2. ROI JSON 1.0 ei yksin sisällä fyysistä referenssirajausta. Ilman ROI Cameran
   sivutiedostoa oletetaan sama täysi FOV ja kuvasuhde. Rajattu nykyinen FOV
   hylkää ROI:n ja näyttää virheen; se ei estä FOV-esikatselua.
3. ScalerCrops/ScalerCrop sekä kuvaan kohdistus eri sensorimoodeilla on
   varmistettava todellisilla kuvilla. ROI-sivutiedoston on kuuluttava samaan
   kamerayksilöön ja referenssikuvaan.
4. AF:n todellinen ohjausviive ja optinen terävyys vaativat laitteistotestin.
   Metadataan perustuva VERIFIED koskee ohjaimen arvoa.
5. Pitkä valotus ja automaattiohjaimet voivat alentaa FPS:ää. Strict-tilan
   aikainen alitus keskeyttää, tavallinen tila varoittaa ja jatkaa.
6. SSH-fokus, hiiren kohdistus ja fullscreen riippuvat kohdekoneen
   OpenCV/GTK/Wayland/X11-ympäristöstä ja on tarkistettava työpöydällä.
7. Python-preview ei korvaa C++-toteutuksen suorituskykypainotteista käyttöä.

IMX477:n ja IMX708:n komennot ja hyväksyntäjärjestys ovat [README.md](README.md)-tiedostossa.
IMX477 tarkennetaan käsin mikrometrikiskolla. IMX708:n AF tarkistetaan sen
ilmoittamien kontrollien perusteella; NoIR ei aiheuta mallikohtaisia gain-rajoja.

## Luodut tiedostot

- `apps/capture/rpi/preview/campreview.py`
- `apps/capture/rpi/preview/preview_backend.py`
- `apps/capture/rpi/preview/preview_geometry.py`
- `apps/capture/rpi/preview/preview_deps.py`
- `apps/capture/rpi/preview/README.md`
- `apps/capture/rpi/preview/TEST-REPORT.md`
- `tests/rpi_preview/test_campreview.py`

Olemassa olevia sovelluksia tai yhteisiä moduuleita ei muutettu. Työpuun
valmiit USB/VRecorder-muutokset jätettiin ennalleen. AGENTS.md-ohjetta ei
löytynyt. Git-indeksiä tai committeja ei muutettu eikä seuraamattomia tiedostoja
poistettu.
