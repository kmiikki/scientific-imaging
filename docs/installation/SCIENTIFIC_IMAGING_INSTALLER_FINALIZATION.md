# Asentimen viimeistely ja julkaisuvalmistelu — 14.11.2026

## Toteutettu

**C++-preview: KORJATTU.** Libcamera 0.8 poisti aiemmin epäsuorasti saatua
Span-määrittelyä, nimesi enum-arvoja uudelleen ja muutti rotation-funktion
palauttamaan optional-arvon. Pienet lähdemuutokset:

- `core/buffer_sync.hpp`: eksplisiittinen `libcamera/base/span.h`-include.
- `core/options.cpp`: samojen CFA-, metering-, exposure- ja AWB-valintojen
  nykyiset enum-nimet; rotation-tuloksen optional-tarkistus säilyttää virheellisen
  kulman hylkäämisen.
- `core/rpicam_app.cpp`: sama manuaalinen flicker-valinta nykyisellä enum-nimellä.

Meson/Ninja, feature-profiili ja aiemmin hyväksytty
`-Wno-error=deprecated-declarations` säilyivät. Muita varoitusvirheitä ei
poistettu käytöstä. Ei uutta wrapperia, riippuvuutta tai rakennusjärjestelmää.
Korjaus ja onnistunut käännös koskevat testattua libcamera 0.8.0 -ympäristöä.

**USB Full: PAKETOITU UBUNTUUN.** Nykyinen `native/build.sh` kääntää
`packet_bridge`- ja `ffv1_crc`-apurit väliaikaiseen payloadiin valitun, nykyisen
Science-ympäristön FFmpeg SDK:lla. `PKG_CONFIG_LIBDIR` rajaa SDK-haun saman
ympäristön lib/share-pkgconfig-hakemistoihin. Valmiita kehityskoneen binäärejä
ei kopioida tai lisätä versionhallintaan.

Nykyisen manifestin valinnainen `native_executables`-kenttä lisää vain näille
kahdelle tiedostolle 0755-oikeuden. Tarkistussummat, alkuperäinen sisäinen
polku, diagnostiikka, päivitys ja poisto käyttävät samaa payload-moottoria.
Apurien lataus ja käyttöohjekäynnistys tarkistetaan; libav-kirjastojen täytyy
ratketa valitun Science-ympäristön sisälle. USB Fullin tallennuskoodiin tai
natiivien apurien lähde-/build-tiedostoihin ei tehty muutoksia.
RPi USB Fullin ABI-/laitetesti on tämän Ubuntu-paketoinnin ulkopuolella.

## Testit — vain muutokseen liittyvät tarkistukset

| Tarkistus | Tulos |
|---|---|
| Pi 5 / 8 Gt, Trixie, libcamera 0.8.0: nykyinen Meson/Ninja-resepti | PASS |
| Asennettu `/opt/sci/bin-rpi/cam-preview`, loader-tarkistus myös käännöshakemiston poistumisen jälkeen | PASS |
| IMX477:n oikea X11/EGL-preview, 5 s, ohjelman paluukoodi 0 | PASS |
| Ikkunasta 1,5 s avaamisen jälkeen otettu kamerakuva tarkastettu | PASS, näkyvä painetun testikohteen kuva; ensimmäinen välitön käynnistyskuva oli vielä musta |
| Valinnaisen komponentin todellinen, prosessikohtaisella pkg-config-haulla aiheutettu riippuvuusvirhe | PASS: PARTIAL/2; Full jatkui; toimivan preview-binäärin SHA-256 ei muuttunut |
| Normaali KEEP-päivitys ja diagnostiikka virhetestin jälkeen | PASS: virhemerkintä poistui ja sekä preview että RPi Full PASS |
| Asentimen kohdennetut ohjaintestit | 9/9 PASS, mukana yksi uusi native-manifestin oikeus-/polkutesti |
| Nykyisen payload-moottorin kaksi kohdennettua elinkaaritestiä | 2/2 PASS; vanhojen manifestien asennus/KEEP/poisto säilyivät |
| Ubuntu 24.04.5 x86-64: Full asennus eristettyyn kohteeseen, --help, diagnostiikka ja KEEP-päivitys | PASS |
| Apurit payloadissa ja 0755-oikeudet | PASS, molemmat alkuperäisissä native-poluissaan |
| Apurien runtime-kirjastot | PASS: libavformat.so.63, libavcodec.so.63 ja libavutil.so.61 nykyisen science-ympäristön lib-hakemistosta |
| Asennettu Ubuntu Full: nykyinen --synthetic-ajo, 160×120 / 5 fps / 0,6 s | PASS: completed, integrity clean; MKV dekoodautui kokonaan virheittä |
| Eristetyn Ubuntu Full -asennuksen poisto | PASS; nykyisiä tuotantoympäristöjä tai sovelluksia ei poistettu |
| IMX708, oikea Ubuntu USB-kamera, muut libcamera-versiot | NOT TESTED tässä tehtävässä |
| Laaja aiempi 22-testin kokonaisuus, pitkä tallennus/rasitusajo, kaikki sovellukset ja neljän Pi:n malliasennus | NOT REPEATED / NOT TESTED; ei väitetä uusiksi hyväksynnöiksi |

Pi:n `/dev/shm` ja `/tmp` tarkistettiin `findmnt`-komennolla; tässä laitteessa
molemmat olivat nyt tmpfs:ää. Käännös tehtiin silti `/dev/shm`:ssä, 4 GiB
kapasiteetilla ja lähes 4 GiB vapaalla tilalla. Kääntäjän rinnakkaisuus oli 2,
8 Gt laitteen käytettävissä ollut RAM riitti. Niobiumin `/tmp` todettiin tmpfs:ksi
ja siellä oli noin 15 GiB vapaana. Ubuntu-testin runtime ja syntettinen video
poistuivat TemporaryDirectory-siivoamisella myös virhetilanteessa. Pi:n
käännösväliaineisto siivoutui nykyisen asentimen finally-käytännöllä.
Kuvakaappauksia, videoita ja lokeja ei lisätty repositorioon.

## Trixien APT-riippuvuudet

Jo mukana ovat `build-essential`, `pkg-config` ja `python3`.
C++-preview’n pienin puuttuva lisäyslista on:

```text
meson ninja-build libcamera-dev libboost-program-options-dev
libexif-dev libjpeg-dev libtiff-dev libpng-dev
libdrm-dev libx11-dev libepoxy-dev
```

Lähdeperustelut ja muiden C-rakennuspolkujen erot ovat
[kehityspakettiraportissa](TRIXIE_BUILD_DEPENDENCIES.md). Näitä paketteja ei
asennettu eikä `rpi-images`-repositorion skriptejä muutettu. Kehitystyökalut
kuuluvat malliasennukseen, eivät Scientific Imaging -asentimeen tai sen
tekemiin Python-ympäristömuutoksiin. Nykyisessä testilaitteessa preview’n
vaatimat kehityspaketit olivat jo valmiina.

## Käynnistyksen nykyinen paikallinen huomio

Testilaitteessa `/usr/local/bin/cam-preview` on aiempi, tämän asentimen
ulkopuolinen binääri, joka tarvitsee puuttuvaa libcamera 0.7 -ABI:a. Sen polku
on PATHissa ennen `/opt/sci/bin-rpi`:ä. Uusi toimiva ohjelma testattiin sovitusta
`/opt/sci/bin-rpi/cam-preview`-polusta. Diagnostiikka kertoo varjostuksesta.
Vierasta binääriä ei poistettu eikä sovittua PATH-käytäntöä muutettu hiljaisesti.
Mallikoneen uusi asennus ei tarvitse tätä vanhaa binääriä.

## GitHub-julkaisuvalmius

Tekniset asennusesteet korjattiin testatuilla alustoilla. Repossa ovat nykyiset
sovelluslähteet, asennus-/diagnostiikka-/päivitys-/poistoskriptit, Meson- ja
USB-native/build.sh-rakennustiedostot, riippuvuusauditointi, käyttöohjeet sekä
[Fullin ext4-perustelu](../architecture/VRECORDER_STORAGE_FILESYSTEM_RPI_LINUX.md).
README linkittää asentimen ohjeisiin ja tähän raporttiin.

Ennen tämän työn viimeisiä dokumenttilisäyksiä Gitin seurattujen ja
ignore-sääntöjen sallimien untracked-tiedostojen rajattu inventaario kattoi
771 tiedostoa / 18,4 MB. Yksikään ei ylittänyt 5 MiB:tä eikä mukana ollut
nimeltään `.env`-, SSH-avain-, credentials-, token-, PEM/KEY/P12-tiedostoja.
Tämä on tiedostonimi-/kokoinventaario, ei koko sisällön salaisuusauditointi.
Tämän työn toimitukseen kuuluvat vain lähde-/asenninmuutokset ja dokumentit.
Nykyiset ignore-säännöt sulkevat repo-build-reports-hakemiston, build-tuotteet,
kameratallenteet ja natiivibinäärit pois ehdokkaasta.

**Julkinen julkaisu on edelleen ehdollinen:** nykyinen README kertoo
lisenssien ja kolmansien osapuolten ilmoitusten tarkastuksen keskeneräisyydestä.
Tätä ei kuitattu valmiiksi asentimen testeillä. Repossa on myös muita käyttäjän
keskeneräisiä muutoksia; lopullinen julkaisun tiedostovalinta ja GitHub-push
vaativat erillisen hyväksynnän. Julkaistua GitHub-ZIP-pakettia ei ladattu ja
testattu tässä tehtävässä. Asennus ei käytä Git-komentoja ja testikopio toimi
ilman .git-hakemistoa. Ei committia, pushia tai uutta releasea.

## Sovitut ratkaisut ja erilliset jatkotoimet

Sovitut `/opt/sci`-polut, Ubuntu science -juuren määritys, RPi:n `/opt/lab314` ja
`/opt/rpi`, suorat shebang-käynnistykset ja olemassa olevat rakennusmenetelmät
säilyivät. FIFO-, tallennus-, UI- tai exFAT-toimintoja ei muutettu.
**Poikkeamat tässä viimeistelyssä sovituista ratkaisuista: EI OLE.** Aiemmin
hyväksytty rajattu deprecation-lippu säilyy dokumentoituna.

Toteuttamattomat jatkotoimet: yllä olevan 11 paketin lisäys Trixie-malliasentimen
omaan tehtävään; testilaitteen vanhan varjostavan preview-komennon käsittely
hyväksytysti; lisenssi-/julkaisuvalinnan viimeistely. Ei automaattista
jatkokehityskierrosta, optimointia tai laajan testauksen käynnistystä.
