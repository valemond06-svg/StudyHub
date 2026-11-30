"""Voce italiana per lezioni guidate e modalità ascolto.

edge-tts (voci neurali Microsoft, gratis, nessuna chiave): riceve solo testo didattico del corso, mai dati personali.
Si può sostituire con un motore locale (Chatterbox di talking-avatar) cambiando `synthesize`.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

VOICE = "it-IT-DiegoNeural"
RISERVE = ("it-IT-ElsaNeural", "it-IT-IsabellaNeural")  # Giuseppe Multilingual chiude la connessione su testi lunghi
RATE = "+0%"


def _pulisci(text: str) -> str:
    """Niente markdown né LaTeX residui da leggere ad alta voce."""
    t = re.sub(r"\$+([^$]*)\$+", r"\1", text)
    t = re.sub(r"[*_`#>]+", "", t)
    t = re.sub(r"\\[a-zA-Z]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


async def _save(text: str, dest: Path, voice: str, rate: str) -> None:
    import edge_tts
    tmp = dest.with_suffix(".part.mp3")
    await edge_tts.Communicate(text, voice, rate=rate).save(str(tmp))
    tmp.replace(dest)


def synthesize(text: str, dest: Path, voice: str = VOICE, rate: str = RATE, attempts: int = 3) -> Path:
    text = _pulisci(text)
    if not text:
        raise ValueError("testo vuoto")
    last = None
    for v in (voice, *[r for r in RISERVE if r != voice]):
        for _ in range(attempts):
            try:
                asyncio.run(_save(text, dest, v, rate))
                return dest
            except Exception as e:  # noqa: BLE001 - rete o servizio: si riprova, poi un'altra voce
                last = e
    raise RuntimeError(f"sintesi vocale non riuscita: {last}")
