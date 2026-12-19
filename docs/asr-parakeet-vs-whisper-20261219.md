# Parakeet TDT 0.6B v3 contro Whisper large-v3-turbo — 19/12/2026

Campione: Lezione 9 AMM (id 169), minuti 20-30 (camera.mp4, mono 16 kHz). Whisper = trascrizione già in StudyHub.
Parakeet = NeMo-Speech.cpp v0.3.1 (Vulkan build, `--device cpu`: in GPU da 4 GB «failed to allocate graph»),
modello `parakeet-tdt` q8_0 (~0,7 GB), `C:\AI\tools\nemo-speech`.

| | Whisper large-v3-turbo | Parakeet TDT v3 |
|---|---|---|
| Termini tecnici | errori: «l'omorfe», «resigui», «semitiano», «immaginabile», «curvilinio» | tutti corretti: olomorfa, residui, semipiano, immaginaria, curvilineo |
| Formule | «2πi», «dx» | «due pi greco I», «F di X in X» (perde la «d») |
| Punteggiatura | frasi spezzate per segmento | frasi intere, punteggiatura buona |
| Tempo | (GPU, non misurato qui) | 117 s per 600 s di audio su CPU (~5× tempo reale) |
| Timestamp | per segmento | per parola con `--word-times` / `-f json` |

## Altri due corsi (stessa sera, minuti 20-30, CPU)

**Elettronica, EAD 30/10/2026 (id 191)**: circuiti RC, tensioni E0/E1. 142 s per 600 s di audio.
- Parakeet sbaglia dove conta: «quindi scorre corrente nella resistenza» (perde il «non»: significato rovesciato),
  «E0» diventa «e 0» o «0» («Camiamo da 0 a E1», «si trova alla tensione 0»), «generore», «asintoca», «Chiarano».
- Meglio di Whisper solo in pochi punti: «applichiamo» (W: «appliciamo»), «stazionario» (W: «stazionale»),
  «variabile T» (W: «variabile chi»).
- Qui Whisper è nettamente più affidabile.

**Sistemi Operativi, 29/10/2026 (id 175)**: Peterson e algoritmo del fornaio. 151 s per 600 s di audio.
- Parakeet meglio sui termini: «choosing» (W: «chiusi»), «while» (W: «guai»), «memoria» (W: «moria»),
  «3, 7, 9, 2, 1 … il massimo 7, io ho l'8» (W: «37 921 … l'otto»), frasi intere invece di spezzoni di 2-3 parole.
- Parakeet peggio: «se fosse R» (W: «se fossero n»), «un pedino di più» (W: «un pelino»), «il numero 331»
  (W: «33 30 31»).
- Pareggio, con Parakeet più leggibile.

## Conclusione (3 corsi)

Parakeet non è un sostituto sicuro di Whisper: va meglio su lessico tecnico e punteggiatura (AMM, SO), ma su
Elettronica perde negazioni e sigle (E0 → 0), cioè errori che rovesciano il senso e che gli appunti LLM non possono
correggere. Velocità su CPU ~4-5 volte più veloce del tempo reale (una lezione di 2 h in ~25-30 min).
**Decisione proposta: tenere Whisper come motore principale.** Parakeet eventualmente come seconda trascrizione
per i corsi «a parole» (SO, AMM) da dare all'LLM degli appunti insieme a Whisper, non come sostituto. Non integrato.
