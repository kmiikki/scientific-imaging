# cam-imgcheck.py v0.1.2 – testiraportti

## Windowsin offline-testit

**33/33 cam-imgcheck-testiä läpäisi.** Mukana ovat kaikki v0.1.1:n 28 testiä päivitetyllä näppäinkartalla sekä viisi uutta regressiotestiä. Yksittäinen testi kattaa useita kuvakokoja, näppäimiä tai kulmia. Testit käyttävät oikeita analyysi-, renderöinti-, varmennus- ja tiedostorutiineja. Picamera2-kamera ja HighGUI-ikkunan tapahtumat on korvattu testiajureilla. Ympäristö oli Windowsin `science`, Python 3.14.7, OpenCV 5.0.0, NumPy 2.5.2 ja Pillow 12.3.0.

| Koe | Havaittu tulos |
|---|---|
| Kierto ja tallennus | Julkinen `--once` tuotti PNG- ja JPEG-kuvat kaikissa neljässä kulmassa. PNG:n jokainen kanava-arvo vastasi natiivia rajausta kierrettynä. JPEG:n purettua kuvaa verrattiin saman oikein kierretyn aineiston samalla laadulla pakattuun vertailukuvaan. |
| ROI ja hiiri | 0°, 90°, 180° ja 270° tarkistettiin erillisen koordinaattiruudukon avulla. Mukana olivat pariton suorakulmio, kuvan reunat, suurennus, pienennys, molemmat vetosuunnat sekä kuvan ulkopuoli. GUI-tapahtumasarjassa hiirtä käytettiin jokaisessa kiertokulmassa suurennetulla JSON-alueella. |
| Paneelit | T muutti aidosti piirrettävän pinnan korkeutta sekä LIVE- että REVIEW-tilassa. H toimi molemmissa T-tiloissa. Oppaan avaus/sulku, D-taustavaihto, U-lähdevaihto ja W → R -syöttö testattiin. Suppea näkymä säilytti puuttuvan stillin virheilmoituksen myös seuraavalla LIVE-ruudulla. |
| REVIEW ja viitteen eheys | S tallensi samoista still-pikseleistä eri orientaatioita. JSONin natiivialue, lähdekoko, tallennusmitat ja kulma tarkistettiin. Kiertokokeessa viite ja still vastasivat alkuperäisiä pikseleitä käänteisen kierron jälkeen. Otoksen alkuperäinen metadata, histogrammit ja WYSIWYG-vertailu säilyivät. |
| Kameran ohjaus ja valoisuus | Simuloidun ajurin avulla tarkistettiin EXP/AG/WB-takaisinluku, viive, vanhentuneen kuvan torjunta, pitkä valotus ilman preview-FPS-rajaa, AF ja mekaanisen kameran rajoitukset. Sama kuva tuotti nollaeron ja tunnettu 18 DN:n erotus havaittiin. |
| Muut v0.1.1-polut | Natiivi ROI 1.0, C–P–GP-haku, ROI/FOV-pikselit, CLI-arvot ja ristiriidat, AF-lukitus, kanavatilastot, clipping, nimivaraukset, tallennusvirheistä palautuminen sekä asennetun käynnistimen käyttö muusta työhakemistosta läpäisivät. |
| Laitetestiajurien offline-ajo | Simuloidun IMX477:n headless-protokollassa 13/13 ja simuloidun IMX708:n protokollassa 16/16 tapausta läpäisi yhdellä toistolla. IMX708-tapauksessa käytettiin 90°:n tallennuskulmaa. WYSIWYG-ajurin main-, lores- ja still-tiedostot sekä vertailulaskenta tarkistettiin molemmilla simuloiduilla malleilla, jälkimmäisellä 270°:ssa. |

Synteettinen 4:3-kuva renderöitiin oletusnäyttörajoilla. Kamerakuva oli 827 × 620 ja suppea näkymä 827 × 670 pikseliä. Analyysillä koko oli 827 × 886, analyysillä ja ohjeella 827 × 1006. Kuvapinnat mahtuivat 1920 × 1080 -alueelle. Pi:n ikkunakehykset ja tekstin luettavuus fyysisellä näytöllä tarkistetaan graafisessa hyväksynnässä.

Toista paketin omat testit puretun ZIPin juuressa, aktivoidussa `science`-ympäristössä.

```powershell
python -IB tests/rpi_imgcheck/test_imgcheck.py
python -B apps/capture/rpi/cam-imgcheck.py --version
```

ZIP-tarkistus kattaa arkiston CRC:n, kaikkien 47 tiedoston sisällön vertailun kehityskopioon sekä 33 testin uusinnan erikseen puretusta paketista.

Dokumentoitu lähdekoodikäynnistys `python -B apps/capture/rpi/cam-imgcheck.py --version` palautti version 0.1.2. Ylimääräisessä kokeessa Pythonin `-I` esti ajamasta tätä lähdepuun skriptiä suoraan, koska sisarmoduuli `imgcheck` jäi hakupolun ulkopuolelle. Yllä oleva testisarja toimii myös `-I`:llä.

## Kehityspuun muiden työkalujen regressiot

Alla olevat sarjat ajettiin erillisessä täydellisessä kehityspuussa. V0.1.1:n tallennettuun Windows-vertailuun nähden tapausten lopputuloksissa tai virhetapauksissa ei havaittu eroa. `REGRESSIOT.txt` sisältää tapauskohtaiset tiedot. Osa aiempien ohjelmien testeistä jää Windowsissa avoimeksi.

| Sarja | V0.1.2-ajo |
|---|---|
| rpi_camera | 43 tapausta. 28 läpäisi, 10 virhettä, 4 epäonnistunutta tarkistusta ja yksi 14 sekunnin aikakatkaisu. |
| rpi_preview | 50 tapausta. 49 läpäisi ja yksi epäonnistui. |
| rpi_roi_camera | 94 testiä. unittest ilmoitti 48 virhettä ja yhden epäonnistuneen tarkistuksen, mukaan lukien alitestit. |
| rpi_timelapse | 11 testiä. Yksi virhe ja yksi epäonnistunut tarkistus. |
| rpi_exposure ja rpi_calibration | 51/51 ja 6/6 läpäisi. |
| USB:n yhteiset helperit, takaisinluku ja arkkitehtuuri | 5/5, 5/5 ja 6/6 läpäisi. |

## Raspberry Pi 5 ja suorituskyky

| Koe | Käyttäjän ilmoittama v0.1.1-lähtötilanne | V0.1.2 |
|---|---|---|
| IMX477 HQ, headless | Kuvaus onnistui, exit 0. | Avoin. |
| IMX708 Wide NoIR, headless | Kuvaus onnistui, exit 0. | Avoin. |
| IMX477, HighGUI | LIVE-ikkuna avautui ja RGB/GRAY-histogrammi toimi. | Uusi näkymä, kierto, hiiri ja tallennus tarkistettava Pi:n näyttöistunnossa. |
| IMX708, HighGUI | Avoin. | GUI, kierto ja AF tarkistettava Pi:n näyttöistunnossa. |
| WYSIWYG-valoisuusvastaavuus | Kummankin kameran kuvaparimittaus avoin. | Mittaa molemmilla kameroilla vakaassa valaistuksessa. |
| Laiteversiot ja ajoitukset | Tässä työssä ei kerätty uutta inventaariota. | Kuvaus-, analyysi-, näyttö- ja tallennusajat sekä pitkän EXP:n toteuma kerätään Pi:llä. |

Tällä julkaisukierroksella ei tehty SSH-, kamera- eikä HighGUI-laiteajoa. `LAITETESTIT.md` sisältää PowerShell-siirron, lukevan inventaarion, headless-ajot ja erilliset GUI- sekä WYSIWYG-kokeet. Kohdan 6 neljän suunnan koe käyttää samaa hyväksyttyä stilliä, joten tuloksen voi todentaa pikseli pikseliltä.
