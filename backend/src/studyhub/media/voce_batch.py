"""Scambio di clip Chatterbox e prenotazione delle lezioni tra worker."""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..ai import guided
from ..config import LOCAL_DIR
from ..db import session
from ..filelock import file_lock
from ..paths import safe_name
from . import tts

CLAIMS_TTL_SECONDS = 24 * 3600

_STATO_FIELDS = (
    "lezioni", "appunti", "guidata", "guidata_locale", "voce_chatterbox_completa",
    "voce_da_fare_edge", "voce_mancante_parziale", "clip_da_fare", "claimed",
)

# Bitrate (kbit/s) per indice MPEG e per layer I, II, III.
_MPEG1_BITRATES = (
    (32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
)
_MPEG2_LAYER1_BITRATES = (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256)
_MPEG2_BITRATES = (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)


def _claims_lock():
    return file_lock(LOCAL_DIR / "locks" / "voce_claims.lock", "voce_claims")


def _lecture_lock(lecture_id: int):
    return file_lock(LOCAL_DIR / "locks" / f"guided-tts-{lecture_id}.lock", "lezione guidata")


def _write_bytes(path: Path, data: bytes) -> None:
    part = path.with_suffix(".part")
    try:
        part.write_bytes(data)
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)


def _write_json(path: Path, data: dict) -> None:
    _write_bytes(path, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))


def _read_claims(now: datetime) -> dict[int, dict[str, str]]:
    try:
        data = json.loads((LOCAL_DIR / "voce_claims.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    cutoff = now - timedelta(seconds=CLAIMS_TTL_SECONDS)
    claims = {}
    for key, entry in data.items():
        try:
            lecture_id = int(key)
            at = datetime.fromisoformat(entry["at"])
            if str(lecture_id) == key and isinstance(entry["by"], str) and at.tzinfo and at >= cutoff:
                claims[lecture_id] = entry
        except (KeyError, TypeError, ValueError):
            continue
    return claims


def claimed_ids() -> set[int]:
    with _claims_lock():
        return set(_read_claims(datetime.now(timezone.utc)))


def _add_claims(claims: dict[int, dict[str, str]], ids: list[int], by: str, now: datetime) -> list[int]:
    claimed = [lecture_id for lecture_id in dict.fromkeys(ids) if lecture_id not in claims]
    claims.update({lecture_id: {"by": by, "at": now.isoformat()} for lecture_id in claimed})
    _write_json(LOCAL_DIR / "voce_claims.json", claims)
    return claimed


def claim(ids: list[int], by: str = "colab") -> list[int]:
    """Prenota gli ID ancora liberi e restituisce quelli acquisiti in questo tentativo."""
    with _claims_lock():
        now = datetime.now(timezone.utc)
        return _add_claims(_read_claims(now), ids, by, now)


def release(ids: list[int] | None = None, *, all_claims: bool = False) -> int:
    with _claims_lock():
        claims = _read_claims(datetime.now(timezone.utc))
        removed = set(claims) if all_claims else claims.keys() & set(ids or ())
        _write_json(LOCAL_DIR / "voce_claims.json", {
            lecture_id: entry for lecture_id, entry in claims.items() if lecture_id not in removed
        })
        return len(removed)


def candidates(
    limit: int | None = None, dal_fondo: bool = False, exclude: set[int] | None = None,
) -> list[dict]:
    if limit is not None and limit <= 0:
        return []
    excluded = claimed_ids() | (exclude or set())
    with session() as db:
        rows = db.execute(
            """SELECT l.*, c.fullname AS course, g.model
               FROM courses c JOIN lectures l ON l.course_id = c.id
               JOIN ai_outputs g ON g.id = (
                   SELECT id FROM ai_outputs WHERE kind = ? AND target_id = l.id ORDER BY id DESC LIMIT 1
               )
               WHERE c.active = 1 AND c.passed = 0 AND c.stage IN ('corrente', 'arretrato')
               AND (g.model LIKE 'claude%' OR g.model LIKE 'codex%' OR g.model LIKE 'sonnet%')
               ORDER BY CASE
                   WHEN c.fullname LIKE '%algebra lineare%' THEN 0
                   WHEN c.fullname LIKE '%analisi matematica%' THEN 1
                   ELSE 2
               END, l.date DESC, l.number DESC, l.id DESC""",
            (guided.KIND,),
        ).fetchall()
    result = []
    for row in reversed(rows) if dal_fondo else rows:
        if row["id"] in excluded:
            continue
        state = guided.pending_items(row["id"])
        if state is not None and tts.allowed_items(state.pending):
            result.append(dict(row))
            if len(result) == limit:
                break
    return result


def _check_export_destination(out_dir: Path, claims: dict[int, dict[str, str]]) -> None:
    try:
        job = json.loads((out_dir / "job.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    reserved = claims.keys() & {item["lecture_id"] for item in job["items"]}
    if reserved:
        ids = ", ".join(map(str, sorted(reserved)))
        raise ValueError(f"La cartella contiene un job con lezioni ancora prenotate ({ids}). "
                         "Esegui voce-importa o voce-libera prima di riutilizzarla.")


def export_job(ids: list[int], out_dir: Path, by: str = "colab") -> dict:
    with _claims_lock():
        claims = _read_claims(datetime.now(timezone.utc))
        _check_export_destination(out_dir, claims)
        excluded = set(claims)
    if not ids:
        return {"lectures": 0, "items": 0, "job_path": None, "voice_path": None, "skipped_lectures": 0}

    engine, voice_name = tts._voice_config()
    if engine != "chatterbox":
        raise ValueError("L'esportazione richiede tts_engine=chatterbox.")
    voice_id = tts.voice_id()
    voice = tts._modal_voice(engine, voice_name)

    requested = list(dict.fromkeys(ids))
    by_lecture = {}
    for lecture_id in requested:
        if lecture_id in excluded:
            continue
        with _lecture_lock(lecture_id):
            try:
                state = guided.pending_items(lecture_id)
            except KeyError as exc:
                if exc.args != (lecture_id,):
                    raise
                continue
            if state is None or state.voice != voice_id:
                continue
            items = [
                {"key": f"{lecture_id}/{name}", "lecture_id": lecture_id, "name": name,
                 "text_hash": state.hashes[name], "text": cleaned}
                for name, _, cleaned in tts.allowed_items(state.pending)
            ]
            if items:
                by_lecture[lecture_id] = items

    job_path = voice_path = None
    # La verifica finale e la pubblicazione usano lo stesso lock di claim().
    with _claims_lock():
        now = datetime.now(timezone.utc)
        claims = _read_claims(now)
        _check_export_destination(out_dir, claims)
        exported = [lecture_id for lecture_id in by_lecture if lecture_id not in claims]
        items = [item for lecture_id in exported for item in by_lecture[lecture_id]]
        if items:
            out_dir.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(out_dir / "out", ignore_errors=True)
            (out_dir / "results.jsonl").unlink(missing_ok=True)
            job_path = out_dir / "job.json"
            voice_path = out_dir / "voice.wav"
            _write_bytes(voice_path, voice["wav"])
            _write_json(job_path, {
                "version": 1, "voice_id": voice_id, "engine": engine,
                "voice": {"name": voice_name, "text": voice["text"]}, "items": items,
            })
            _add_claims(claims, exported, by, now)
    return {
        "lectures": len(exported), "items": len(items), "job_path": job_path, "voice_path": voice_path,
        "skipped_lectures": len(requested) - len(exported),
    }


def is_valid_mp3(data: bytes) -> bool:
    offset = 0
    if data.startswith(b"ID3"):
        if len(data) < 10 or data[3] not in (2, 3, 4) or any(byte & 0x80 for byte in data[6:10]):
            return False
        size = 0
        for byte in data[6:10]:
            size = (size << 7) | byte
        footer = 10 if data[3] == 4 and data[5] & 0x10 else 0
        offset = 10 + size + footer

    header = data[offset:offset + 4]
    if len(header) < 4 or header[0] != 0xFF or header[1] & 0xE0 != 0xE0:
        return False
    version = (header[1] >> 3) & 3
    layer = 4 - ((header[1] >> 1) & 3)
    bitrate_index = header[2] >> 4
    rate_index = (header[2] >> 2) & 3
    if version == 1 or layer == 4 or bitrate_index in (0, 15) or rate_index == 3 or header[3] & 3 == 2:
        return False

    sample_rate = (44100, 48000, 32000)[rate_index] // {0: 4, 2: 2, 3: 1}[version]
    if version == 3:
        bitrates = _MPEG1_BITRATES[layer - 1]
    else:
        bitrates = _MPEG2_LAYER1_BITRATES if layer == 1 else _MPEG2_BITRATES
    bitrate = bitrates[bitrate_index - 1] * 1000
    padding = (header[2] >> 1) & 1
    if layer == 1:
        frame_size = (12 * bitrate // sample_rate + padding) * 4
    else:
        factor = 72 if layer == 3 and version != 3 else 144
        frame_size = factor * bitrate // sample_rate + padding
    return len(data) - offset >= frame_size


def import_results(out_dir: Path) -> dict:
    job = json.loads((out_dir / "job.json").read_text(encoding="utf-8"))
    by_lecture: dict[int, list[dict]] = {}
    for item in job["items"]:
        lecture_id = item["lecture_id"]
        if type(lecture_id) is not int:
            raise ValueError("Il job contiene un ID lezione non valido.")
        by_lecture.setdefault(lecture_id, []).append(item)

    result = {"imported": 0, "skipped_changed": 0, "invalid": 0, "missing": 0, "completed_lectures": []}
    out_root = out_dir.resolve()
    for lecture_id, items in by_lecture.items():
        with _lecture_lock(lecture_id):
            try:
                state = guided.pending_items(lecture_id)
            except (KeyError, FileNotFoundError) as exc:
                if isinstance(exc, KeyError) and exc.args != (lecture_id,):
                    raise
                state = None

            updated = set()
            for item in items:
                name = item["name"]
                if not isinstance(name, str) or not name.endswith(".mp3") or safe_name(name) != name:
                    result["skipped_changed"] += 1
                    continue
                source = out_root / "out" / str(lecture_id) / name
                if not source.resolve().is_relative_to(out_root):
                    result["skipped_changed"] += 1
                    continue
                try:
                    data = source.read_bytes()
                except (FileNotFoundError, IsADirectoryError):
                    result["missing"] += 1
                    continue
                if not is_valid_mp3(data):
                    result["invalid"] += 1
                    continue
                if state is None or name not in state.hashes or state.hashes[name] != item["text_hash"]:
                    result["skipped_changed"] += 1
                    continue
                state.adir.mkdir(parents=True, exist_ok=True)
                _write_bytes(state.adir / name, data)
                state.manifest[name] = item["text_hash"]
                updated.add(name)
                result["imported"] += 1

            if state is None:
                continue
            if updated:
                guided._save_manifest(state.adir / "voce.json", state.manifest)
            pending = {name for name, _, _ in tts.allowed_items(state.pending)}
            if pending <= updated:
                release([lecture_id])
                result["completed_lectures"].append(lecture_id)
    return result


def stato() -> dict:
    """Conta le clip consentite rispetto al campione Chatterbox configurato."""
    claimed = claimed_ids()
    voice = f"chatterbox:{tts._voice_config()[1]}"
    with session() as db:
        rows = db.execute(
            """SELECT c.id AS course_id, c.fullname AS course, l.id AS lecture_id,
                   EXISTS (SELECT 1 FROM ai_outputs WHERE kind = 'lecture_notes' AND target_id = l.id) AS appunti,
                   EXISTS (SELECT 1 FROM ai_outputs WHERE kind = ? AND target_id = l.id) AS guidata
               FROM courses c LEFT JOIN lectures l ON l.course_id = c.id
               WHERE c.active = 1 AND c.passed = 0
               ORDER BY c.fullname, c.id, l.id""",
            (guided.KIND,),
        ).fetchall()

    courses = {}
    for row in rows:
        course_id, lecture_id = row["course_id"], row["lecture_id"]
        if course_id not in courses:
            courses[course_id] = {"course_id": course_id, "course": row["course"], **dict.fromkeys(_STATO_FIELDS, 0)}
        counts = courses[course_id]
        if lecture_id is None:
            continue
        counts["lezioni"] += 1
        counts["appunti"] += row["appunti"]
        counts["guidata"] += row["guidata"]
        counts["claimed"] += lecture_id in claimed
        if not row["guidata"]:
            continue
        state = guided.pending_items(lecture_id)
        if state is None:
            counts["guidata_locale"] += 1
            continue
        pending = edge = 0
        for name, text, _ in tts.allowed_items(state.items):
            present = (state.adir / name).is_file()
            if present and state.manifest.get(name) == guided._audio_hash(voice, text):
                continue
            pending += 1
            edge += present and state.manifest.get(name) == guided._audio_hash(tts.VOICE, text)
        counts["clip_da_fare"] += pending
        if not pending:
            counts["voce_chatterbox_completa"] += 1
        elif pending == edge:
            counts["voce_da_fare_edge"] += 1
        else:
            counts["voce_mancante_parziale"] += 1

    return {
        "courses": list(courses.values()),
        "totals": {field: sum(course[field] for course in courses.values()) for field in _STATO_FIELDS},
    }
