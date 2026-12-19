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

Conclusione: Parakeet è migliore sul lessico di matematica/fisica in italiano, peggiore sulla notazione.
Proposta: Parakeet come motore principale (CPU, anche di notte) + passata di normalizzazione delle formule
(«pi greco» → π, «in X» dopo un integrale → «dx») o appunti LLM che già riscrivono la notazione; Whisper come ripiego.
Da validare su 2-3 lezioni di corsi diversi (Fisica, Elettrotecnica) prima di cambiare la pipeline.
