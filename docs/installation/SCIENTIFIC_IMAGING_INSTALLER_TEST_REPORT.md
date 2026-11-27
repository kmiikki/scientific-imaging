# Scientific Imaging sovellusasennin v1.0 — testit 14.11.2026

> Ensimmäisen toteutusvaiheen historiallinen raportti. C++- ja USB Full -esteet on sittemmin korjattu; katso [viimeistelyraportti](SCIENTIFIC_IMAGING_INSTALLER_FINALIZATION.md).

## Hyväksytyt testit

| Tarkistus | Todellinen tulos |
|---|---|
| Kamerattomat regressiot Niobiumilla | 22/22 PASS: 14 olemassa olevan payload-moottorin testiä + 8 rajattua ohjain-/virhetestiä |
| Python-elinkaari | asennus, KEEP-uusinta, muuttuneen version päivitys, diagnostiikka ja poisto PASS |
| Python-päivitysvirhe | injektoitu virhe palautti vanhan payloadin ja sen omistajuusmanifestin |
| Vieras/muuttunut tiedosto, linkki, väärä tulkki, puuttuva riippuvuus | turvallinen hylkäys; vieraita tiedostoja ei poistettu |
| Keskeytynyt alkuperäisen moottorin julkaisu | olemassa olevan TERM-testin palautus PASS |
| C++-komponentin build-virhe, synteettinen | vanha binääri säilyi, seuraava Python-komponentti käsiteltiin; JSON-virhe ja PARTIAL/2 |
| C++-julkaisun loader-/manifestivirhe, synteettinen | vanha komento ja manifesti palautuivat, uusi runtime poistui |
| SUCCESS/0, PARTIAL/2 ja FAILED/1 | erilliset tulokset PASS |
| C++-poiston eristys | vain hallittu native-runtime poistui, vieras tiedosto säilyi |
| Ubuntu 24.04.5 x86-64 | video-timing.py asennus eristettyyn kohteeseen, help, diagnostiikka, KEEP-päivitys ja turvallinen poisto PASS |
| Ubuntu-tulkki | todellinen nykyinen `science/bin/python3`, Python 3.14.10 / OpenCV 5.0.0; juuri luettiin olemassa olevasta asennuksesta |
| Pi OS Trixie / Pi 5 8 Gt ARM64 | nykyinen vrecorder-full-rpi.py asentui `/opt/sci/bin-rpi/`-polkuun PASS |
| Pi-kameratulkin käynnistys | shebang `#!/opt/rpi/bin/python3`, root:root 0755, --help ja --version PASS |
| Pi normaali login-Bash + aktiivinen lab314 | Full ja cam-imgcheck löytyivät PATHista ja käynnistyivät /opt/rpi-tulkilla PASS |
| Pi tuotantoasennuksen diagnostiikka ja päivitys | Full RPi PASS / KEEP; aiempi cam-imgcheck 0.1.2 tarkistui muuttumattomana |
| Pi yleisohjelma | video-timing.py käyttää `/opt/lab314/bin/python3`:a; help, diagnostiikka, KEEP ja eristetty poisto RAM-levyllä PASS |
| Pi poiston turvallisuus | vieras tiedosto säilyi; tuotannon Full/cam-imgcheck säilyivät |
| Pi kamerakuva ja FFV1 | IMX477, 640×480, 10 fps, pyydetty 1 s; 11 vastaanotettua ja tallennettua kuvaa |
| Sensorileimat | ensimmäisen ja viimeisen erotus 0,999974 s, 10,000260 fps, ei havaittuja sensorigappeja |
| Full finalisointi ja julkaisu | `completed`, `integrity=clean`, `publication_performed=true`, CRC- ja payload-tarkistukset PASS |
| Julkaistun MKV:n täydellinen dekoodaus | FFprobe count_frames=11, codec=ffv1; FFmpeg null-dekoodaus ilman virhettä PASS |
| Full preview | oikean X11-istunnon preview on, headless false; 25 näytettyä kuvaa, window_open true; ei visuaalista käyttäjäkatselmusta |
| Lähdekoodin säilyminen | 590 apps/shared/platform-tiedostoa vastasi paikallisen repon alkuperäisiä tavuja |

Kameratestin aineisto oli tarkistetussa `/dev/shm`-tmpfs:ssä (4 GiB, ennen ajoa
noin 4 GiB vapaana). Yksi 640×480/1 s tallenne kulutti vain muutamia megatavuja.
Testihakemisto poistettiin EXIT-trapilla myös testiajurin virheissä.
Tuotantotallennuksen ext4-hyväksyntä on aiemmassa
[VRecorder-dokumentissa](../architecture/VRECORDER_STORAGE_FILESYSTEM_RPI_LINUX.md);
sitä ei väitetä uudeksi tämän asentimen microSD-tallennustestiksi.

Full säilytti alkuperäisen käytäntönsä mukaiset yksityiset `.live.mkv`-,
sensoriledger-, CRC- ja packet hash -auditointiaineistot. Ne erotettiin
julkaistusta `record0001.mkv`:stä. `.pending`-tiedostoja ei jäänyt. Testin
ensimmäinen stdin-ohjaus ja sen jälkeen liian tiukka yhden MKV:n oletus
korjattiin vain testiajurissa. Sovellusta ei muutettu. Lopullinen tarkistus
kohdistui julkaistun MKV:n 11 kuvaan ja täydelliseen dekoodaukseen.

## Todettu osittainen onnistuminen / estyneet komponentit

Valinnaisen cam-preview'n todellinen Meson/Ninja-käännös tehtiin samalla
historiallisella profiililla, enintään kahdella työllä RAM-levyllä. Pi:llä
kehityskirjastot löytyivät. Ensimmäinen käännös pysähtyi Span-deprecation-
varoitukseen werror-asetuksella. Käyttäjän hyväksymän rajatun varoituslipun
jälkeen todettiin myös varsinainen `libcamera::Span`-määrittelyvirhe.
Molempien ajojen jälkeen valittu Full RPi asennettiin/tarkistettiin onnistuneesti.
Loppuyhteenveto oli **PARTIAL**, ei SUCCESS. Viimeinen virhesyy säilyy Pi:n
`/opt/sci/lib/.sci-apps-v1/cam-preview-last-error.json`-tiedostossa.

Uutta toimivaa C++-binääriä ei julkaistu. Vanhaan `/usr/local/bin/cam-preview`-
tiedostoon ei koskettu; sen aiempi riippuvuus `libcamera.so.0.7` puuttuu nykyisestä
järjestelmästä. Asentimen vanhan toimivan native-version säilyminen varmistettiin
synteettisillä testeillä, ei väittämällä tätä ennestään rikkoutunutta binääriä
toimivaksi. Ei lähdekorjausta, ABI:n vaihtoa tai kirjastojen asentamista.

USB Fullin kahden native-apurin kohdekohtainen paketointi on näkyvästi estetty.
Niitä ei kopioida kehityskoneelta ARM64-laitteelle. Trixie-malliasentimen
[puuttuvat kehityspaketit](TRIXIE_BUILD_DEPENDENCIES.md) on raportoitu;
`rpi-images`-repositorioon ei tehty muutoksia.

## Tekemättä jääneet testit ja rajat

- C++-preview'n onnistunut oikea käännös, native-version oikea päivitys ja
  kameran graafinen testi: EI TEHTY, lähdeyhteensopivuuseste.
- Kaikkien 47 luetteloidun komponentin toiminnallinen hyväksyntä: EI TEHTY.
- IMX708:n uusinta asennetulla Fullilla: EI TEHTY; aiempia laitetestejä ei
  toistettu tarpeettomasti. Asentimen kamera-smoke tehtiin IMX477:llä.
- USB-kameroiden tai Windowsin testi: EI TEHTY.
- Neljän Pi:n puhdas Trixie-malliasennus, virran katkeaminen kesken päivityksen,
  GitHub-julkaisu ja julkaistun ZIPin noutotesti: EI TEHTY.
- PATH-asetusten uusi järjestelmäasennus Ubuntuun: EI TEHTY. Ubuntu-testissä
  suora komento käynnistettiin eristetystä asennuspolusta; nykyiset
  Bash-/Science-asetukset säilytettiin. Asennin ei muuta shell-profiileja. Sudon suppea PATH aiheutti vain varoituksen root-diagnostiikassa; tavallisen käyttäjän login-Bashin PATH-testi läpäisi.

## Toisto

Kamerattomat pienet testit käyttävät automaattisesti poistuvaa `/tmp`-aineistoa
Niobiumilla. Pi:n pieniin testiaineistoihin käytetään kapasiteetin tarkistamisen
jälkeen `/dev/shm`:ää; `/tmp`:n tyyppiä ei oleteta muilla Pi-asennuksilla.

```sh
findmnt -T /tmp
findmnt -T /dev/shm
df -h /tmp /dev/shm
PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B -m unittest discover \
    -s scripts/install/tests -v
```

Asennus-/diagnostiikkakomennot ovat [käyttöohjeessa](SCIENTIFIC_IMAGING_APPS.md).
Kamerattomat testit eivät korvaa natiivikirjastojen tai oikean kameran hyväksyntää.

## Sovittujen ratkaisujen noudattaminen

Sovitut `/opt/sci/bin`, `bin-rpi`, `lib` ja ympäristöt säilyivät. Nykyinen
RPi Full paketoitiin, FIFO/PyAV/tallennuslogiikka säilyi. Uusia sovelluswrappereita,
APT-/Conda-/pip-asennuksia, Git-committeja tai pushia ei tehty.

**Hyväksytty rajattu poikkeama:** käyttäjän nimenomainen lupa lisätä nykyisen
Meson-kutsun `-Wno-error=deprecated-declarations`-lippu. Muita poikkeamia ei ole.
C++-komponentin sisällyttäminen perustuu käyttäjän tämän tehtävän lisävaatimukseen.

**Ehdotukset, ei toteutettu:** rajattu cam-preview-forkin libcamera 0.8
-yhteensopivuuskorjaus; kehityspakettien lisäys Trixie-malliasentimeen sen omassa
tehtävässä; Full USB -natiiviapureiden tarkasti määritelty ABI-paketointi.
