# LensPosition-päätepisteet ja etäisyyssyöttö – 29.10.2026

## Todettu hylkäävä ehto

Tutkitut alkuperäiset raportit ovat `/tmp/roi-test-imx708/`-hakemistosta:

- `roi-camera-error-20261029-050153-jziifyjp.json`: pyydetty/raportoitu LP 15.0, AfState 0, SensorTemperature 69 °C.
- `roi-camera-error-20261029-050538-ecfmpzuu.json`: pyydetty/raportoitu LP 0.0, AfState 0, SensorTemperature 80 °C.

Muuttamattomat kopiot ovat `tests/rpi_roi_camera/fixtures/`-hakemistossa.
Käyttäjän vahvistama käynnistys oli
`--camera 1 --af-mode manual --af-lock --output-dir /tmp/roi-test-imx708`,
jonka jälkeen A-valikossa käytettiin `value`-tilaa. Valotus ja gain olivat
automaattisia; raporteissa WB on auto. CLI:llä ei annettu kiinteitä
valotus-/gain-arvoja. Repositoriossa, `/tmp`:ssä tai sen tarkistetussa
hakemistopuussa ei löytynyt testiin liittyvää `rpicam.json`-konfiguraatiota.

Vanhan `_matches()`-funktion viimeiselle raportoidulle kuvalle tekemät tarkistukset:

| Ehto | LP 15 -raportti | LP 0 -raportti |
|---|---|---|
| ExposureTime | Auto: ei kiinteää vertailuarvoa | Auto: ei kiinteää vertailuarvoa |
| AnalogueGain | Auto: ei kiinteää vertailuarvoa | Auto: ei kiinteää vertailuarvoa |
| ColourGains | Auto: ei kiinteää vertailuarvoa | Auto: ei kiinteää vertailuarvoa |
| LensPosition | abs(15−15) ≤ 0.15: hyväksytty | abs(0−0) ≤ 0.01: hyväksytty |
| AfState | Ei vertailua manuaalisessa value-tilassa | Ei vertailua manuaalisessa value-tilassa |

**Hylkäävä ehto on `matches < 3` 16 kuvapyynnön kokonaisikkunan päättyessä.**
Vanha silmukka käytti yhtä 16 kuvan budjettia sekä asetuksen saavuttamiseen
että kolmen peräkkäisen tuoreen vastaavan kuvan loppuvarmennukseen. Alun
kolme kuvaa hylättiin putkiviiveen vuoksi. Esimerkiksi ensimmäinen vastaava
kuva numerolla 15 tai 16 jätti laskurin arvoon 2 tai 1 ja tuotti yleisvirheen,
vaikka viimeinen metadata oli täysin oikein.

Käyttäjän vahvistamalla Auto-valotus/gain-tilalla viimeinen raportin kuva
läpäisee kaikki arvotarkistukset. Sama virheteksti syntyy silmukan lopussa;
aikaleiman tai lukemisen välitön virhe olisi tuottanut eri virhetekstin.
Siten laskuri jäi viimeisessä kuvassa arvoon **1 tai 2**. Vanha raportti ei
sisältänyt laskuria eikä aiempia kuvakohtaisia havaintoja: siitä ei voi
päätellä kumpi arvo oli kyseessä tai saapuiko asento vasta lopussa vai
katkesiko hyväksyttävien kuvien sarja sitä ennen. Fysikaalista linssin
liikerataa tai lämpötilan mahdollista vaikutusta ei voi todeta näistä tiedoista.

Kyse ei ole nollan totuusarvotulkinnasta: vanha vertailu käytti `is not None`.
Manual-tilan Focused-vaatimus ei myöskään aiheuttanut virhettä, sillä sitä
vaadittiin vain erillisen AF-haun Auto-vaiheessa ennen lukitusta.

## Korjaus ja säilytetyt ehdot

- Asetuksen saavuttamiseen käytetään edelleen 16 yritystä, joista ensimmäiset
  kolme ovat putkiviiveen vuoksi hylättäviä.
- Jos hyväksyttyjen kuvien sarja on ikkunan lopussa kesken, sille annetaan
  enintään kaksi lisäkuvaa. Reservi ei voi aloittaa uutta sarjaa; katkennut
  sarja hylätään. Kokonaisraja on 18 pyyntöä, jokaisella rajattu timeout.
- Hyväksyntä vaatii edelleen kolme **peräkkäistä**, kaikki aktiiviset ehdot
  täyttävää kuvaa. Mitään valotus-, gain- tai WB-ehtoa ei poistettu.
- Tuoreus tarkistetaan kasvavasta SensorTimestampista. Lisäksi tarkistetaan
  Picamera2:n nykyisen flush-käytännön mukaisesti, ettei timestampista
  ExposureTime vähentämällä saatu valotuksen alku edellä asetuksen aikaleimaa.
- LensPositionin toleranssi säilyy max(0.01 D, 1 % pyydetystä arvosta).
  0.0 käsitellään arvona; None, NaN ja puuttuva metadata hylätään.
- Auto-valotuksen, gainin, WB:n ja jatkuvan AF:n liikkuvia arvoja vain
  raportoidaan; niille ei keksitä kiinteää kohdetta tai vaadita AE:n konvergenssia.
- Manuaalinen LensPosition-varmennus ei vaadi AfState=Focused. Idle on
  normaali. AF-haun algoritmin ilmoittama onnistuminen tarkistetaan omassa
  Auto-vaiheessaan, ja tämän jälkeen Manual-asento varmennetaan erikseen.

Jokaisesta luetusta kuvasta tallennetaan ehdot `requested`, `observed`,
`tolerance`, `passed`, `required`, `mode`, `reason` sekä sarjan laskuri.
AutofocusCycle, AfSearchState ja haun palauttama LensPosition ovat erillisiä
hakuehtoja. Virheviesti nimeää rikkoutuneet ehdot eikä leimaa kaikkea
LensPosition-virheeksi. Virheraportti sisältää myös kaikkien ohjausten
pyynnöt ja tilat, joita alkuperäisistä raporteista puuttui.

Interaktiivinen tarkennusvirhe tallentaa raportin ja palaa Focus-valikkoon.
`restore` palauttaa ennen valikkoa hyväksytyn LensPositionin (myös 0.0)
manuaalisena ja varmentaa sen uudelleen. Uusi asetus tai Auto on myös
mahdollinen. Epäonnistuneen muutoksen jälkeinen `cancel` yrittää palautusta;
jos palautus ei onnistu, valikko pysyy auki. Kameraa tai ROI-istuntoa ei
suljeta tämän virheen vuoksi. Ctrl-C on edelleen käyttäjän keskeytys.

## Etäisyyskäyttöliittymä

Focus-valikko: `auto`, `lock`, ensisijainen manuaalinen `distance`, sekä
asiantuntijavalinta `raw`. Aiempi `value` toimii raw-aliaksena.

`75mm`, `7.5cm` ja `0.075m` normalisoituvat 0.075 metriin ja LP-arvoon
13.333333… D. `inf` vastaa 0.0 D. Yksiköiden kirjainkoko ja välilyönnit
normalisoidaan; desimaalipilkku ja eksponenttimuoto hyväksytään. Positiivinen
luku ja tunnettu yksikkö vaaditaan. Virheellisiä tai kameran rajat ylittäviä
arvoja ei leikata sopiviksi.

`--focus-distance VALUE` ja `--lens-position VALUE` valitsevat manuaalitilan.
Niitä ei voi yhdistää toisiinsa, `--af-lock`-valintaan tai ristiriitaiseen
`--af-mode auto` -tilaan. Aiemmat eksplisiittiset manual-CLI:t toimivat edelleen.

Metadatan `requested_distance` tallentaa alkuperäisen syötteen, arvon,
normalisoidun yksikön, metrit ja infinity-tiedon. Ääretön tallennetaan
`metres: null, infinite: true`, jotta JSON ei sisällä standardin vastaista
Infinity-lukuvakiota. `actual_nominal_distance` lasketaan toteutuneesta
LensPositionista. `roi.json` ei muutu.

Etäisyys esitetään automaattisesti mm-, cm- tai m-yksikössä, mutta aina
**nimellisenä/arvioituna**. `verified` tarkoittaa vain ohjaimen arvon
metadatavarmennusta. `optical_focus_verified=false`: tämä työkalu ei todenna
optista terävyyttä eikä yksilökohtaisesti kalibroitua fyysistä etäisyyttä.

## SensorTemperature

69 °C ja 80 °C ovat raporttien kennon/moduulin sisäisiä lämpötiloja.
Niitä ei verrata ympäristön käyttölämpötilarajaan eikä käytetä tarkennuksen
hyväksymisehtona. Libcamera kuvaa mittausalueen laiteriippuvaiseksi:
[virallinen SensorTemperature- ja AF-ohjainmäärittely](https://github.com/raspberrypi/libcamera/blob/main/src/libcamera/control_ids_core.yaml).

Arvo tallennetaan hyväksyttyyn metadataan ja kuvakohtaiseen diagnostiikkaan.
Valinnainen `--sensor-temperature-warn CELSIUS` antaa terminaalivaroituksen
rajan ylityksestä. Se on käyttäjän diagnostiikkaraja, **ei** valmistajan
lämpötilaturvaraja. Oletusrajaa ei keksitä. Lämpötilahavainto ei ohita muita
tarkistuksia eikä johda automaattisiin uusiin laitteistotesteihin.

## Varmennus

Kamerattomat testit jäljittelevät molemmat päätepisteet sekä saavuttamisen
kuvalla 15 tai 16. Vanhaan 16 kuvan sääntöön jää 2 tai 1 vahvistusta; korjattu
sääntö hyväksyy vasta kuvalla 17 tai 18. Keskeytyvä sarja, vanhentunut kuva,
väärä arvo, NaN ja muiden manuaaliohjausten ristiriidat hylätään edelleen.
Muut testit kattavat retry/restore-polun, nollaan palautuksen, kirjoitusvirheen,
etäisyysmuunnokset, CLI-ristiriidat, metadatan ja lämpötilavaroituksen.

```bash
envrun rpi tests/rpi_roi_camera/test_roi_camera.py
envrun rpi tests/rpi_roi_camera/run_existing_tests.py
```

Lopullinen kameraton ajo `envrun rpi` -ympäristössä: **94/94** ROI Camera
-testiä ja **25/25** alkuperäistä regressiotestiä hyväksytty. Syntaksi ja
`--help` tarkistettiin. OpenCV:n aiempi GDAL/libavif-versiovaroitus esiintyi
edelleen; PNG-testit läpäisivät eikä ympäristöä muutettu.

Muutetut aiemmat tiedostot ovat vain `roi-camera.py`, sen `README-rpi.md`
ja `tests/rpi_roi_camera/test_roi_camera.py`. Lisäksi lisättiin tämä raportti
ja kaksi alkuperäisen virheraportin testikopiota. USB-, EXP-, AWB- ja
Sharpness-ohjelmiin, ROI-skeemaan tai alkuperäisiin testituloksiin ei koskettu.
Git-committia ei tehty.

Fyysisten päätepisteiden hyväksyntää ei ole todettu tällä korjauksella:
uusia laitteistotestejä ei suoritettu. Seuraavassa erikseen hyväksytyssä
kokeessa tarkistetaan molemmat päätepisteet ja säilytetään kuvakohtainen
diagnostiikka myös mahdollisesta uudesta epäonnistumisesta.
