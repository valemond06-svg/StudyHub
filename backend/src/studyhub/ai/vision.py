"""Preparazione delle foto (data URL dal browser) da mandare a un modello con vista.

Ridimensiona (lato massimo 1600 px), ricodifica in JPEG e limita il numero: ogni immagine costa token e tempo,
e un modello locale con 32k di contesto non regge una dozzina di foto da 12 megapixel.
Restituisce blocchi nel formato interno di llm.run_json_content: {"type": "image", "media_type", "data" (base64)}.
"""
from __future__ import annotations

import base64
import binascii
import io

import pymupdf
from PIL import Image, ImageOps

from ..ingest.extract import PDF_LOCK

MAX_SIDE = 1600
MAX_IMAGES = 6                    # in totale per chiamata
MAX_PHOTOS_PER_ANSWER = 4
MAX_GRADE_PHOTOS = 6
MAX_DECODED_BYTES = 20 * 1024 * 1024
JPEG_QUALITY = 85
LLM_MAX_BYTES = 5 * 1024 * 1024
LLM_MAX_SIDE = 2048
LLM_RESIZE_SIDE = 1568
PDF_DATA_PREFIX = "data:application/pdf"
JPEG_DATA_HEADER = "data:image/jpeg;base64,"


def _encode_image(im: Image.Image, max_side: int) -> dict:
    im = ImageOps.exif_transpose(im)  # le foto del telefono arrivano ruotate
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        fondo = Image.new("RGB", im.size, "white")
        fondo.paste(im, mask=im.getchannel("A"))
        im = fondo
    else:
        im = im.convert("RGB")
    im.thumbnail((max_side, max_side), Image.LANCZOS)
    im.info.clear()
    out = io.BytesIO()
    im.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return {"type": "image", "media_type": "image/jpeg", "data": base64.b64encode(out.getvalue()).decode("ascii")}


def validate_image_block(block: dict) -> dict:
    """Valida e ricodifica un blocco immagine prima dell'invio a un modello."""
    data = block.get("data")
    if not isinstance(data, str) or not data:
        raise ValueError("Immagine senza dati base64.")
    if len(data) > 4 * ((LLM_MAX_BYTES + 2) // 3):
        raise ValueError("Immagine oltre il limite di 5 MB.")
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        raise ValueError("Dati base64 dell'immagine non validi.") from None
    if len(raw) > LLM_MAX_BYTES:
        raise ValueError("Immagine oltre il limite di 5 MB.")

    try:
        with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG", "WEBP", "GIF")) as im:
            if max(im.size) > LLM_MAX_SIDE:
                raise ValueError(f"Lato dell'immagine oltre {LLM_MAX_SIDE} pixel.")
            if Image.MIME.get(im.format) != block.get("media_type"):
                raise ValueError("Tipo MIME dell'immagine non corrispondente.")
            return _encode_image(im, LLM_RESIZE_SIDE)
    except (OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError("Immagine non valida.") from None


def prepare_image(data_url: str, max_side: int = MAX_SIDE) -> dict | None:
    """Un data URL 'data:image/...;base64,...' -> blocco immagine ridimensionato, o None se non è un'immagine valida."""
    if not isinstance(data_url, str) or not data_url.startswith("data:image/") or "," not in data_url:
        return None
    header, _, payload = data_url.partition(",")
    if ";base64" not in header:
        return None
    try:
        raw = base64.b64decode(payload, validate=False)
    except (binascii.Error, ValueError):
        return None
    if not raw or len(raw) > MAX_DECODED_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(raw)) as im:
            return _encode_image(im, max_side)
    except Exception:  # file troncato, formato non supportato, decompression bomb
        return None


def check_data_url(url: object) -> None:
    if not isinstance(url, str) or not url.startswith(("data:image/", PDF_DATA_PREFIX)):
        raise ValueError("Allega un'immagine o un PDF in formato data URL base64.")
    comma = url.find(",", 0, 100)
    if comma < 0 or not url.endswith(";base64", 0, comma):
        raise ValueError("Allega un'immagine o un PDF in formato data URL base64.")
    encoded_size = len(url) - comma - 1
    padding = 2 if url.endswith("==") else int(url.endswith("="))
    if encoded_size * 3 // 4 - padding > MAX_DECODED_BYTES:
        raise OverflowError(f"Immagine o PDF oltre il limite di {MAX_DECODED_BYTES // (1024 * 1024)} MB.")


def render_pdf_data_url(data_url: str, max_pages: int = MAX_PHOTOS_PER_ANSWER, max_side: int = MAX_SIDE) -> dict:
    if not isinstance(data_url, str) or not data_url.startswith(PDF_DATA_PREFIX):
        raise ValueError("Allega un PDF in formato data URL base64.")
    check_data_url(data_url)
    try:
        raw = base64.b64decode(data_url.partition(",")[2], validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("Dati base64 del PDF non validi.") from None
    if len(raw) > MAX_DECODED_BYTES:
        raise OverflowError(f"PDF oltre il limite di {MAX_DECODED_BYTES // (1024 * 1024)} MB.")
    if not raw.startswith(b"%PDF-"):
        raise ValueError("Il file non è un PDF valido.")

    pages = []
    try:
        with PDF_LOCK, pymupdf.open(stream=raw, filetype="pdf") as doc:
            total = len(doc)
            if doc.is_encrypted or total < 1:
                raise ValueError("Il PDF è protetto da password o non contiene pagine.")
            for idx in range(min(total, max_pages)):
                page = doc[idx]
                rect = page.rect
                long_side = max(rect.width, rect.height, 1.0)
                scale = min(3.0, max(1.0, max_side / long_side))
                # Limita il raster intermedio quando il PDF usa una pagina di dimensioni eccezionali.
                scale = min(scale, 3 * max_side / long_side)
                pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                with Image.frombytes("RGB", (pix.width, pix.height), pix.samples) as im:
                    pages.append(JPEG_DATA_HEADER + _encode_image(im, max_side)["data"])
    except (RuntimeError, OSError):
        raise ValueError("Impossibile leggere le pagine del PDF.") from None
    return {"pages": pages, "total_pages": total, "truncated": total > max_pages}


def prepare_images(data_urls: list, limit: int = MAX_IMAGES, max_side: int = MAX_SIDE) -> tuple[list[dict], int]:
    """(immagini pronte, quante scartate perché non valide o oltre il limite)."""
    ready, skipped = [], 0
    for url in data_urls:
        if isinstance(url, str) and url.startswith(PDF_DATA_PREFIX):
            remaining = max(0, limit - len(ready))
            try:
                pdf = render_pdf_data_url(url, max_pages=remaining, max_side=max_side)
            except (ValueError, OverflowError):
                skipped += 1
                continue
            pages = pdf["pages"]
            ready.extend({"type": "image", "media_type": "image/jpeg", "data": page.removeprefix(JPEG_DATA_HEADER)}
                         for page in pages)
            skipped += pdf["total_pages"] - len(pages)
            continue
        if len(ready) >= limit:
            skipped += 1
            continue
        block = prepare_image(url, max_side)
        if block:
            ready.append(block)
        else:
            skipped += 1
    return ready, skipped


def photo_notice(requested: int, prepared: int, read: int, *, unit: str = "foto") -> dict:
    """Dice allo studente cosa è successo alle sue foto: mai lasciargli credere che siano state lette."""
    avviso = None
    if requested and read == 0:
        avviso = (f"⚠ Le {requested} {unit} dello svolgimento NON sono state lette: nessun modello con vista era "
                  "disponibile (o le foto non erano valide). La correzione si basa solo sul testo scritto, "
                  "quindi i punti degli svolgimenti a mano non sono stati valutati.")
    elif requested and read < requested:
        avviso = (f"⚠ Lette {read} {unit} su {requested}. Escluse {requested - read} {unit} "
                  f"(non valide o oltre il limite di {MAX_GRADE_PHOTOS} per correzione).")
    return {"allegate": requested, "lette": read, "avviso": avviso}


def check_data_urls(urls: object) -> list[str]:
    """Validazione HTTP di immagini e PDF, ciascuno entro il limite di dimensione.
    ValueError (-> 400) per tipo/numero sbagliati, OverflowError (-> 413) per file troppo grande."""
    if not isinstance(urls, list) or not urls:
        raise ValueError("Allega almeno un'immagine o un PDF.")
    if len(urls) > MAX_PHOTOS_PER_ANSWER:
        raise ValueError(f"Al massimo {MAX_PHOTOS_PER_ANSWER} immagini o PDF per risposta.")
    for u in urls:
        check_data_url(u)
    return urls
