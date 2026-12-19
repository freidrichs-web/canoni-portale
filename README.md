# canoni-portale

Accordi territoriali per i contratti d'affitto a **canone concordato** (legge 431/1998, art. 2 comma 3, e D.M. 16 gennaio 2017): testi degli accordi e fasce di oscillazione dei canoni (valori minimi e massimi in €/m² per zona) dei comuni principali.

## File

| File | Contenuto |
|---|---|
| `dati/documenti.csv` | Ogni documento scaricato: comune (codice Istat), titolo, indirizzo ufficiale, file di testo, metodo (`testo` o `ocr`), data |
| `dati/comuni/<codice_istat>/<documento>.txt` | Testo completo dell'accordo o dell'allegato |
| `dati/comuni/<codice_istat>/<documento>_fasce_lette.csv` | Righe che sembrano fasce di oscillazione (zona, valori letti, minimo, massimo), lette in automatico: **da verificare** |
| `dati/fasce_verificate.csv` | Fasce controllate sul testo dell'accordo: comune, data dell'accordo, tipo di contratto, zona, subfascia, minimo, massimo, unità (€/m² al mese o all'anno, come nell'accordo), fonte. Lo script non lo modifica mai: è il file da usare nel sito |
| `dati/stato.json` | Impronta e dati di ogni documento letto |
| `fonti.json` | Per ogni comune le pagine ufficiali e i PDF diretti |

## Perché le fasce vanno verificate

Ogni accordo è scritto in modo diverso: zone con nomi o con mappe, subfasce, valori al mese o all'anno, maggiorazioni per arredo, classe energetica o durata. La lettura automatica trova le righe con una zona e degli importi, ma solo una persona può dire con certezza quale valore vale per quale zona. Per questo i valori letti finiscono in `_fasce_lette.csv` e quelli controllati in `fasce_verificate.csv`.

Le fasce di Cagliari (accordo del 26/03/2026) sono già verificate: lette dal PDF di APCI e confrontate con l'allegato del Comune.

Napoli ha due accordi validi insieme, controllati sulle pagine originali (allegato B): quello del 05/05/2025 (Confproprietà, Unsicasa e altri) e quello del 24/07/2025 (Confedilizia, SUNIA e altri). Tutti e due dividono la città in 7 aree omogenee con un minimo e un massimo in €/m² all'anno, validi per tutti i tipi di contratto. Dentro la banda ci sono 4 fasce (1–25%, 26–50%, 51–75%, 76–100% tra minimo e massimo) scelte in base a quanti dei 20 elementi caratteristici ha la casa; le maggiorazioni (durata oltre 3 anni, arredo, vista) sono diverse nei due accordi e restano nei testi. L'elenco delle strade di ogni area (allegato A) è nel testo dell'accordo e va ancora trasformato in dati.

In uno stesso comune possono valere più accordi, firmati da associazioni diverse: tutti i documenti trovati vengono salvati.

## Come funziona

Per ogni comune lo script apre le pagine di `fonti.json`, cerca i link ai PDF dell'accordo e degli allegati e scarica solo quelli nuovi o cambiati. Salva il testo (con OCR in italiano se il PDF è una scansione) e prova a leggere le fasce. I PDF non restano nella repo. I siti che rifiutano i server di GitHub vengono raggiunti con proxy pubblici italiani (traffico HTTPS cifrato).

Per aggiungere un comune: una nuova voce in `fonti.json` con il codice Istat, la pagina ufficiale o l'indirizzo del PDF.

## Aggiornamento

Il workflow gira ogni lunedì, o a mano da Actions → *Aggiorna canoni concordati* → *Run workflow*.

**Ricerca di accordi nuovi, una volta al mese.** Il primo lunedì del mese lo script legge anche le sitemap dei siti dei comuni (campo `siti` in `fonti.json`) e delle associazioni (`_siti_associazioni`) e cerca pagine con parole come *canone concordato* o *accordo territoriale* nell'indirizzo. Le pagine nuove o cambiate dall'ultima volta vengono lette subito, finiscono in `dati/scoperte.csv` e il workflow apre una issue con l'elenco, così arriva una notifica. Le fasce trovate in un accordo nuovo vanno comunque controllate a mano prima di passare in `fasce_verificate.csv`.
