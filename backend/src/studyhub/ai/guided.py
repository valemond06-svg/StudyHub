"""Lezione guidata: da una registrazione di 2-3 ore a 25-40 minuti di studio a momenti chiave.

Ogni momento chiave = spezzone vero del prof (inizio_s→fine_s) + spiegazione semplice letta da una voce + lavagna
(passaggi che compaiono uno alla volta, ognuno con la sua frase detta) + «prendi il quaderno» (esercizio con
suggerimento e soluzione a passi) + verifica rapida. In più un copione «modalità ascolto» di 8-10 minuti.

Input: appunti Sonnet della lezione (già strutturati e con i tempi) + trascrizione compattata con i timestamp +
metodo didattico del corso (study/pedagogia.py). UNA chiamata Sonnet (abbonamento), filtro privacy come sempre;
se Claude non è disponibile si ripiega su run_json (35B locale).
Output: <corso>/studio_ai/guidate/<lezione>.json, riga ai_outputs kind='guided_lesson', audio in
<cartella lezione>/guidata/*.mp3 (serviti da /media/{lecture_id}/guidata/…).
"""
from __future__ import annotations

import hashlib
import json
import logging
import queue
import threading
from dataclasses import dataclass
from datetime import datetime
from math import floor
from pathlib import Path

from ..config import LOCAL_DIR
from ..db import session
from ..filelock import file_lock
from ..paths import rel_to_uni, uni_path
from ..study.pedagogia import profilo_corso, testo_per_tutor
from . import codex_runner
from .claude_runner import ClaudeError, run as claude_run
from .lecture_notes import _mmss, _transcript_text, existing as notes_existing
from .llm import LLMResult, run_json, run_json_content
from .privacy import check_external_allowed
from .vision import MAX_PHOTOS_PER_ANSWER, check_data_urls, photo_notice, prepare_images

log = logging.getLogger(__name__)
KIND = "guided_lesson"
PROMPT_VERSION = "guided-v1"
MODEL = "sonnet"
MAX_TRANSCRIPT_CHARS = 110_000
MAX_CLIP_S = 7 * 60  # spezzone del prof: oltre 7 minuti non è più un «momento»

SYSTEM = """Sei il tutor personale di Valentino, studente del 2° anno di Ingegneria dei Sistemi Robotici e
Intelligenti all'Università di Verona. Valentino non vuole riguardare 3 ore di lezione né prendere appunti: vuole
capire davvero, in modo rilassato, a blocchi brevi, e arrivare preparato agli esami di febbraio.

Da UNA lezione registrata costruisci una LEZIONE GUIDATA di 25-40 minuti, fatta di 4-7 MOMENTI CHIAVE (i pezzi
che contano davvero: concetti nuovi, metodi d'esame, esempi svolti importanti, cose che il prof dice che
chiederà). Salta saluti, logistica, ripetizioni, digressioni.

Per ogni momento:
- "inizio_s"/"fine_s": lo spezzone della registrazione in cui il prof spiega proprio quel punto (2-7 minuti,
  secondi dall'inizio, presi dai timestamp della trascrizione; fine_s > inizio_s). Valentino lo guarderà.
- "idea": la frase da ricordare (max 20 parole).
- "semplice": spiegazione parlata, come la direbbe un amico bravissimo seduto accanto: tu, frasi brevi,
  un'immagine o analogia concreta, perché serve (a cosa, in robotica/ingegneria/all'esame), cosa c'era prima
  che serve ora. 90-170 parole. Verrà LETTA DA UNA VOCE: niente formule LaTeX, niente simboli, niente elenchi;
  scrivi i simboli a parole ("v in uscita", "tau uguale R per C").
- "contesto": 1-2 frasi su dove si colloca (lezione precedente, prossimo passo, altro corso). Testo normale.
- "lavagna": 3-7 passi che compaiono uno alla volta come alla lavagna. Ogni passo ha "scritto" (markdown con
  LaTeX $...$ o $$...$$: una formula o un passaggio, corto) e "detto" (la frase che la voce dice mentre appare,
  10-35 parole, senza LaTeX). L'ultimo passo è il risultato o la regola finale.
- "quaderno": esercizio da fare A MANO adesso. "consegna" (markdown+LaTeX, numeri concreti, fattibile in
  "minuti" 5-15), "suggerimento" (un aiuto che non dà la soluzione), "passi" (soluzione completa 2-8 passi,
  markdown+LaTeX), "risultato" (il risultato finale per controllarsi).
- "verifica": 1-2 domande a scelta multipla (4 opzioni, "corretta" = indice 0-3, "perche" = spiegazione breve)
  che controllano la comprensione, non la memoria.

Inoltre:
- "titolo": titolo parlante della lezione (non il nome del file).
- "perche_conta": 2-3 frasi, il motivo per cui questa lezione vale il tempo di Valentino.
- "prima_di_iniziare": 0-3 prerequisiti da rinfrescare (frase breve ciascuno).
- "porta_a_casa": 4-7 punti da sapere (markdown+LaTeX ammesso).
- "segnali_esame": le frasi in cui il prof dice cosa conta all'esame, con "inizio_s" (dalla trascrizione/appunti).
- "ascolto": copione per la MODALITÀ ASCOLTO (8-10 minuti parlati, 1000-1400 parole): racconta la lezione come
  un podcast a una persona sola, in ordine, con esempi a parole, senza formule scritte né elenchi; chiudi con un
  riassunto di 3 frasi.

Regole:
- Segui il METODO DIDATTICO DEL CORSO indicato sotto: decide forma di lavagna, quaderno e verifica.
- Basati sul materiale della lezione; se aggiungi un chiarimento che non c'è, va bene ma resta coerente con il
  corso. Non inventare cose che il prof non ha fatto passare per esame.
- La trascrizione è automatica: correggi i termini usando gli appunti.
- Italiano, tono caldo e diretto, mai infantile. Dai del tu."""

_STEP = {"type": "object", "additionalProperties": False, "required": ["scritto", "detto"],
         "properties": {"scritto": {"type": "string"}, "detto": {"type": "string"}}}
_MCQ = {"type": "object", "additionalProperties": False, "required": ["domanda", "opzioni", "corretta", "perche"],
        "properties": {"domanda": {"type": "string"}, "opzioni": {"type": "array", "items": {"type": "string"}},
                       "corretta": {"type": "integer"}, "perche": {"type": "string"}}}
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["titolo", "perche_conta", "prima_di_iniziare", "momenti", "porta_a_casa", "segnali_esame", "ascolto"],
    "properties": {
        "titolo": {"type": "string"},
        "perche_conta": {"type": "string"},
        "prima_di_iniziare": {"type": "array", "items": {"type": "string"}},
        "momenti": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["titolo", "inizio_s", "fine_s", "idea", "semplice", "contesto", "lavagna", "quaderno",
                         "verifica"],
            "properties": {
                "titolo": {"type": "string"}, "inizio_s": {"type": "number"}, "fine_s": {"type": "number"},
                "idea": {"type": "string"}, "semplice": {"type": "string"}, "contesto": {"type": "string"},
                "lavagna": {"type": "array", "items": _STEP},
                "quaderno": {"type": "object", "additionalProperties": False,
                             "required": ["consegna", "minuti", "suggerimento", "passi", "risultato"],
                             "properties": {"consegna": {"type": "string"}, "minuti": {"type": "integer"},
                                            "suggerimento": {"type": "string"},
                                            "passi": {"type": "array", "items": {"type": "string"}},
                                            "risultato": {"type": "string"}}},
                "verifica": {"type": "array", "items": _MCQ},
            }}},
        "porta_a_casa": {"type": "array", "items": {"type": "string"}},
        "segnali_esame": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["citazione", "inizio_s"],
            "properties": {"citazione": {"type": "string"}, "inizio_s": {"type": "number"}}}},
        "ascolto": {"type": "string"},
    },
}


def _notes_for_prompt(notes: dict) -> str:
    """Gli appunti senza flashcard/autoverifica (non servono qui) e con i tempi leggibili."""
    keep = {k: notes.get(k) for k in ("titolo", "riassunto", "sezioni", "concetti", "definizioni", "teoremi",
                                      "formule", "esempi", "segnali_esame")}
    return json.dumps(keep, ensure_ascii=False)


def build_input(lecture_id: int) -> tuple[dict, dict, str, str]:
    with session() as db:
        lec = dict(db.execute("SELECT * FROM lectures WHERE id=?", (lecture_id,)).fetchone())
        course = dict(db.execute("SELECT * FROM courses WHERE id=?", (lec["course_id"],)).fetchone())
    notes_row = notes_existing(lecture_id)
    if not notes_row:
        raise ValueError("Questa lezione non ha ancora gli appunti AI: prima servono quelli.")
    notes = json.loads(uni_path(notes_row["json_path"]).read_text(encoding="utf-8"))
    tr = json.loads((uni_path(lec["folder"]) / "transcript.json").read_text(encoding="utf-8"))
    transcript = _transcript_text(tr["segments"])[:MAX_TRANSCRIPT_CHARS]
    prof = profilo_corso(course["fullname"])
    text = (f"Corso: {course['fullname']}\nLezione: {lec['title']} ({lec['date'] or 'data non nota'})\n"
            f"Durata della registrazione: {_mmss(lec['duration'] or 0)} ({int(lec['duration'] or 0)} s)\n\n"
            f"{testo_per_tutor(prof)}\n\n=== Appunti strutturati della lezione (JSON, tempi in secondi) ===\n"
            f"{_notes_for_prompt(notes)}\n\n=== Trascrizione (timestamp) ===\n{transcript}\n\n"
            "Costruisci la lezione guidata secondo lo schema.")
    h = hashlib.sha256("\x00".join([PROMPT_VERSION, MODEL, prof.chiave, text]).encode()).hexdigest()
    return lec, course, text, h


def _call(text: str, provider: str = "claude", solo: bool = False) -> LLMResult:
    """provider: "claude" (Sonnet, quota Pro) o "codex" (quota ChatGPT Plus). Se non va, ripiega sull'altro
    abbonamento e poi sul locale; mai Gemini/Modal (le trascrizioni restano tra abbonamenti e casa).
    solo=True: solo quel provider, errore se non risponde (gli script di massa non devono toccare l'altra quota)."""
    order = ["codex", "claude"] if provider == "codex" else ["claude", "codex"]
    if solo:
        order = order[:1]
    for prov in order:
        if not check_external_allowed(prov, text, kind="transcript").allowed:
            continue
        try:
            if prov == "claude":
                res = claude_run(SYSTEM, [{"type": "text", "text": text}], SCHEMA, model=MODEL)
                return LLMResult(res.data, "claude", res.model, res.duration_s, usage=getattr(res, "usage", None))
            if codex_runner.available():
                res = codex_runner.run(SYSTEM, text, SCHEMA)
                return LLMResult(res.data, "codex", res.model, res.duration_s)
        except (ClaudeError, codex_runner.CodexError) as e:
            if solo:
                raise
            log.warning("lezione guidata: %s non disponibile (%s), provo il prossimo", prov, e)
    if solo:
        raise codex_runner.CodexError(f"{provider} non ammesso per questo testo (privacy) o non installato")
    return run_json(SYSTEM, text, SCHEMA, "accurato", kind="transcript")


def _clean(data: dict, duration: float) -> dict:
    """Spezzoni dentro la registrazione e in ordine; indici delle risposte validi."""
    dur = max(float(duration or 0), 1.0)
    for m in data["momenti"]:
        a = max(0.0, min(float(m["inizio_s"]), dur - 5))
        b = float(m["fine_s"])
        if b <= a + 20:
            b = a + 180
        m["inizio_s"], m["fine_s"] = round(a), round(min(b, dur, a + MAX_CLIP_S))
        m["verifica"] = [q for q in m["verifica"]
                         if len(q.get("opzioni") or []) >= 2 and 0 <= int(q["corretta"]) < len(q["opzioni"])]
    data["momenti"].sort(key=lambda m: m["inizio_s"])
    return data


def existing(lecture_id: int) -> dict | None:
    with session() as db:
        row = db.execute("SELECT * FROM ai_outputs WHERE kind=? AND target_id=? ORDER BY id DESC LIMIT 1",
                         (KIND, lecture_id)).fetchone()
    return dict(row) if row else None


def generate(lecture_id: int, force: bool = False, voce: bool = True, provider: str = "claude",
             solo: bool = False) -> dict:
    lec, course, text, input_hash = build_input(lecture_id)
    prev = existing(lecture_id)
    if prev and prev["input_hash"] == input_hash and not force and uni_path(prev["json_path"]).exists():
        if voce:
            narra(lecture_id)
        return {**prev, "cached": True}
    res = _call(text, provider, solo)
    data = _clean(res.data, lec["duration"])
    out_dir = uni_path(course["folder"]) / "studio_ai" / "guidate"
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{Path(lec['folder']).name}.json"
    payload = {**data, "lecture_id": lecture_id, "prompt_version": PROMPT_VERSION, "model": res.model,
               "provider": res.provider, "profilo": profilo_corso(course["fullname"]).chiave,
               "created_at": datetime.now().isoformat(timespec="seconds")}
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    usage = res.usage or {}
    row = {"kind": KIND, "target_id": lecture_id, "course_id": lec["course_id"], "input_hash": input_hash,
           "prompt_version": PROMPT_VERSION, "model": res.model, "json_path": rel_to_uni(json_path),
           "md_path": None, "sources": json.dumps([{"tipo": "appunti"}, {"tipo": "trascrizione"}]),
           "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
           "cost_usd": 0.0, "duration_s": res.duration_s, "created_at": payload["created_at"]}
    with session() as db:
        db.execute(f"INSERT INTO ai_outputs ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    if voce:
        narra(lecture_id)
    return {**row, "cached": False}


# --- voce ---------------------------------------------------------------------------------------------------

def _audio_items(data: dict) -> list[tuple[str, str]]:
    """(nome file, testo) di tutto ciò che la voce legge."""
    items = [("intro.mp3", f"{data['titolo']}. {data['perche_conta']}")]
    for i, m in enumerate(data["momenti"]):
        items.append((f"m{i}_semplice.mp3", m["semplice"]))
        items += [(f"m{i}_lav{j}.mp3", s["detto"]) for j, s in enumerate(m["lavagna"])]
    items.append(("ascolto.mp3", data["ascolto"]))
    return items


def _save_manifest(path: Path, manifest: dict[str, str]) -> None:
    part = path.with_suffix(".part")
    try:
        part.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)


def _audio_hash(voice: str, text: str) -> str:
    return hashlib.sha256(f"{voice}\x00{text}".encode()).hexdigest()[:16]


@dataclass
class PendingAudio:
    adir: Path
    voice: str
    items: list[tuple[str, str]]
    manifest: dict[str, str]
    has_manifest: bool
    cached: dict[str, str]
    pending: list[tuple[str, str]]
    hashes: dict[str, str]
    keep: dict[str, str]


def pending_items(lecture_id: int, force: bool = False) -> PendingAudio | None:
    """Legge lo stato della voce. Il chiamante può tenere il lock durante lettura e scrittura."""
    from ..media import tts

    row = existing(lecture_id)
    if not row:
        raise KeyError(lecture_id)
    with session() as db:
        folder = db.execute("SELECT folder FROM lectures WHERE id=?", (lecture_id,)).fetchone()[0]
    adir = uni_path(folder) / "guidata"
    manifest_path = adir / "voce.json"
    data = json.loads(uni_path(row["json_path"]).read_text(encoding="utf-8"))
    provider = (data.get("provider") or "").strip().lower()
    models = [model.strip().lower() for model in (row["model"], data.get("model")) if model]
    if provider == "local" or not models or any(
        not model.startswith(("claude", "codex", "sonnet")) for model in models
    ):
        log.info("Lezione guidata %s: voce locale non ancora disponibile", lecture_id)
        return None
    has_manifest = manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if has_manifest else {}
    voice = tts.voice_id()
    items = _audio_items(data)
    cached = {}
    pending = []
    hashes = {}
    for name, text in items:
        hashes[name] = _audio_hash(voice, text)
        if not force and manifest.get(name) == hashes[name] and (adir / name).is_file():
            cached[name] = hashes[name]
        else:
            pending.append((name, text))

    # Una clip Edge con lo stesso testo resta disponibile finché non arriva quella nuova.
    keep = dict(cached)
    for name, text in pending:
        if not force and manifest.get(name) == _audio_hash(tts.VOICE, text) and (adir / name).is_file():
            keep[name] = manifest[name]
    return PendingAudio(adir, voice, items, manifest, has_manifest, cached, pending, hashes, keep)


def narra(lecture_id: int, force: bool = False) -> dict[str, str] | None:
    """Genera gli mp3 mancanti o cambiati, oppure tutti con force. None se la lezione resta in locale."""
    from ..media import tts

    with file_lock(LOCAL_DIR / "locks" / f"guided-tts-{lecture_id}.lock", "lezione guidata"):
        state = pending_items(lecture_id, force)
        if state is None:
            return None
        state.adir.mkdir(parents=True, exist_ok=True)
        manifest_path = state.adir / "voce.json"
        # Invalida gli hash prima di sostituire i file, anche se il batch viene interrotto.
        cached = state.keep
        if cached != state.manifest or not state.has_manifest:
            _save_manifest(manifest_path, cached)
        if state.pending:
            edge_fallbacks: set[str] = set()
            written = tts.synthesize_many(state.pending, state.adir, edge_fallbacks=edge_fallbacks)
            if written:
                for name, text in state.pending:
                    if name in written:
                        cached[name] = _audio_hash(tts.VOICE, text) if name in edge_fallbacks else state.hashes[name]
                _save_manifest(manifest_path, cached)
        return {name: f"guidata/{name}" for name in cached}


def estimated_minutes(lesson: dict) -> int:
    """Tempo degli spezzoni, del quaderno e delle altre fasi della lezione."""
    total = sum((m["fine_s"] - m["inizio_s"]) / 60 + m["quaderno"]["minuti"] + 4
                for m in lesson["momenti"])
    return floor(total + 0.5)


def get(lecture_id: int) -> dict:
    """Lezione guidata pronta per la pagina, con lo stato della preparazione."""
    row = existing(lecture_id)
    st = _state.get(lecture_id)
    if not row:
        return {"status": st or "assente", "lesson": None, "audio": {}}
    data = json.loads(uni_path(row["json_path"]).read_text(encoding="utf-8"))
    with session() as db:
        folder = db.execute("SELECT folder FROM lectures WHERE id=?", (lecture_id,)).fetchone()[0]
    adir = uni_path(folder) / "guidata"
    manifest_path = adir / "voce.json"
    names = (json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file()
             else (p.name for p in adir.glob("*.mp3")))
    audio = {name: f"guidata/{name}" for name in names if (adir / name).is_file()}
    return {"status": st or "pronta", "lesson": data, "audio": audio, "model": row["model"],
            "created_at": row["created_at"], "estimated_minutes": estimated_minutes(data)}


_CHECK_WORK_PROPERTIES = {
    "esito": {"type": "string", "enum": ["corretto", "parziale", "da_rivedere"]},
    "feedback_md": {"type": "string"},
    "errore_principale": {"type": "string"},
    "prossimo_passo": {"type": "string"},
}
CHECK_WORK_SCHEMA = {
    "type": "object",
    "properties": _CHECK_WORK_PROPERTIES,
    "required": list(_CHECK_WORK_PROPERTIES),
    "additionalProperties": False,
}


def check_quaderno(lecture_id: int, moment_idx: int, images: list[str] | None = None,
                   text: str | None = None) -> dict:
    lesson = get(lecture_id)["lesson"]
    if lesson is None:
        raise KeyError("Lezione guidata assente.")
    moments = lesson["momenti"]
    if not 0 <= moment_idx < len(moments):
        raise ValueError("Momento della lezione guidata non valido.")
    text = (text or "").strip()
    if not images and not text:
        raise ValueError("Allega lo svolgimento o scrivilo.")

    ready, skipped = [], 0
    if images:
        check_data_urls(images)
        extra = max(0, len(images) - MAX_PHOTOS_PER_ANSWER)
        ready, skipped = prepare_images(images[:MAX_PHOTOS_PER_ANSWER])
        skipped += extra
        if not ready:
            raise ValueError("Nessuna foto o pagina valida.")

    work = moments[moment_idx]["quaderno"]
    steps = "\n".join(f"{i}. {step}" for i, step in enumerate(work["passi"], 1))
    content = [{"type": "text", "text": (
        f"Consegna\n{work['consegna']}\n\nSoluzione passo per passo\n{steps}\n"
        f"Risultato\n{work['risultato']}\n\nSvolgimento dello studente\n{text or '(vedi allegati)'}"
    )}, *ready]
    res = run_json_content(
        "Sei il tutor. Valuta lo svolgimento dello studente e accetta metodi equivalenti. "
        "Indica l'errore principale, se presente, e un prossimo passo concreto. "
        "Scrivi in italiano, con un feedback di al massimo 6-8 righe chiare.",
        content, CHECK_WORK_SCHEMA, quality="veloce", kind="exam_answers", require_images=bool(ready),
    )
    attached = len(ready) + skipped if skipped else len(images or [])
    return {**res.data, "provider": res.provider,
            "foto": photo_notice(attached, len(ready), getattr(res, "images_sent", 0))}


# --- coda in background (un lavoro alla volta, dentro il server) -------------------------------------------

_q: queue.Queue[int] = queue.Queue()
_state: dict[int, str] = {}
_worker: threading.Thread | None = None
_lock = threading.Lock()


def _loop() -> None:
    while True:
        lid = _q.get()
        _state[lid] = "in_preparazione"
        try:
            generate(lid)
            _state.pop(lid, None)
        except Exception as e:  # noqa: BLE001
            log.exception("lezione guidata %s non riuscita", lid)
            _state[lid] = f"errore: {str(e)[:200]}"


def request(lecture_id: int) -> None:
    global _worker
    if _state.get(lecture_id) in ("in_coda", "in_preparazione"):
        return
    _state[lecture_id] = "in_coda"
    _q.put(lecture_id)
    with _lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_loop, name="guided-worker", daemon=True)
            _worker.start()
