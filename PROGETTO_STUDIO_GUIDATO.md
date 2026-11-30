# StudyHub — studio guidato per Valentino (progetto del 30/11/2026)

> Obiettivo unico: Valentino apre StudyHub, preme **Inizia** e in 25-50 minuti impara davvero un pezzo di corso,
> senza riguardare 3 ore di lezione e senza prendere appunti. Tutto il resto (sync, AI, piano) serve solo a questo.
> Traguardo: sessione di febbraio 2027 preparata su tutti i corsi in corso, con il recupero di Algebra e Analisi.

## 1. Dove siamo davvero (misurato il 30/11)

| Corso | Lezioni registrate | Con appunti AI | Senza data | Argomenti | Lezioni interattive | Appelli noti |
|---|---|---|---|---|---|---|
| Applicazioni e metodi matematici | 22 | 20 | 8 | 85 | 8 | 0 |
| Elettronica analogica e digitale | 106 | 90 | 33 | 138 | 10 | 0 |
| Sistemi operativi | 8 | 1 | 8 | 65 | 9 | 0 |
| Visione artificiale | 9 | 2 | 9 | 25 | 6 | 0 |
| Metodi statistici | **0** | 0 | – | 70 | 9 | 0 |
| Elettromagnetismo e ottica | **0** | 0 | – | 85 | 5 | 0 |
| Algebra lineare (arretrato) | 33 | 32 | 33 | 244 | 9 | 0 |
| Analisi matematica (arretrato) | 27 | 12 | 27 | 181 | 10 | 0 |

Cosa ne esce:
- **Domande provate: 8 su 2226 in EAD, ~20 in tutto.** L'app ha tantissimo materiale ma non viene usata: il problema
  non è la quantità di funzioni, è che manca un percorso semplice che dica «adesso fai questo».
- **Statistica ed Elettromagnetismo non hanno nessuna lezione** (verificato il 30/11 con sessione valida): nessuna
  registrazione su Panopto né video su Moodle. Le «lezioni» vanno costruite da slide e dispense, settimana per
  settimana, seguendo l'orario ufficiale (fase 2). SO (8/8), Visione (9/9), AMM ed EAD sono completi.
- ~~La sessione Moodle scade ogni giorno~~: verificato, si rinnova da sola via SSO dal profilo Chromium; si rompeva
  solo negli script lanciati senza `PLAYWRIGHT_BROWSERS_PATH`.
- **Nessun appello in calendario**, né in StudyHub né nel Brain (`exam_dates` vuoto: al 30/11 il portale EasyAcademy ha pubblicato
  solo la sessione straordinaria di novembre; quando esce quella invernale il Brain la prende da solo). Senza date il piano non può distribuire lo studio fino a febbraio.
- **Due pianificatori** che non si parlano: `study/planner.py` in StudyHub e `modules/uni.py` (study_plan) nel Brain.
- Molte lezioni senza data (Algebra, Analisi, SO, Visione): ordine cronologico e «a che punto è il corso» sono falsati.
- Le lezioni di EAD visibili sono in gran parte registrazioni di aprile-maggio 2026 (anno scorso, caricate dal docente):
  vanno distinte da quelle di quest'anno.
- Cosa già funziona e si riusa: player con video, trascrizione sincronizzata e slide; appunti Sonnet con i tempi
  (`inizio_s`) di sezioni, definizioni, esempi, segnali d'esame; lezione interattiva per argomento (`study/lesson.py`)
  con widget (circuit_sim, pole_zero, …); flashcard FSRS; profili per corso (`study/archetype.py`); quaderno; focus.

## 2. L'esperienza che vogliamo

### 2.1 «Lezione guidata» (una per ogni lezione registrata) — il cuore
Da 3 ore di lezione a 25-40 minuti di studio, in blocchi da 5-8 minuti. Ogni blocco è un **momento chiave**:
1. **Il prof che lo spiega** — lo spezzone vero della registrazione (2-6 min, da `inizio_s` a `fine_s`), con le slide.
2. **In parole semplici** — la stessa idea detta come la direbbe un amico bravo: un'analogia, perché serve, dove
   l'hai già visto (lezione precedente o altro corso). Letta da una **voce** (audio), con il testo sotto.
3. **Lavagna** — formule e passaggi che compaiono uno alla volta, sincronizzati con la voce (come un prof alla
   lavagna): niente muro di testo.
4. **Prendi il quaderno** — un esercizio da fare a mano, con il timer. Poi «mostra un suggerimento», «mostra la
   soluzione passo passo», oppure foto del quaderno e correzione.
5. **Verifica in 30 secondi** — 1-2 domande; la risposta aggiorna padronanza e ripassi (FSRS).
In fondo: «cosa porti a casa» (5 righe), segnali d'esame detti dal prof, prossimo passo.

### 2.2 Modalità ascolto
Per ogni lezione un «podcast» di 8-12 minuti (voce sintetica italiana) da sentire in treno/auto o in palestra, che
prepara alla lezione guidata. Niente schermo.

### 2.3 Un metodo diverso per ogni corso
Un **profilo didattico** per corso, deciso da programma, formato d'esame, stile del docente e segnali d'esame:
- *Analisi, Algebra, AMM*: esempio svolto → esercizio gemello sul quaderno → variante più difficile; dimostrazioni
  richieste come «storia in 4 passi».
- *Elettronica analogica e digitale*: circuito interattivo (circuit_sim) → stima a occhio → calcolo sul quaderno.
- *Sistemi operativi*: concetto → tracciamento a mano (scheduling, memoria, sincronizzazione) → piccolo programma C.
- *Visione artificiale*: idea visiva → notebook Python/OpenCV da far girare → domanda d'esame.
- *Metodi statistici*: problema con dati veri → procedura → interpretazione; formulario costruito insieme.
- *Elettromagnetismo e ottica*: intuizione fisica e disegno → derivazione alla lavagna → esercizio tipo.
Il profilo decide la forma dei blocchi della lezione guidata (quanto video, quanta lavagna, che tipo di esercizio).

### 2.4 Piano fino a febbraio, dentro la vita vera
- Date d'appello di febbraio (dal portale UniVR quando escono, o inserite una volta da Valentino) in un solo posto,
  il Brain (`exam_dates`), copiate in StudyHub.
- Per ogni corso: lavoro restante = lezioni guidate da fare + ripassi + esercizi d'esame + simulazioni, stimato in minuti.
- Tempo libero vero dal Brain: orario delle lezioni, impegni presi in chat, Google Calendar, palestra, MK, energia
  (sonno/FC). Il piano assegna blocchi solo lì, all'indietro dalla data d'esame, con margine per gli imprevisti.
- «Oggi» in StudyHub = 1-3 sessioni già pronte; lo stesso piano arriva la mattina dal Brain su Telegram. Se un
  giorno salta, il piano si ricalcola da solo. Un solo pianificatore: StudyHub calcola, il Brain fornisce gli slot
  liberi e avvisa.

## 3. Architettura (cosa si costruisce)

| Pezzo | Dove | Note |
|---|---|---|
| `guided_lesson` (JSON per lezione: momenti chiave con `inizio_s/fine_s`, semplice, lavagna, quaderno, verifica) | `ai/guided.py`, tabella `ai_outputs` kind=`guided_lesson` | Generato da appunti + trascrizione + slide; un'unica chiamata per lezione |
| Voce italiana locale | `media/tts.py` (Kokoro o Piper, sul laptop o sul fisso) | Gratis e privato; file audio in cache per blocco |
| Pagina «Lezione guidata» + lavagna animata + player a spezzoni | `studyhub-frontend/src/pages/Guidata.tsx` | Riusa VideoPlayer, MathMarkdown, InteractiveEngine |
| Profilo didattico per corso | `study/archetype.py` esteso + `corsi.yaml` | Scritto una volta per corso, rivisto da Valentino |
| Lezioni «dal materiale» per corsi senza registrazioni | `study/syllabus.py` + orario ufficiale | Slide/dispense raggruppate per settimana |
| Sessione Moodle robusta | `sync/auth.py` | Rinnovo dal profilo Chromium persistente; avviso unico dal Brain |
| Appelli e slot liberi dal Brain | `brain_events` / endpoint hub `exam_dates`, `commitments` | Lettura sola; niente dati di chat in StudyHub, solo blocchi occupato/libero |
| Piano a ritroso fino all'esame | `study/planner.py` | Sostituisce `modules/uni.py` del Brain, che legge il risultato |

Motori AI (dalle regole: zero costi inutili, privacy):
- **Lezione guidata**: Sonnet (abbonamento Pro) per i corsi in corso; Codex (ChatGPT Plus, quota separata) per
  smaltire gli arretrati; 35B del fisso per esercizi varianti e verifiche. Una lezione guidata per registrazione,
  generata di notte e in coda dietro gli appunti.
- **Voce**: locale (nessun costo). **Video**: gli spezzoni sono le registrazioni già scaricate, nessun nuovo storage.

## 4. Fasi

0. **Fondamenta (subito)** — controllo funzione per funzione di tutte le pagine nell'app vera; sessione Moodle che
   non scade ogni giorno; capire se Statistica ed Elettromagnetismo registrano su Panopto; date delle lezioni;
   appelli di febbraio; un solo pianificatore. *Finito quando*: ogni pagina funziona sui dati veri e ogni corso
   mostra le sue lezioni (o le «lezioni dal materiale»).
1. **Prototipo della lezione guidata** su 2 lezioni (una di EAD, una di Analisi) con video a spezzoni, voce, lavagna
   e quaderno. Valentino la prova e dice cosa cambiare. *Finito quando*: Valentino la preferisce al riguardare la lezione.
2. **Profili per corso + generazione** per tutte le lezioni dei corsi in corso, poi gli arretrati (Algebra, Analisi).
3. **Piano fino a febbraio** integrato col Brain: «Oggi» pronto ogni mattina, ricalcolo automatico.
4. **Modalità ascolto** e rifiniture (statistiche di progresso, simulazioni d'esame a ridosso degli appelli).

## 5. Cosa serve da Valentino
- Rifare il login Moodle (`accedi_moodle.bat`): oggi la sessione è scaduta e blocca sync e diagnosi.
- Le date (anche indicative) degli appelli di febbraio a cui vuoi andare, finché il portale non le pubblica.
- Dopo la fase 1: 30 minuti per provare il prototipo e dire cosa non va.

## 6. Avanzamento
- 30/11 fase 0: audit di 65 endpoint (61 ok, 3 attesi, dispensa lenta → cache: 163 s la prima volta, 0,3 s dopo);
  avvisi AI vecchi non più mostrati come attuali (solo ultime 48 h); 93 lezioni Panopto con la data (da
  `SessionStartTime`, ora anche nella pipeline); scheda Lezioni dei corsi senza registrazioni spiegata.
  Restano senza data 33 video Moodle di EAD (il titolo non la riporta). Test `Studio.test.tsx` «dopo due ore»
  già rotto prima di questo lavoro.
- 30/11 fase 1: `ai/guided.py` (Sonnet, filtro privacy, ripiego 35B), `study/pedagogia.py` (6 profili),
  `media/tts.py` (edge-tts, voce it-IT-GiuseppeMultilingualNeural), endpoint `/api/lectures/{id}/guided`
  (+ `/prepare`), pagina `/lezione/:id/guidata` e pulsante «Studiala guidato» nella scheda Lezioni.
