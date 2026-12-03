"""Codex CLI (abbonamento ChatGPT Plus di Valentino, quota separata da Claude) come generatore JSON.

Deciso il 30/11/2026: le lezioni guidate possono andare anche a Codex, con le stesse regole di privacy di Claude
(`privacy.SUBSCRIPTION_PROVIDERS`). Codex gira in sola lettura, effimero, in una cartella di lavoro vuota: riceve
il testo del prompt via stdin e le eventuali immagini come file temporanei, e risponde secondo lo
schema JSON passato con `--output-schema`.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from ..filelock import LockTimeout, file_lock
from ..config import LOCAL_DIR

TIMEOUT_S = 25 * 60
WORK_DIR = LOCAL_DIR / "codex_work"
LOCK_FILE = LOCAL_DIR / "codex.lock"  # una chiamata alla volta: la quota Plus è per finestra, meglio non sprecarla
DEFAULT_MODEL = ""                   # vuoto = modello predefinito di ~/.codex/config.toml


class CodexError(Exception):
    pass


class CodexRateLimited(CodexError):
    pass


@dataclass
class CodexResult:
    data: dict
    model: str
    duration_s: float


def _exe() -> str:
    exe = shutil.which("codex") or shutil.which("codex.cmd")
    if not exe:
        raise CodexError("Codex CLI non trovata")
    return exe


def available() -> bool:
    try:
        _exe()
        return True
    except CodexError:
        return False


_LIMITE = ("rate limit", "usage limit", "too many requests", "429", "quota")


def run(system: str, text: str, schema: dict, model: str = DEFAULT_MODEL, effort: str = "medium",
        images: list[dict] | None = None) -> CodexResult:
    exe = _exe()
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    prompt = f"{system}\n\n=== MATERIALE ===\n{text}\n\nRispondi solo con il JSON richiesto dallo schema, senza eseguire comandi."
    with tempfile.TemporaryDirectory(dir=WORK_DIR) as tmp:
        sp, out = Path(tmp) / "schema.json", Path(tmp) / "out.json"
        sp.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        cmd = [exe, "exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "-C", tmp,
               "--output-schema", str(sp), "-o", str(out), "--color", "never",
               "-c", f"model_reasoning_effort={effort}"]
        if model:
            cmd += ["-m", model]
        extensions = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}
        try:
            for idx, block in enumerate(images or []):
                ext = extensions.get(block.get("media_type"), "jpg")
                img_path = Path(tmp) / f"img_{idx}.{ext}"
                img_path.write_bytes(base64.b64decode(block["data"], validate=True))
                cmd += ["-i", str(img_path)]
        except (KeyError, ValueError, TypeError, OSError) as e:
            raise CodexError("Impossibile preparare le immagini per Codex") from e
        cmd.append("-")
        t0 = time.time()
        try:
            with file_lock(LOCK_FILE, f"codex pid {os.getpid()}", timeout=TIMEOUT_S + 300):
                p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=TIMEOUT_S,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except LockTimeout as e:
            raise CodexError("Codex occupato da un'altra chiamata") from e
        except subprocess.TimeoutExpired as e:
            raise CodexError(f"Codex non ha risposto in {TIMEOUT_S // 60} minuti") from e
        except OSError as e:
            raise CodexError("Impossibile avviare Codex o leggere il lock") from e
        tail = (p.stderr or "")[-1500:] + (p.stdout or "")[-500:]
        if p.returncode != 0 or not out.exists():
            if any(k in tail.lower() for k in _LIMITE):
                raise CodexRateLimited(tail.strip()[-300:])
            raise CodexError(f"codex exec uscito con {p.returncode}: {tail.strip()[-300:]}")
        raw = out.read_text(encoding="utf-8").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        a, b = raw.find("{"), raw.rfind("}")
        if a < 0 or b <= a:
            raise CodexError("Codex non ha restituito JSON") from None
        try:
            data = json.loads(raw[a:b + 1])
        except json.JSONDecodeError:
            raise CodexError("Codex non ha restituito JSON valido") from None
    if not isinstance(data, dict):
        raise CodexError("Codex non ha restituito un oggetto JSON")
    return CodexResult(data, f"codex:{model or 'default'}", round(time.time() - t0, 1))
