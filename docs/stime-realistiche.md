# Stime realistiche della domanda di studio (03/12/2026)

## Problema
`study/demand.py` somma dal basso: per ogni argomento (1.027, Algebra 241) teoria 15-30′ ed esercizi 10-25′ se la
padronanza è < 0,5 / < 0,9, più tutte le lezioni guidate (Elettronica: 106 guidate, 188 h, più della durata delle
lezioni registrate). La padronanza viene solo dai quiz (46 tentativi in tutto), quindi quasi tutto vale zero.
Risultato: 1.222 h richieste per 8 esami contro ~336 h disponibili. Non conta ciò che Valentino ha già studiato
o seguito a lezione.

## Modello nuovo: dall'alto, dal carico ufficiale dell'esame
Per ogni corso attivo e non superato:

1. **Budget di studio individuale** `B = cfu × 19 h` (UniVR: 1 CFU = 25 h di lavoro, di cui 6 h di lezione).
   CFU predefiniti (modificabili, finché non confermati vanno mostrati come «stimati»):
   Visione artificiale 6 (confermato), Elettronica analogica e digitale 12, Analisi 2 9, tutti gli altri 6.
2. **Preparazione già fatta** `prep` (0-100 %), dichiarata dall'utente per corso. Predefinita se non dichiarata:
   - corso `arretrato` (seguito l'anno scorso): 35 %;
   - corso `corrente`: 15 % + 25 % × (quota di lezioni già tenute sul totale registrato + previsto), max 40 %.
     Le lezioni si considerano seguite salvo presenze del Brain «assente» (non serve leggerle ora: tutte seguite).
3. **Crediti dopo la dichiarazione**: minuti fatti in StudyHub dopo `prep_updated_at` (o da sempre se mai
   dichiarata) per quel corso: `plan_done.minutes` delle voci del corso, `study_sessions.minutes`,
   `focus_sessions.actual_seconds/60`. Niente doppi conteggi tra queste fonti per la stessa attività
   (una sessione di studio legata a un blocco del piano conta una volta sola).
4. **Restante** `R = max(minimo, B × (1 − prep) − crediti)`, con `minimo = cfu × 2 h` (simulazioni e ripasso finale
   ci sono sempre).
5. **Ripartizione di R** (in quest'ordine):
   - simulazioni d'esame: 2 per esame (60′ scritto, 30′ orale) + 1 in più se R > 60 h;
   - ripasso FSRS: invariato (voci giornaliere esistenti, fuori da R);
   - lezioni guidate: solo come mezzo per la teoria. Una guidata di una lezione già tenuta (= seguita) vale
     `min(stima_guidata, 0,5 × durata lezione registrata)` (ripasso guidato, non rifare la lezione); per i corsi
     `arretrato` 0,6 × durata. Le guidate prendono dal 40 % di R dedicato alla teoria; se il loro totale lo supera,
     si tengono quelle delle lezioni più vicine agli argomenti a peso maggiore e con padronanza più bassa e si
     scalano le altre (o si lasciano fuori, con `optional: true`).
   - teoria restante (lettura appunti) solo per argomenti NON coperti da una guidata (stessa `lecture_id`)
     e con padronanza < 0,5, proporzionale a `weight × (1 − mastery)`;
   - esercizi: 60 % di R, proporzionale a `weight × (1 − mastery)` sugli argomenti con padronanza < 0,9.
   - voce sotto 15′ → si accorpa con le altre dello stesso capitolo/unità (`chapter` o `unit_id`) in un'unica voce
     «Esercizi · <capitolo>»; arrotondamento a 5′; massimo 90′ per voce (le più lunghe si dividono).
6. Gli ID delle voci restano stabili (`teoria:cid:topic`, `esercizi:cid:topic`, `guidata:lid`; per gli accorpati
   `esercizi:cid:cap-<slug>`), così il completamento e il Brain continuano a funzionare.

## Dati e API
- Migrazione: tabella `course_workload(course_id PK, cfu INTEGER, cfu_confirmed INTEGER, prep_percent INTEGER,
  prep_updated_at TEXT)`.
- `GET /api/plan/workload` → per corso: nome, esame, cfu, cfu_confermati, prep, prep_dichiarata, budget_h,
  crediti_h, restante_h, ripartizione (guidate/teoria/esercizi/simulazioni in ore) e il totale.
- `PUT /api/courses/{id}/workload` {cfu?, prep_percent?} con token e CSRF; valida 1 ≤ cfu ≤ 30, 0 ≤ prep ≤ 100;
  dopo il salvataggio manda `brain_events.send("studyhub.carico_aggiornato", {"course_id": id})`.
- `/api/plan/demand` aggiunge la chiave `workload` (stesso contenuto di GET /api/plan/workload) e usa il modello nuovo.

## Interfaccia (pagina Piano)
Riquadro «Carico per esame»: una riga per corso con esame, CFU (campo numerico, etichetta «stimati» se non
confermati), cursore «Già preparato» 0-100 % a passi di 5, ore restanti, e in fondo il totale contro le ore
disponibili del piano se note. Salvataggio al rilascio del cursore. Testo breve e chiaro, in italiano.

## Test
- B, prep predefinita, crediti senza doppioni, minimo, ripartizione 40/60, guidate scontate per lezioni seguite,
  niente teoria su argomenti coperti da guidata, accorpamento sotto 15′, ID stabili, PUT valida e manda l'evento.
- Sui dati veri (copia del DB, mai quello vivo): il totale deve risultare dell'ordine di centinaia di ore, non 1.200.
