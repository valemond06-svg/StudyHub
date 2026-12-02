# Planner di studio unico (StudyHub + Second Brain) — specifica 02/12/2026

Decisioni di Valentino (02/12/2026):
- si studia **quando si è liberi**: il Brain ricava gli spazi da lezioni (con viaggio), impegni WhatsApp, Google Calendar, pasti e sonno;
- tetto: **3 h nei giorni con lezione, 5 h in quelli senza** (domenica 4 h);
- il piano si vede in **Google Calendar (calendario «Brain»), StudyHub (Piano, Oggi) e Telegram (/oggi)**;
- si preparano **tutti** gli esami della sessione invernale: Algebra (obiettivo 18/01/2027), Analisi 2 (08/02/2027),
  Elettronica, AMM, Visione artificiale, Sistemi operativi, Metodi statistici, Elettromagnetismo. Le date ufficiali
  UniVR della sessione invernale non sono ancora pubblicate: finché mancano si usano obiettivi provvisori.

Divisione dei compiti: **StudyHub dice COSA** (lavoro da fare, durata, scadenza, priorità, link per iniziarlo),
**il Brain dice QUANDO** (giorno e orario, una volta sola) e pubblica lo stesso risultato ovunque.

## 1. Contratto: StudyHub → Brain (domanda di lavoro)

`GET http://127.0.0.1:8765/api/plan/demand?days=70` (StudyHub sul pc; il Brain lo chiama dal nodo pc = UNI_NODE)

```json
{"generated_at": "2026-12-02T11:00:00",
 "exams": [{"course_id": 1, "course": "Algebra", "date": "2027-01-18", "kind": "obiettivo"|"appello"}],
 "items": [{
   "id": "guidata:138",            // stabile tra un giro e l'altro: <tipo>:<chiave>
   "course_id": 1, "course": "Algebra",   // nome corto
   "kind": "guidata"|"ripasso"|"teoria"|"esercizi"|"simulazione",
   "title": "Lezione guidata: Gauss e Stokes",
   "minutes": 55,                  // stima totale, 10..240
   "min_block": 25,                // pezzo minimo se va spezzato (guidata: 25; ripasso: = minutes)
   "earliest": "2026-12-02",       // non prima di
   "due": "2026-12-09",            // entro (null = nessuna scadenza)
   "priority": 0.8,                // 0..1
   "link": "/guidata/138",          // rotta del frontend per iniziarlo
   "exam_date": "2027-01-18"}]}
```

Regole della domanda (StudyHub):
- **guidata**: una voce per ogni lezione guidata (ai_outputs kind='guided_lesson') non ancora completata. Minuti = stima già
  usata dal frontend (somma clip + quaderno + 4 min per momento), portata nel backend in una funzione unica.
  earliest = data della lezione; due = data lezione + 7 giorni per i corsi correnti («stare in pari»), oppure appello − 10
  giorni per gli arretrati (Algebra, Analisi); mai oltre appello − 3.
- **ripasso**: una voce al giorno per corso con carte/item FSRS dovuti (stima 3 carte/min, 10..30 min), earliest = due = quel
  giorno, solo per i prossimi 7 giorni.
- **teoria / esercizi / simulazione**: dalla logica esistente di `study/planner.py` (_exam_blocks) verso ogni esame, con id
  stabili `<tipo>:<course_id>:<argomento o n>`.
- le voci completate non compaiono.

## 2. Completamento e ricalcolo

- StudyHub: tabella `plan_done(item_id TEXT PRIMARY KEY, done_at TEXT, minutes INTEGER)`; `POST /api/plan/done {"id", "minutes"?}`
  e `DELETE /api/plan/done/{id}` (annulla). Chiamato da: pulsante «fatto» nel Piano/Oggi, fine lezione guidata, fine sessione
  Studio o Focus avviata da un blocco (il blocco passa `block_id` nella rotta/stato).
- Ogni completamento manda al Brain l'evento esistente via `brain_events` con tipo `studyhub.blocco_fatto` {"id"}.
  «Ho saltato oggi» manda `studyhub.giorno_saltato` {"date"}.
- Brain: questi eventi (e le modifiche all'orario delle lezioni o agli impegni) fanno ripianificare: job `uni_plan` per il nodo
  UNI_NODE, al massimo una volta ogni 10 minuti.

## 3. Pianificazione (Brain, nodo pc)

Nuovo modulo `core/brain/study_scheduler.py`, chiamato dal job `uni_plan` al posto di `uni.build_plan` (che resta come ripiego
se StudyHub non risponde). Orizzonte dettagliato 14 giorni; oltre, solo controllo di capienza fino agli esami.

Tempo libero di un giorno = finestra di veglia 08:00–23:00 (configurabile `STUDY_DAY_START/END`) meno:
- lezioni (KV hub `lessons`, annullate escluse) + 40 min di viaggio prima e dopo quelle in presenza (non online);
- impegni hub `commitment` con orario (±15 min); impegni senza orario: niente studio dopo le 18 quel giorno e tetto −60 min;
- eventi Google importati (`calendar_events`);
- pasti 12:30–13:30 e 19:30–20:30.

Tetto giornaliero: 180 min se ci sono lezioni, 300 se no, 240 la domenica; readiness < 55 → tetto × 0,7.
Blocchi da 25 a 90 min (rispettando min_block), 10 min tra blocchi, dopo 150 min continui una pausa di 30.
Assegnazione: giorno per giorno, voci con earliest ≤ giorno ordinate per (due, −priority); il ripasso del giorno va nel primo
spazio libero; una guidata preferisce il primo spazio dopo la sua lezione. Ciò che non entra prima di `due` finisce in
`unscheduled` con il motivo.

Uscita (una sola, usata da tutti):
```json
{"generated_at": "...", "blocks": [{"id": "guidata:138@2026-12-03", "item_id": "guidata:138", "date": "2026-12-03",
  "start": "15:40", "end": "16:35", "minutes": 55, "course": "Algebra", "kind": "guidata", "title": "...",
  "link": "/guidata/138", "done": false}],
 "unscheduled": [{"item_id": "...", "course": "...", "minutes": 120, "due": "...", "reason": "..."}],
 "exams": [...], "capacity": {"2026-12-03": {"cap": 180, "used": 160, "free_slots": 3}}}
```
Pubblicazione:
- KV hub `study_plan` = i blocchi, con anche i campi vecchi (`day`, `course`, `task`, `minutes`, `kind`) così `/oggi`, briefing
  e vista telefono continuano a funzionare; in più `start`, `end`, `id`, `link`, `done`;
- file `~/.studyhub/brain_schedule.json` (letto da StudyHub, nessuna rete);
- `gcal.events()` e ICS dell'hub usano `start`/`end` dei blocchi quando ci sono, senza riassegnare gli orari
  (agendalib.plan_blocks resta per i blocchi vecchi senza orario).

## 4. Viste StudyHub
- `GET /api/plan/scheduled` legge `~/.studyhub/brain_schedule.json` (assente o più vecchio di 36 h → ripiego su `week_plan()` con
  avviso «piano del Brain non aggiornato»).
- Piano: settimana con blocchi a orario per giorno, pulsante «inizia» (link) e «fatto», elenco «non ci sta» con motivo, esami con
  etichetta «provvisorio» o «appello ufficiale». Oggi: i blocchi di oggi in ordine di orario.

## 5. Esami (questa fase)
- StudyHub `exams`: si inseriscono gli obiettivi provvisori dei corsi senza data (nota «obiettivo provvisorio»).
- Fase successiva: il Brain controlla ogni giorno se UniVR pubblica la sessione invernale e chiede su Telegram quale appello dare.

Privacy: nessun dato nuovo esce dal pc; il piano contiene solo titoli di lezioni e corsi (già oggi nel calendario «Brain»).
