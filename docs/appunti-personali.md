# Appunti personali come preparazione (04/12/2026)

Valentino carica gli appunti scritti a mano (scansioni PDF) per corso in `<cartella corso>/appunti_personali/`.
Nome file: `AAAA-MM-GG_<tema>.pdf` (la data è quella degli appunti). La trascrizione arriva dalla cache OCR esistente
(`~/.studyhub/ocr/<sha256>.json`), quindi l'indicizzazione non chiama nessun modello.

## Cosa deve succedere
1. **Non sono materiale nuovo**: `study/bank.py` non crea unità di studio dai documenti con `/appunti_personali/` nel
   percorso (niente nuovi argomenti, niente nuova domanda). Restano indicizzati per la ricerca e il tutor.
2. **Copertura degli argomenti** (`study/coverage.py`, nessuna chiamata AI): per ogni documento di appunti personali
   con testo, trova gli argomenti `study_topics` (non nascosti) dello stesso corso trattati negli appunti.
   Metodo locale e prudente: similarità tra nome+riassunto dell'argomento e i chunk del documento, con embeddings se
   presenti (colonna `chunks.embedding`, stesso modello dei topic se esiste, altrimenti BM25/FTS sui termini
   significativi, senza stopword). Soglia conservativa: meglio perdere una copertura che inventarla. Salva in una
   tabella nuova `topic_coverage(topic_id, doc_id, score REAL, page INTEGER, covered_on TEXT, PRIMARY KEY(topic_id, doc_id))`
   (migrazione in coda, `CREATE TABLE IF NOT EXISTS`). Ricalcolo idempotente per documento.
3. **Effetto sul carico** (`study/workload.py`):
   - argomento coperto → niente voce «Lettura appunti» (teoria) per quell'argomento; gli esercizi restano;
   - credito di studio: 20′ per pagina di appunti personali con data ≥ `prep_updated_at` del corso (o tutte se la
     preparazione non è mai stata dichiarata), sommato ai crediti esistenti senza doppioni;
   - `GET /api/plan/workload` aggiunge per corso `appunti`: {documenti, pagine, argomenti_coperti, crediti_h}.
4. **CLI** `studyhub appunti [corso]`: indicizza i corsi indicati (o quelli con cartella `appunti_personali`),
   ricalcola la copertura, stampa per corso documenti/pagine/argomenti coperti (nomi) e manda
   `brain_events.send("studyhub.carico_aggiornato", {"course_id": id})` per ogni corso cambiato.
5. **API** `GET /api/courses/{id}/coverage` (token) → elenco argomenti coperti con documento, pagina e punteggio;
   nella pagina Piano, nel riquadro «Carico per esame», una riga sotto il corso: «Dai tuoi appunti: N argomenti, M pagine».

## Test
Esclusione dalle unità, copertura con fixture (argomento presente vs assente, soglia), idempotenza, effetto su teoria
e crediti, data degli appunti rispetto a `prep_updated_at`, CLI ed evento, API con token.
