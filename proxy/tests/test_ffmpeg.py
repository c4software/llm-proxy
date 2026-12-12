"""Le passage de ffmpeg commun (llm_proxy/tools/ffmpeg.py) : son dossier de
travail disparaît dans tous les cas, même quand le processus sort entre le
moment où on le voit vivant et celui où on le tue. Le reste (arguments
fixes, environnement, bornes) est vérifié par ses appelants :
test_transcribe.py et test_music.py."""

import asyncio
import os

import pytest

from llm_proxy.tools import ffmpeg


class Exited:
    """Un processus qui ne répond pas dans le délai, puis se révèle déjà
    sorti quand on le tue (ProcessLookupError), sans que `returncode` ait
    encore été relevé."""

    def __init__(self):
        self.returncode = None
        self.gone = asyncio.Event()

    async def wait(self):
        await self.gone.wait()
        return 0

    def kill(self):
        self.gone.set()
        raise ProcessLookupError


def test_le_dossier_de_travail_disparait_meme_si_le_processus_est_deja_sorti(
        monkeypatch, tmp_path):
    folders = []

    def work():
        folders.append(str(tmp_path / f"w{len(folders)}"))
        os.mkdir(folders[-1])
        return folders[-1]

    async def spawn(*args, **kwargs):
        return Exited()

    monkeypatch.setattr(ffmpeg.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(ffmpeg.run(["ffmpeg", "out"], b"x", 10, 0.01, work))
    assert folders and not os.path.exists(folders[0])
