"""Collegamenti monouso e raccolta temporanea degli allegati dal telefono."""
from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
from dataclasses import dataclass, field
from html import escape
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from logging import LogRecord
from math import ceil
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from ..ai.vision import JPEG_DATA_HEADER, MAX_SIDE, check_data_url, prepare_images

SESSION_TTL = 900
LOGIN_TTL = 300
MOBILE_TOKEN_TTL = 30 * 86400
MAX_ACTIVE = 20
MAX_MOBILE_TOKENS = 16
MAX_UPLOAD_FILES = 6
_TAILSCALE = ip_network("100.64.0.0/10")
_LAN = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
_UPLOAD_WINDOW = 20
_UPLOADS_PER_IP = 6
_UPLOADS_PER_SESSION = 12


def public_links_log_filter(record: LogRecord) -> bool:
    """Esclude dall'access log gli URL che contengono credenziali monouso."""
    return not any(prefix in record.getMessage()
                   for prefix in (" /scatta/", " /collega/", " /api/phone-bridge/public/"))


def network_kind(host: str) -> str | None:
    if host in ("localhost", "testclient"):
        return "loopback"
    try:
        addr = ip_address(host)
    except ValueError:
        return None
    if isinstance(addr, IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.is_loopback:
        return "loopback"
    if addr in _TAILSCALE:
        return "tailscale"
    if any(addr in subnet for subnet in _LAN):
        return "lan"
    return None


def lan_allowed() -> bool:
    return os.environ.get("STUDYHUB_ALLOW_LAN") == "1"


def detect_reachable_hosts(port: int, request_host: str | None = None) -> list[dict]:
    candidates = []
    try:
        candidates.extend(info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    for target in ("100.100.100.100", "192.168.1.1", "8.8.8.8"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect((target, 53))
                candidates.append(probe.getsockname()[0])
        except OSError:
            pass
    if exe := shutil.which("tailscale"):
        try:
            result = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=1,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode == 0:
                candidates.extend(result.stdout.split())
        except (OSError, subprocess.TimeoutExpired):
            pass
    if request_host:
        try:
            candidates.append(urlsplit(f"//{request_host}").hostname)
        except ValueError:
            pass

    addresses = {"tailscale": [], "loopback": []}
    if lan_allowed():
        addresses["lan"] = []
    for host in dict.fromkeys(candidates):
        try:
            addr = IPv4Address(host)
        except ValueError:
            continue
        kind = network_kind(str(addr))
        if kind in addresses:
            addresses[kind].append(f"http://{addr}:{port}")
    labels = {"tailscale": "Tailscale", "loopback": "Questo PC", "lan": "Wi-Fi locale"}
    return [{"kind": kind, "label": labels[kind], "url": url}
            for kind, urls in addresses.items() for url in urls]


@dataclass
class _Capture:
    secret: str
    expires: float
    max_items: int
    label: str | None
    items: list[str] = field(default_factory=list)
    uploads: list[tuple[float, str]] = field(default_factory=list)


@dataclass
class _Login:
    expires: float
    next_path: str


class UploadRateLimited(Exception):
    pass


_lock = Lock()
_captures: dict[str, _Capture] = {}
_logins: dict[str, _Login] = {}
_mobile_tokens: dict[str, float] = {}


def _purge(now: float) -> None:
    for store in (_captures, _logins):
        for key in [key for key, entry in store.items() if entry.expires <= now]:
            del store[key]
    for key in [key for key, exp in _mobile_tokens.items() if exp <= now]:
        del _mobile_tokens[key]


def create_mobile_token() -> str:
    token = "mob_" + secrets.token_urlsafe(32)
    with _lock:
        now = monotonic()
        _purge(now)
        if len(_mobile_tokens) >= MAX_MOBILE_TOKENS:
            del _mobile_tokens[next(iter(_mobile_tokens))]
        _mobile_tokens[token] = now + MOBILE_TOKEN_TTL
    return token


def verify_mobile_token(candidate: str) -> bool:
    if not candidate.startswith("mob_") or not candidate.isascii():
        return False
    with _lock:
        _purge(monotonic())
        return any(secrets.compare_digest(tok, candidate) for tok in list(_mobile_tokens))


def create_session(max_items: int, label: str | None) -> tuple[str, str]:
    bridge_id, secret = secrets.token_urlsafe(12), secrets.token_urlsafe(24)
    with _lock:
        now = monotonic()
        _purge(now)
        if len(_captures) >= MAX_ACTIVE:
            del _captures[next(iter(_captures))]
        _captures[bridge_id] = _Capture(secret, now + SESSION_TTL, max_items, label)
    return bridge_id, secret


def _snapshot(capture: _Capture, now: float, after: int = 0) -> dict:
    return {"items": capture.items[after:], "total": len(capture.items), "max_items": capture.max_items,
            "expires_in": ceil(capture.expires - now)}


def get_session(bridge_id: str, after: int) -> dict:
    with _lock:
        now = monotonic()
        _purge(now)
        return _snapshot(_captures[bridge_id], now, after)


def close_session(bridge_id: str) -> None:
    with _lock:
        _purge(monotonic())
        del _captures[bridge_id]


def _public_capture(bridge_id: str, secret: str) -> _Capture:
    capture = _captures[bridge_id]
    if not secret.isascii() or not secrets.compare_digest(capture.secret, secret):
        raise KeyError(bridge_id)
    return capture


def get_capture(bridge_id: str, secret: str) -> dict:
    with _lock:
        now = monotonic()
        _purge(now)
        capture = _public_capture(bridge_id, secret)
        return {**_snapshot(capture, now), "label": capture.label}


def reserve_upload(bridge_id: str, secret: str, client_ip: str) -> int:
    with _lock:
        now = monotonic()
        _purge(now)
        capture = _public_capture(bridge_id, secret)
        remaining = capture.max_items - len(capture.items)
        if remaining == 0:
            raise ValueError("La sessione ha raggiunto il numero massimo di pagine.")
        capture.uploads = [(at, ip) for at, ip in capture.uploads if at > now - _UPLOAD_WINDOW]
        if (len(capture.uploads) >= _UPLOADS_PER_SESSION
                or sum(ip == client_ip for _, ip in capture.uploads) >= _UPLOADS_PER_IP):
            raise UploadRateLimited("Troppi invii. Attendi qualche secondo e riprova.")
        capture.uploads.append((now, client_ip))
        return remaining


def upload(bridge_id: str, secret: str, files: list[str], remaining: int, *, previews: bool = False) -> dict:
    candidates, skipped = [], 0
    for url in files:
        try:
            check_data_url(url)
        except ValueError:
            skipped += 1
        else:
            candidates.append(url)
    ready, dropped = prepare_images(candidates, limit=remaining, max_side=MAX_SIDE)
    if not ready:
        raise ValueError("Nessuna foto o pagina valida.")
    pages = [JPEG_DATA_HEADER + block["data"] for block in ready]
    with _lock:
        _purge(monotonic())
        capture = _public_capture(bridge_id, secret)
        slots = capture.max_items - len(capture.items)
        added = pages[:slots]
        if not added:
            raise ValueError("La sessione ha raggiunto il numero massimo di pagine.")
        capture.items.extend(added)
        total = len(capture.items)
        result = {"added": len(added), "total": total, "remaining": capture.max_items - total,
                  "truncated": bool(skipped or dropped or len(added) < len(pages))}
        if previews:
            result["pages"] = added
        return result


def create_login(next_path: str) -> str:
    if (len(next_path) > 500 or not next_path.startswith("/") or next_path.startswith("//")
            or "\\" in next_path or any(ord(char) < 32 or ord(char) == 127 for char in next_path)):
        next_path = "/"
    code = secrets.token_urlsafe(24)
    with _lock:
        now = monotonic()
        _purge(now)
        if len(_logins) >= MAX_ACTIVE:
            del _logins[next(iter(_logins))]
        _logins[code] = _Login(now + LOGIN_TTL, next_path)
    return code


def consume_login(code: str) -> str:
    with _lock:
        _purge(monotonic())
        return _logins.pop(code).next_path


def capture_html(capture: dict) -> str:
    title = escape(capture["label"] or "Invia lo svolgimento")
    total, maximum = capture["total"], capture["max_items"]
    thumbs = "".join(f'<img src="{page}" alt="Pagina {idx} inviata">'
                     for idx, page in enumerate(capture["items"], 1))
    disabled = "disabled" if total == maximum else ""
    return rf"""<!doctype html>
<html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · StudyHub</title>
<style>
:root {{ color-scheme: dark; font-family: system-ui, sans-serif; background: #101318; color: #eef2f8; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; padding: 1.25rem; }}
main {{ max-width: 34rem; margin: clamp(1rem, 8vh, 4rem) auto; padding: clamp(1rem, 5vw, 2rem);
       background: #1b2029; border: 1px solid #343d4c; border-radius: 1rem; }}
h1 {{ font-size: clamp(1.35rem, 6vw, 2rem); margin: 0 0 .75rem; overflow-wrap: anywhere; }}
p {{ color: #c2ccdb; line-height: 1.5; }}
progress {{ width: 100%; accent-color: #9dc4ff; }}
.actions {{ display: grid; gap: .75rem; margin-top: 1.25rem; }}
button {{ font: inherit; font-weight: 650; min-height: 3rem; padding: .5rem 1rem;
         border-radius: .65rem; border: 1px solid #526886; background: #26354d; color: #eef2f8; }}
button:first-child {{ background: #a9ccff; color: #101c30; }}
button:disabled {{ opacity: .55; }}
#status {{ min-height: 1.5rem; }}
#previews {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(5.5rem, 1fr)); gap: .65rem; }}
#previews img {{ width: 100%; aspect-ratio: 1; object-fit: contain; background: #303848; border-radius: .5rem; }}
</style></head>
<body><main>
<h1>{title}</h1>
<p id="count">{total} / {maximum} pagine inviate</p>
<progress value="{total}" max="{maximum}" aria-label="Pagine inviate"></progress>
<div class="actions">
<button id="take" type="button" {disabled}>Scatta una foto</button>
<button id="choose" type="button" {disabled}>Scegli immagini o PDF</button>
</div>
<input id="camera" type="file" accept="image/*" capture="environment" hidden>
<input id="files" type="file" accept="image/*,application/pdf,.pdf" multiple hidden>
<p id="status" role="status">{'Invio completato.' if disabled else ''}</p>
<div id="previews">{thumbs}</div>
</main><script>
const byId = id => document.getElementById(id);
const camera = byId('camera'), files = byId('files'), status = byId('status');
const take = byId('take'), choose = byId('choose'), progress = document.querySelector('progress');
const uploadUrl = '/api/phone-bridge/public/' + location.pathname.slice('/scatta/'.length) + '/upload?previews=true';
take.onclick = () => camera.click();
choose.onclick = () => files.click();

function dataUrl(blob) {{
  return new Promise((resolve, reject) => {{
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error('Impossibile leggere il file.'));
    reader.readAsDataURL(blob);
  }});
}}

async function prepare(file) {{
  if (file.type === 'application/pdf' || /\.pdf$/i.test(file.name)) {{
    return dataUrl(new Blob([file], {{type: 'application/pdf'}}));
  }}
  const url = URL.createObjectURL(file);
  try {{
    const image = new Image();
    image.src = url;
    await image.decode();
    const ratio = Math.min(1, {MAX_SIDE} / Math.max(image.naturalWidth, image.naturalHeight));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(image.naturalWidth * ratio));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * ratio));
    const context = canvas.getContext('2d', {{alpha: false}});
    context.fillStyle = '#fff';
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/jpeg', 0.85);
  }} finally {{
    URL.revokeObjectURL(url);
  }}
}}

async function send(input) {{
  const selected = Array.from(input.files);
  input.value = '';
  if (!selected.length) return;
  if (selected.length > {MAX_UPLOAD_FILES}) {{
    status.textContent = 'Scegli al massimo {MAX_UPLOAD_FILES} file alla volta.';
    return;
  }}
  take.disabled = choose.disabled = true;
  status.textContent = 'Preparazione e invio in corso…';
  try {{
    const payload = [];
    for (const file of selected) payload.push(await prepare(file));
    const response = await fetch(uploadUrl, {{
      method: 'POST', credentials: 'omit',
      headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{files: payload}})
    }});
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Invio non riuscito.');
    progress.value = data.total;
    byId('count').textContent = data.total + ' / ' + progress.max + ' pagine inviate';
    for (const [index, page] of data.pages.entries()) {{
      const img = document.createElement('img');
      img.src = page;
      img.alt = 'Pagina ' + (data.total - data.added + index + 1) + ' inviata';
      byId('previews').append(img);
    }}
    status.textContent = data.added === 1 ? '1 pagina inviata.' : data.added + ' pagine inviate.';
    if (data.truncated) status.textContent += ' Alcune pagine o file sono stati scartati.';
  }} catch (error) {{
    status.textContent = error.message || 'Invio non riuscito. Riprova.';
  }} finally {{
    take.disabled = choose.disabled = progress.value >= progress.max;
  }}
}}
camera.onchange = () => send(camera);
files.onchange = () => send(files);
</script></body></html>"""
