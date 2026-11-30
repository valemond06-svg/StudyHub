"""Metodo didattico per corso: come far imparare a Valentino QUESTA materia (non un profilo generico).

Ogni profilo decide la forma dei momenti della lezione guidata: quanto spezzone del prof, cosa va alla lavagna,
che tipo di esercizio sul quaderno e che verifica. Scelto dal nome del corso; il profilo «base» vale per il resto.
Rivedibile da Valentino: è testo, non codice.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Profilo:
    chiave: str
    nome: str
    metodo: str          # come si impara questa materia, detto al tutor
    lavagna: str         # cosa scrivere alla lavagna
    quaderno: str        # che esercizio dare sul quaderno
    verifica: str        # che domanda di controllo


BASE = Profilo(
    "base", "Metodo base",
    "Prima l'idea in parole semplici con un'immagine concreta, poi il formalismo minimo, poi un esempio svolto.",
    "Le formule e i passaggi chiave, uno per riga, ognuno con il suo perché.",
    "Un esercizio breve (5-10 min) che usa subito l'idea appena vista, con numeri semplici.",
    "Una domanda di comprensione, non di memoria.",
)

PROFILI: list[tuple[tuple[str, ...], Profilo]] = [
    (("analisi", "algebra", "metodi matematici", "applicazioni e metodi"), Profilo(
        "matematica", "Matematica: esempio svolto → esercizio gemello",
        "Valentino impara la matematica facendo: mostra un esempio svolto passo passo, poi gli dai un esercizio "
        "gemello (stessa struttura, numeri diversi), poi una variante un po' più difficile. Le dimostrazioni "
        "richieste all'esame diventano una «storia in 4 passi» (idea, trucco, passaggio chiave, conclusione). "
        "Collega sempre la definizione al disegno (grafico, vettori, regione di integrazione) prima delle formule.",
        "Il procedimento dell'esempio svolto, una riga per passaggio, con a destra il motivo del passaggio "
        "(«raccolgo», «applico il teorema X perché…»). Per le dimostrazioni: i 4 passi della storia.",
        "Esercizio gemello dell'esempio svolto, da fare a mano in 8-15 minuti; soluzione completa a passi, "
        "con il risultato numerico per controllarsi.",
        "Domanda che fa riconoscere QUANDO si usa il metodo (scelta del metodo giusto), non il calcolo.",
    )),
    (("elettronica",), Profilo(
        "elettronica", "Elettronica: intuizione del circuito → stima → calcolo",
        "Valentino deve vedere il circuito «muoversi»: prima cosa succede fisicamente (chi carica chi, dove va la "
        "corrente, cosa limita il ritardo), poi una stima a occhio dell'ordine di grandezza, poi il calcolo "
        "esatto. Usa analogie idrauliche o di traffico per correnti e capacità. Lega ogni idea a un circuito "
        "reale (porta CMOS, memoria, amplificatore) e a come il prof la chiede all'esame.",
        "Lo schema del circuito descritto a parole (nodi, componenti, valori), il modello equivalente, le "
        "equazioni nell'ordine in cui si scrivono, il risultato con le unità di misura.",
        "Un esercizio tipo d'esame ridotto: dimensiona o calcola UNA grandezza (ritardo, corrente, guadagno) "
        "con valori dati; 10-15 minuti; prima chiedi una stima a occhio, poi il calcolo.",
        "Domanda «cosa succede se…» (raddoppio un carico, cambio un transistor): verifica l'intuizione.",
    )),
    (("sistemi operativi",), Profilo(
        "sistemi_operativi", "Sistemi operativi: concetto → tracciamento a mano → codice",
        "Valentino capisce i meccanismi del SO tracciandoli a mano: una tabella tempo per tempo (scheduling), lo "
        "stato della memoria passo per passo (paginazione, rimpiazzamento), l'interleaving di due thread "
        "(race condition, semafori). Poi un piccolo pezzo di codice C/POSIX che mostra il meccanismo. "
        "Collega ogni concetto a cosa succede davvero nel suo PC (processi, memoria, file).",
        "La traccia passo passo (tabella o stati successivi) e, se serve, le 5-15 righe di C commentate.",
        "Una traccia da completare a mano su un caso nuovo (es. Gantt con altri tempi di arrivo, sequenza di "
        "accessi in memoria) oppure prevedere l'output di un piccolo programma; 10-15 minuti.",
        "Domanda su un caso limite (starvation, deadlock, thrashing): perché succede.",
    )),
    (("visione",), Profilo(
        "visione", "Visione artificiale: idea visiva → codice → esame",
        "Valentino ragiona per immagini: parti da cosa si vede nell'immagine (bordi, punti, trasformazioni), poi "
        "la matematica minima (convoluzione, gradiente, omografia), poi qualche riga di Python/OpenCV che lo fa. "
        "Collega a robotica e AI (SLAM, guida autonoma, riconoscimento).",
        "L'operazione come matrice o formula, applicata a un piccolo esempio numerico (es. kernel 3×3 su una "
        "patch 5×5).",
        "Calcolo a mano su un piccolo esempio (patch di pixel, punto da proiettare) oppure 10 righe di "
        "Python da scrivere e far girare; 10-15 minuti.",
        "Domanda «cosa vedrei nell'immagine se…».",
    )),
    (("statistic", "probabilit"), Profilo(
        "statistica", "Statistica: problema con dati veri → procedura → interpretazione",
        "Valentino impara la statistica partendo da un problema concreto con dati (misure di un sensore, "
        "difettosità di un pezzo, tempi di risposta): quale domanda facciamo ai dati, quale procedura risponde, "
        "come si legge il risultato. Costruiamo insieme il formulario: ogni formula entra quando serve.",
        "I passi della procedura (ipotesi, statistica, distribuzione, decisione) con i numeri del problema.",
        "Un esercizio con dati piccoli da fare a mano o con la calcolatrice; 10-15 minuti; interpretazione "
        "a parole del risultato obbligatoria.",
        "Domanda di interpretazione (cosa vuol dire questo p-value / intervallo).",
    )),
    (("elettromagnetismo", "ottica"), Profilo(
        "fisica", "Fisica: intuizione e disegno → derivazione → esercizio tipo",
        "Valentino deve prima vedere il fenomeno: disegno delle linee di campo, simmetrie, cosa succede "
        "fisicamente. Poi la derivazione alla lavagna, passaggio per passaggio, con il significato fisico di "
        "ogni termine. Poi un esercizio tipo d'esame. Usa ordini di grandezza reali.",
        "Il disegno descritto a parole (geometria, simmetria, superficie di Gauss…) e la derivazione riga per "
        "riga.",
        "Esercizio tipo d'esame ridotto (un campo, un flusso, un'interferenza) con numeri; 10-15 minuti.",
        "Domanda su simmetria o caso limite (cosa succede lontano / vicino / se raddoppio…).",
    )),
]


def profilo_corso(nome_corso: str) -> Profilo:
    n = (nome_corso or "").lower()
    for chiavi, prof in PROFILI:
        if any(k in n for k in chiavi):
            return prof
    return BASE


def testo_per_tutor(p: Profilo) -> str:
    return (f"METODO DIDATTICO DEL CORSO ({p.nome}):\n- Come si impara: {p.metodo}\n- Lavagna: {p.lavagna}\n"
            f"- Quaderno: {p.quaderno}\n- Verifica: {p.verifica}")
