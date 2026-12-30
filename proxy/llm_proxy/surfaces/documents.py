"""
Les FICHIERS JOINTS d'une requête Messages (`document`) ou Responses
(`input_file`), remplacés par leur texte avant la traduction :
chat/completions n'a pas de forme commune pour eux.

  read(payload)  le corps, chaque fichier joint devenu un bloc de texte

Un PDF est lu par tools/pdf.py, un fichier texte tel quel. Un fichier
désigné par une adresse ou un identifiant n'est pas téléchargé. Ce qui
n'est pas lu le dit au modèle, à sa place.
"""

import base64
import binascii
import hashlib
import time

from ..tools import pdf, web_fetch, webcache


async def _pdf(raw: bytes, deadline: float) -> tuple[str, str]:
    """Le client renvoie ses fichiers à chaque tour : le texte d'un PDF est
    gardé dans le cache web."""
    if len(raw) > web_fetch.PDF_MAX_BYTES:
        return "", f"is larger than {web_fetch.PDF_MAX_BYTES} bytes"
    key = ("attached-pdf", hashlib.sha256(raw).hexdigest())
    got = webcache.CACHE.get(key)
    if got is None:
        try:
            got = await pdf.read(raw, deadline - time.monotonic(),
                                 web_fetch.PDF_MAX_PAGES)
        except OSError:
            return "", "is a PDF that could not be read this time"
        if got.lasting(web_fetch.TIMEOUT):
            webcache.CACHE.put(key, got, len(got.text))
    return got.text, got.why


async def _text(data: str, media: str, name: str, deadline: float) -> str:
    """Le fichier `data` (base64) en texte pour le modèle."""
    name = " ".join(name.replace('"', "'").split()) or "document"
    text = why = ""
    try:
        raw = base64.b64decode("".join(data.split()), validate=True)
        if web_fetch.is_pdf(media, raw):
            text, why = await _pdf(raw, deadline)
        else:
            text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        why = "is neither a PDF nor a text file"
    except (binascii.Error, ValueError):
        why = "is not valid base64"
    if "\0" in text:
        why = "is neither a PDF nor a text file"
    return f"[file {name} not read: it {why}]\n" if why \
        else f'<file name="{name}">\n{text}\n</file>\n'


def _attached(block: dict) -> tuple[str, str, str] | None:
    """(base64, type, nom) d'un fichier joint, ou None : pas un fichier, ou
    un que la traduction rend déjà (texte, adresse, identifiant)."""
    if block.get("type") == "document":
        src = block.get("source")
        if isinstance(src, dict) and src.get("type") == "base64" \
                and isinstance(src.get("data"), str):
            return src["data"], str(src.get("media_type") or ""), str(block.get("title") or "")
    if block.get("type") == "input_file" and isinstance(block.get("file_data"), str):
        head, comma, data = block["file_data"].partition(",")
        media = head.removeprefix("data:").split(";")[0] if comma else ""
        return data if comma else head, media, str(block.get("filename") or "")
    return None


def _files(payload: dict) -> list[tuple[dict, tuple[str, str, str]]]:
    """Les blocs de fichier du corps, résultats d'outils compris."""
    found = []
    items = [x for k in ("messages", "input") if isinstance(payload.get(k), list)
             for x in payload[k]]
    for item in items:
        todo = [item.get("content"), item.get("output")] if isinstance(item, dict) else []
        while todo:
            blocks = todo.pop()
            for b in blocks if isinstance(blocks, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_result":
                    todo.append(b.get("content"))
                elif (attached := _attached(b)) is not None:
                    found.append((b, attached))
    return found


async def read(payload: dict) -> None:
    """Remplace, DANS `payload`, chaque fichier joint par son texte. Le
    délai de `web_fetch` vaut pour tous ensemble."""
    deadline = time.monotonic() + web_fetch.TIMEOUT
    for block, attached in _files(payload):
        kind = "text" if block["type"] == "document" else "input_text"
        text = await _text(*attached, deadline)
        block.clear()
        block.update(type=kind, text=text)
