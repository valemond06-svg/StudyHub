# Taratura della copertura degli appunti e segno manuale (04/12/2026)

Sui dati veri `studyhub appunti` ha trovato 0 argomenti coperti su 6 corsi: la soglia (tutti i termini del titolo,
≥3 riscontri, punteggio ≥ 0,72) è troppo severa per appunti brevi. Riferimento scelto da Claude leggendo le pagine
(id di `study_topics`; «sì» = la teoria è davvero negli appunti):

- SO 25713 sì: 921, 26, 27, 25, 1114, 28, 922, 29, 923 · no: 23, 1113, 24
- Elettronica 25706 sì: 1085, 1075, 1086, 888, 1055, 1060, 918, 1059, 1078, 249 · no: 1065, 887, 917, 1047, 253, 1069, 891, 1062, 1081
- AMM 25782 sì: 954, 955, 956 · no: 957, 638, 699, 671
- Elettromagnetismo 25777 sì: 627, 630, 1028, 1029 · no: 626, 462, 466, 629, 535, 533, 161, 1031, 1032
- Metodi statistici 24271 sì: 689 · no: 978, 976, 963, 331
- Visione 25291: nessun argomento di segmentazione esiste ancora → 0 atteso.

## Cosa fare
1. Nuovo punteggio in `study/coverage.py`, sempre locale e senza AI: normalizzazione (minuscole, accenti, LaTeX
   ignorato), stopword italiane/inglesi, radici (prefisso di 6 lettere o stemmer semplice), sinonimi minimi utili
   (deadlock/stallo, safe/sicuro, banchiere/banker, distribuzione/distribuzioni, sovrapposizione/SDE). Considera
   l'intero documento (non il singolo chunk) e la pagina migliore. Un argomento è coperto se almeno il 60 % dei termini
   significativi del titolo (minimo 2) compare negli appunti E c'è riscontro nel riassunto (`summary_md`) oltre il
   titolo; argomenti senza riassunto mai coperti. Taralo perché sul riferimento sopra dia precisione ≥ 0,85 e
   richiamo ≥ 0,6: aggiungi un test con fixture costruita dagli stessi titoli e riassunti (leggili dal DB SOLO in
   sola lettura da una copia: sqlite3 backup di C:/Users/valem/.studyhub/studyhub.db in .pt-tmp/copia.db, e salva
   nella fixture solo id, titolo, riassunto e il testo degli appunti che trovi nei chunk dei documenti con
   `/appunti_personali/`), e stampa precisione/richiamo ottenuti.
2. **Segno manuale**: colonna `source TEXT DEFAULT 'auto'` in `topic_coverage` (migrazione in coda, idempotente;
   per il manuale `doc_id` può essere NULL: se la chiave primaria lo impedisce, crea `topic_coverage_manual(topic_id PK,
   covered_on, note)` e unisci le due fonti in lettura). Il ricalcolo automatico non tocca mai le voci manuali.
   API con token e CSRF: `PUT /api/topics/{id}/coverage` (segna già studiato), `DELETE` (toglie); dopo, evento
   `studyhub.carico_aggiornato`. Nel Piano, nel riquadro «Carico per esame», un link «Argomenti già studiati» per corso
   che apre l'elenco degli argomenti con una casella per segnarli; quelli coperti dagli appunti appaiono già segnati
   con la dicitura «dai tuoi appunti».
3. Il carico tratta le voci manuali come quelle automatiche (niente lettura appunti; esercizi invariati).

## Verifiche
pytest completo, ruff, npm test, tsc. Nessun commit; non toccare il DB vero.

Il riferimento contiene trascrizioni private. Per eseguire il test di taratura, imposta
`STUDYHUB_COVERAGE_REFERENCE` sul percorso locale della fixture, fuori dai file versionati.
