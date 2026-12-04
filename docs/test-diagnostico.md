# Test diagnostico adattivo per corso (specifica, 04/12/2026)

Obiettivo: misurare quanto Valentino è pronto su ogni corso e quali argomenti mancano, al posto delle percentuali
«Già preparato» stimate a occhio. Il risultato alimenta padronanza, carico (`study/workload.py`) e piano del Brain.

## Materiale
Banca esistente `study_items` (al 04/12: 70-95 % degli argomenti hanno domande chiuse). Il test usa solo
`multipla` e `vero_falso` (correzione automatica, nessuna AI, nessun costo), più al massimo 2 `esercizio` facoltativi
alla fine per i corsi con scritto (correzione con il flusso esistente `_grade_photo`/`_grade_ai`, rispettando `privacy.py`).
Raggruppa gli argomenti doppioni (stesso capitolo/unità e titolo simile) per non chiedere due volte la stessa cosa.

## Algoritmo (IRT semplice, gerarchico)
- Abilità per capitolo θ_c e scostamento per argomento δ_t; P(giusto) = g + (1−g)·σ(θ_c + δ_t − b_i), con g = 0,25
  per multipla a 4 opzioni e 0,5 per vero/falso; b_i dalla `difficulty` (1, 2, 3 → −1, 0, +1).
- Priore: 0 per tutti; argomenti coperti da appunti o segnati a mano +0,5.
- Scelta della domanda: argomento con massimo peso × incertezza (varianza a posteriori), poi la domanda con
  difficoltà più vicina all'abilità stimata. Mai due domande di fila sullo stesso argomento.
- Aggiornamento bayesiano a griglia (o Laplace) dopo ogni risposta; la risposta su un argomento informa anche il
  capitolo (e quindi gli altri argomenti del capitolo, con meno peso).
- Pulsante «Non lo so» = sbagliata senza la correzione del tiro a indovinare; fiducia 1-3 facoltativa.
- Stop: 30 domande o tutti i capitoli con incertezza sotto soglia (circa 20-25 minuti). Si può interrompere e riprendere.

## Risultato
- Prontezza del corso (0-100 %) = somma pesata per argomento di P(giusto a difficoltà media), con intervallo.
- Per argomento: «Padroneggiato» (≥ 0,8), «Da ripassare» (0,5-0,8), «Da studiare» (< 0,5), «Non misurato».
- Proposta di «Già preparato» per il corso (Valentino conferma con un clic) e argomenti padroneggiati segnati come
  coperti (`topic_coverage` con `source='test'`): il carico toglie la lettura di quegli argomenti; gli esercizi restano
  ridotti in proporzione.
- Ogni risposta si salva anche come `study_attempts`, così FSRS e padronanza esistenti la vedono.
- Evento `studyhub.carico_aggiornato` al Brain alla fine.

## API e interfaccia
`POST /api/diagnostic/{course_id}/start`, `GET /api/diagnostic/{id}/next`, `POST /api/diagnostic/{id}/answer`,
`POST /api/diagnostic/{id}/finish` (token + CSRF). Tabelle `diagnostic_runs` e `diagnostic_answers` (migrazioni in coda,
idempotenti). Pagina «Test di livello» raggiungibile dal riquadro «Carico per esame» del Piano (un pulsante per corso),
risultato con barre per capitolo e l'elenco degli argomenti da studiare con link a Impara/Studio.

## Test
Simulazione con studente sintetico (abilità note per capitolo): dopo 30 domande l'errore medio di stima deve essere
< 0,15 e la classificazione degli argomenti corretta almeno nel 75 % dei casi; stop, ripresa, «Non lo so», doppioni,
privacy degli esercizi, aggiornamento del carico.

Nell'implementazione le coperture del test sono salvate in `topic_coverage_test` e lette con
`source='test'`, perché la copertura da appunti richiede un documento. Gli esercizi facoltativi
aggiornano FSRS e compaiono nel risultato con un esito separato. La stima IRT usa le domande
chiuse, con una probabilità casuale di riferimento di 0,25 per la prontezza.
