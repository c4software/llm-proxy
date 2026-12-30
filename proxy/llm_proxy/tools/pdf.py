"""
Le texte d'un PDF, par pypdf (sans OCR), pour `web_fetch` et les fichiers
joints (surfaces/documents.py).

Lu dans un PROCESSUS à part, ce fichier lancé seul : un petit PDF peut
demander un long calcul sur une seule page, qu'un fil ne permet pas
d'arrêter. Tué au délai ou à l'annulation, borné en mémoire.
"""

import asyncio
import io
import json
import logging
import os
import sys
import time
from typing import NamedTuple

# Lectures en même temps, pour tout le proxy ; les suivantes attendent, sur
# leur propre délai.
_SLOTS = asyncio.Semaphore(2)
_MEMORY = 1 << 30


class Read(NamedTuple):
    text: str
    why: str                  # pourquoi il n'y a pas de texte, sinon «»
    # Secondes que la lecture a eues quand le temps l'a coupée ; 0 : finie.
    cut: float = 0

    def lasting(self, timeout: float) -> bool:
        """Une autre lecture, sous `timeout`, ne rendrait pas mieux."""
        return not self.cut or self.cut >= timeout * 0.9


async def read(body: bytes, timeout: float, pages: int) -> Read:
    """Le texte, ou pourquoi il n'y en a pas (la suite d'une phrase
    « Error: <url> … »). Au-delà de `pages`, ou des quatre cinquièmes du
    délai, le texte dit qu'il est incomplet. Lève TimeoutError si aucun
    créneau ne s'est libéré, une autre OSError si le processus n'a pas pu
    finir."""
    proc, left = None, 0.0
    try:
        async with asyncio.timeout(timeout) as limit, _SLOTS:
            left = limit.when() - asyncio.get_running_loop().time()
            try:
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-I", os.path.abspath(__file__), str(pages),
                    str(left * 0.8),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, env={})
                out, _ = await proc.communicate(body)
            finally:
                if proc is not None and proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    await asyncio.shield(proc.wait())
    except TimeoutError:
        if not left:
            raise
        return Read("", "is a PDF whose text takes too long to extract", left)
    if proc.returncode < 0:
        raise OSError(f"processus tué (signal {-proc.returncode})")
    if proc.returncode:
        return Read("", "is not a readable PDF (damaged, or too large once unpacked)")
    text, why, cut = json.loads(out)
    return Read(text, why, left if cut else 0)


def extract(body: bytes, pages: int, seconds: float) -> tuple[str, str, bool]:
    """(texte, pourquoi il n'y en a pas, coupé par le temps), dans le
    processus appelant ; s'arrête entre deux pages passé `seconds`."""
    deadline = time.monotonic() + seconds
    try:
        # Importé ici : le proxy démarre sans pypdf.
        from pypdf import PdfReader
    except ImportError:
        return "", ("is a PDF, which this proxy cannot read (pypdf is not "
                    "installed)"), False
    # pypdf signale chaque défaut d'un fichier par un avertissement.
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        reader = PdfReader(io.BytesIO(body))
        if reader.is_encrypted:
            # Souvent chiffré SANS mot de passe (seules l'impression ou la
            # copie sont restreintes) : celui-là s'ouvre. Un algorithme que
            # pypdf ne déchiffre pas seul (AES) lève : même réponse.
            try:
                opened = reader.decrypt("")
            except Exception:
                opened = 0
            if not opened:
                return "", ("is an encrypted PDF (a password is required), "
                            "which this tool cannot read"), False
        total = len(reader.pages)
    except Exception:
        return "", "is not a readable PDF (damaged or truncated file)", False
    parts, count = [], 0
    for n in range(min(total, pages)):
        if n and time.monotonic() > deadline:
            break
        count += 1
        try:
            text = (reader.pages[n].extract_text() or "").strip()
        except Exception:
            text = ""  # page illisible : les autres restent lues
        if text:
            parts.append(text)
    cut = count < min(total, pages)
    if not parts:
        return "", (f"is a PDF with no extractable text ({count} of {total} "
                    f"pages read, probably scanned images): this tool does "
                    f"no OCR"), cut
    if count < total:
        parts.append(f"[only the first {count} of {total} pages were extracted]")
    return "\n\n".join(parts), "", cut


if __name__ == "__main__":
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (_MEMORY, _MEMORY))
    print(json.dumps(extract(sys.stdin.buffer.read(), int(sys.argv[1]),
                             float(sys.argv[2]))))
