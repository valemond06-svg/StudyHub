"""Voce italiana per lezioni guidate, con Edge come motore predefinito e di riserva."""
from __future__ import annotations

import asyncio
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from ..ai.privacy import analyze_sensitivity
from ..config import LOCAL_DIR, settings

log = logging.getLogger(__name__)
VOICE = "it-IT-DiegoNeural"
RISERVE = ("it-IT-ElsaNeural", "it-IT-IsabellaNeural")  # Giuseppe Multilingual chiude la connessione su testi lunghi
RATE = "+0%"
_MODAL_CLASSES = {"chatterbox": "Chatterbox", "qwen3": "Qwen3", "kokoro": "Kokoro"}
_MODAL_BATCH_SIZE = 6
_MODAL_PARALLEL = 4


def _voice_config() -> tuple[str, str]:
    engine = (os.environ.get("STUDYHUB_TTS_ENGINE") or settings.extra.get("tts_engine") or "edge").strip().lower()
    voice = os.environ.get("STUDYHUB_TTS_VOICE") or settings.extra.get("tts_voice")
    return engine, (voice or ("if_sara" if engine == "kokoro" else "")).strip()


def voice_id() -> str:
    engine, voice = _voice_config()
    return VOICE if engine == "edge" else f"{engine}:{voice}"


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


def _modal_voice(engine: str, name: str) -> dict:
    if engine == "kokoro":
        if name not in ("if_sara", "im_nicola"):
            raise ValueError("tts_voice deve essere if_sara o im_nicola per Kokoro")
        return {"id": name}
    if not name or name in (".", "..") or Path(name).name != name:
        raise ValueError("tts_voice deve indicare un campione in .studyhub/voci")
    directory = LOCAL_DIR / "voci"
    text = (directory / f"{name}.txt").read_text(encoding="utf-8-sig").strip()
    if analyze_sensitivity(text)[0] == "high":
        raise ValueError("testo del campione vocale sensibile")
    return {"wav": (directory / f"{name}.wav").read_bytes(), "text": text}


def _synthesize_modal(engine: str, voice_name: str, items: list[tuple[str, str]], dest_dir: Path) -> dict[str, Path]:
    try:
        import modal

        cls = _MODAL_CLASSES[engine]
        voice = _modal_voice(engine, voice_name)
        narrate = modal.Cls.from_name("studyhub-tts", cls)().narrate
    except Exception as exc:  # noqa: BLE001 - SDK, configurazione o servizio indisponibili
        log.warning("Voce %s indisponibile (%s), uso Edge", engine, type(exc).__name__)
        return {}

    batch_count = (len(items) + _MODAL_BATCH_SIZE - 1) // _MODAL_BATCH_SIZE
    ordered = sorted(items, key=lambda item: len(item[1]), reverse=True)
    batches = [ordered[i::batch_count] for i in range(batch_count)]

    written = {}
    with ThreadPoolExecutor(max_workers=_MODAL_PARALLEL) as executor:
        pending = {
            executor.submit(narrate.remote, [{"name": name, "text": text} for name, text in batch], voice): batch
            for batch in batches
        }
        for future in as_completed(pending):
            batch = pending.pop(future)
            try:
                results = {item["name"]: item for item in future.result()}
            except Exception as exc:  # noqa: BLE001 - errore di rete o del servizio
                log.warning("Voce %s: batch fallito (%s), uso Edge per %d clip", engine, type(exc).__name__, len(batch))
                continue
            for name, _ in batch:
                item = results.get(name, {})
                mp3 = item.get("mp3")
                if "error" in item or not isinstance(mp3, bytes) or not mp3:
                    log.warning("Voce %s: clip %s non riuscita, uso Edge", engine, name)
                    continue
                dest = dest_dir / name
                part = dest.with_suffix(".part")
                try:
                    part.write_bytes(mp3)
                    part.replace(dest)
                finally:
                    part.unlink(missing_ok=True)
                written[name] = dest
    return written


def allowed_items(items: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """Restituisce nome, testo originale e testo pulito delle clip ammesse."""
    allowed = []
    for name, text in items:
        cleaned = _pulisci(text)
        if analyze_sensitivity(text)[0] == "high" or (
            cleaned != text and analyze_sensitivity(cleaned)[0] == "high"
        ):
            log.warning("Clip %s saltata per sensibilità alta", name)
            continue
        allowed.append((name, text, cleaned))
    return allowed


def synthesize_many(
    items: list[tuple[str, str]], dest_dir: Path, *, edge_fallbacks: set[str] | None = None,
) -> dict[str, Path]:
    """Restituisce le clip riuscite e, se richiesto, annota i ripieghi su Edge."""
    allowed = allowed_items(items)
    if not allowed:
        return {}

    dest_dir.mkdir(parents=True, exist_ok=True)
    engine, voice = _voice_config()
    written = {}
    if engine != "edge":
        written = _synthesize_modal(engine, voice, [(name, cleaned) for name, _, cleaned in allowed], dest_dir)
    for name, text, _ in allowed:
        if name in written:
            continue
        try:
            written[name] = synthesize(text, dest_dir / name)
        except (RuntimeError, ValueError) as exc:
            log.warning("Edge: clip %s non riuscita (%s)", name, type(exc).__name__)
        else:
            if engine != "edge" and edge_fallbacks is not None:
                edge_fallbacks.add(name)
    return written
