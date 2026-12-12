"""
Un passage de ffmpeg sur des octets, pour ce qui convertit de l'audio
(`transcribe` : l'audio du web en WAV ; l'onglet Musique, ui/music.py : le
WAV du backend en MP3). ffmpeg décode des octets qu'on ne maîtrise pas :
  * un sous-processus sans shell, aux arguments donnés par l'appelant et
    FIXES chez lui — rien n'y vient d'une URL ni du fichier —, sans entrée
    standard, sans environnement que PATH, dans un dossier temporaire à
    lui (0700), supprimé dans tous les cas avec l'entrée et la sortie ;
  * l'entrée s'appelle `in`, la sortie est le DERNIER argument (un nom du
    dossier de travail), l'erreur standard part dans `err` ;
  * un délai au-delà duquel le processus est tué, et une sortie lue au plus
    jusqu'à `limit` + 1 octets (l'appelant pose `-fs` et refuse au-delà) ;
  * hors de la boucle asyncio (sous-processus asyncio, écritures dans un
    fil), et tué si l'appel est annulé.
Les arguments sûrs (format d'entrée IMPOSÉ, `-protocol_whitelist file`,
première piste son seulement) sont l'affaire de l'appelant.
"""

import asyncio
import os
import shutil
import tempfile


def workdir() -> str:
    """Le dossier de travail d'un passage (mkdtemp : 0700)."""
    return tempfile.mkdtemp(prefix="llm-proxy-audio-")


def _put(path: str, data: bytes) -> None:
    with open(path, "wb") as fh:
        fh.write(data)


def _take(path: str, limit: int) -> bytes:
    """Le fichier, lu jusqu'à `limit` + 1 octets ; b"" s'il n'existe pas."""
    try:
        with open(path, "rb") as fh:
            return fh.read(limit + 1)
    except OSError:
        return b""


async def run(argv: list[str], body: bytes, limit: int, timeout: float,
              work=workdir) -> tuple[int, bytes, str]:
    """Lance `argv` (le binaire, puis ses arguments ; le dernier nomme la
    sortie) sur `body`, écrit en `in` → (code de sortie, octets de la
    sortie lus jusqu'à `limit` + 1, début de l'erreur standard). Lève
    asyncio.TimeoutError au-delà de `timeout`, OSError si ffmpeg ne se
    lance pas (disparu, disque plein). `work` : la fabrique du dossier de
    travail (les tests le placent)."""
    folder = await asyncio.to_thread(work)
    proc = None
    try:
        await asyncio.to_thread(_put, os.path.join(folder, "in"), body)
        with open(os.path.join(folder, "err"), "wb") as err:
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=folder, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=err,
                env={"PATH": os.environ.get("PATH", os.defpath)})
        code = await asyncio.wait_for(proc.wait(), timeout)
        out = await asyncio.to_thread(
            _take, os.path.join(folder, argv[-1]), limit)
        said = await asyncio.to_thread(_take, os.path.join(folder, "err"), 300)
        return code, out, said.decode("utf-8", "replace").strip()[:300]
    finally:
        try:
            # Délai, annulation de l'appel, erreur : ffmpeg ne survit pas.
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:  # sorti entre-temps
                    pass
                await asyncio.shield(proc.wait())
        finally:
            # Le dossier (l'entrée, jusqu'à des centaines de Mo) part dans
            # tous les cas.
            await asyncio.to_thread(shutil.rmtree, folder, True)
