"""L'onglet Musique (ui/music.py, ui/music_routes.py, storage/music.py)
contre un FAUX backend — httpx2.MockTransport, aucun réseau : son
catalogue et sa route `/v1/audio/music`. Les
requêtes passent par l'application entière (httpx.ASGITransport) dans UNE
boucle asyncio : la génération est une tâche de fond, détachée de la
requête qui la lance. ffmpeg est un faux (ses arguments notés), sauf dans
le test qui prend le vrai s'il est installé.

Un test par comportement ; les familles d'entrées sont des tables, et
l'assertion nomme l'entrée fautive."""

import asyncio
import json
import shutil
import struct
import sys
import threading

import conftest  # noqa: F401 — pose CONFIG_PATH avant tout import du paquet
import httpx
import httpx2
import pytest

from fakes import everywhere, fake_backend, quota_limited
from llm_proxy import app as A
from llm_proxy.access import auth
from llm_proxy.storage import conversations, music as library
from llm_proxy.ui import music, music_routes

MODEL = "silentchuck/yue2-3b"


def wav(seconds: float = 0.5, rate: int = 8000) -> bytes:
    """Un vrai WAV PCM 16 bits mono, de silence."""
    data = bytes(int(seconds * rate) * 2)
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", len(data)) + data)


# Une partition au format de YuE2. Le chant commence sur une note que
# l'instrument tenait (`d2-`), et finit sur une autre (`^f16-`), dont la
# suite perdrait son dièse ; le dernier groupe change de mesure.
SCORE = """X:1
T:
M:4/4
L:1/16
Q:1/4=70
V: Vocal clef=treble name="Vocal Melody" snm="Vocal"
V: Ins clef=treble name="Ins Melody" snm="Inst."
K:Bb
% intro
V: Vocal
"Bb"z16|z16|
V: Ins
Z|f6f2f2a2c'2d2-|
% pre-chorus
V: Vocal
"Gm"z3Bb2aa-"F/A"a2^ff3=dg-|"Eb"g3z12z|Z2|
V: Ins
d8z8|^f16-|f8f8|_B,16|
% outro
V: Vocal
M:3/4
"Bb"z12|
V: Ins
M:3/4
b12|
"""


# Un faux ffmpeg : note ses arguments, et écrit en sortie (dernier argument)
# un « MP3 » (en-tête ID3) qui porte la taille de l'entrée.
FAUX_FFMPEG = """#!{python}
import json, sys
json.dump(sys.argv[1:], open({seen!r}, "w"))
data = open("in", "rb").read()
open(sys.argv[-1], "wb").write(b"ID3\\x04\\x00" + str(len(data)).encode() + bytes(64))
"""


class Backend:
    """Le faux backend « silentchuck » : son catalogue (`listed`), la
    réponse de `/v1/audio/music` (`music` : une httpx2.Response, ou None
    pour un WAV ; `score` : la partition d'un `plan_only` ; `hold` : un Event qui retient la réponse), et les
    requêtes reçues."""

    def __init__(self):
        self.listed = ["yue2-3b"]
        self.music = None
        self.score = SCORE
        self.hold = None
        self.jobs = []          # les états lus du job, dans l'ordre
        self.requests = []

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/v1/models":
            return httpx2.Response(200, json={"data": [{"id": m} for m in self.listed]})
        if request.method == "DELETE":
            return httpx2.Response(200, json={"deleted": True})
        if request.method == "GET":
            # Un gufo qui ignore X-Gufo-Job-ID ne connaît pas ce job.
            return httpx2.Response(200, json=self.jobs.pop(0)) if self.jobs \
                else httpx2.Response(404, json={"error": {"code": "job_not_found"}})
        if self.hold is not None:
            await self.hold.wait()
        if json.loads(request.content).get("plan_only"):
            return httpx2.Response(200, text=self.score)
        return self.music or httpx2.Response(200, content=wav(),
                                             headers={"content-type": "audio/wav"})

    def sent(self, path="/v1/audio/music", method="POST"):
        return [r for r in self.requests if r.url.path == path and r.method == method]


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    """La base, deux clés (sk-a, sk-b), le backend, les réglages de
    l'onglet, un faux ffmpeg ; `env.lines` : les lignes de statistiques."""
    monkeypatch.setattr(conversations, "DB_PATH", str(tmp_path / "conversations.db"))
    monkeypatch.setattr(auth, "PROXY_API_KEYS", frozenset({"sk-a", "sk-b"}))
    b = Backend()
    b.backend = fake_backend(monkeypatch, "silentchuck", {"url": "http://10.0.0.9:8009"},
                             b.handler)
    seen = tmp_path / "seen.json"
    faux = tmp_path / "ffmpeg"
    faux.write_text(FAUX_FFMPEG.format(python=sys.executable, seen=str(seen)))
    faux.chmod(0o755)
    b.seen = seen
    for name, value in {"MODEL": MODEL,
                        "FFMPEG": str(faux), "MAX_SECONDS": 180,
                        "TIMEOUT": 900, "QUEUE": 4, "JOBS": {},
                        "_GPU": asyncio.Lock()}.items():
        monkeypatch.setattr(music, name, value)
    b.lines = []
    everywhere(monkeypatch, music.stats, "record", lambda *a: b.lines.append(a))
    return b


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=A.app),
                             base_url="http://testserver")


async def logged(key: str) -> httpx.AsyncClient:
    c = client()
    r = await c.post("/ui/login", json={"key": key})
    assert r.status_code == 200, r.text
    return c


async def scheduled(rounds: int = 50) -> None:
    """Laisse tourner les tâches prêtes de la boucle (aucun délai réel) :
    ce qui pouvait avancer a avancé."""
    for _ in range(rounds):
        await asyncio.sleep(0)


async def settled(owner_client) -> dict:
    """Attend la fin de la génération du compte (un état observable)."""
    while True:
        job = (await owner_client.get("/ui/music/jobs/current")).json()["job"]
        if job and job["state"] not in ("queued", "running"):
            return job
        await asyncio.sleep(0.01)


BODY = {"prompt": "indie pop, warm piano, female vocal", "lyrics": "[Verse]\nla la"}


# ── visibilité ──────────────────────────────────────────────────────────

def test_l_onglet_suit_le_modele_servi_et_la_bibliotheque_du_compte(env, monkeypatch):
    """`music` de /ui/session : {"served": true} quand [music].model est
    listé par son backend ; configuré mais pas servi, {"served": false} si
    le compte a déjà des morceaux (sa bibliothèque reste lisible, rien ne
    se génère), rien sinon ; sans [music].model, rien et tout est fermé."""
    async def state(c, model, listed):
        monkeypatch.setattr(music, "MODEL", model)
        env.listed = listed
        music.catalog.forget()
        session = (await c.get("/ui/session")).json()
        return (session["music"], (await c.get("/ui/music")).status_code,
                (await c.post("/ui/music/jobs", json=BODY)).status_code)

    async def scenario():
        a, b = await logged("sk-a"), await logged("sk-b")
        out = [await state(a, "", ["yue2-3b"]), await state(a, MODEL, ["autre"]),
               await state(a, MODEL, ["yue2-3b"])]
        await settled(a)
        # Le modèle n'est plus servi : a garde l'onglet pour sa bibliothèque,
        # b (sans morceau) ne le voit pas.
        out += [await state(a, MODEL, ["autre"]), await state(b, MODEL, ["autre"])]
        return out

    assert asyncio.run(scenario()) == [
        (None, 404, 404), (None, 200, 404), ({"served": True}, 200, 202),
        ({"served": False}, 200, 404), (None, 200, 404)]


# ── génération ──────────────────────────────────────────────────────────

def test_une_generation_va_au_bout_et_entre_dans_la_bibliotheque(env):
    """POST /ui/music/jobs : 202, la tâche continue sans la requête ; le
    backend reçoit la demande (graine tirée, durée = le plafond
    [music].max_seconds, celle qu'envoie la page ignorée, `Prefer: wait`
    sous le délai),
    le WAV est converti en MP3 par ffmpeg (arguments fixes), le morceau est
    servi au compte sous son seul type, en ligne ou en pièce jointe."""
    async def scenario():
        c = await logged("sk-a")
        r = await c.post("/ui/music/jobs", json={**BODY, "title": "Essai", "duration": 30})
        assert r.status_code == 202, r.text
        assert r.json()["state"] in ("queued", "running")
        job = await settled(c)
        lib = (await c.get("/ui/music")).json()
        audio = await c.get(f"/ui/music/tracks/{job['track']['id']}/audio")
        down = await c.get(f"/ui/music/tracks/{job['track']['id']}/audio?download=1")
        return job, lib, audio, down

    job, lib, audio, down = asyncio.run(scenario())
    assert job["state"] == "done" and job["error"] is None
    track = job["track"]
    assert (track["title"], track["prompt"], track["lyrics"], track["duration"],
            track["seconds"]) == ("Essai", BODY["prompt"], BODY["lyrics"], 180, 0.5)
    assert lib["tracks"] == [track] and lib["used"] == track["size"]
    assert track["score"] == SCORE
    asked = {"model": "yue2-3b", "prompt": BODY["prompt"], "lyrics": BODY["lyrics"],
             "seed": track["seed"]}
    assert isinstance(track["seed"], int)
    assert [json.loads(r.content) for r in env.sent()] == [
        {**asked, "plan_only": True},
        {**asked, "score": SCORE, "score_format": "abc", "duration": 180,
         "response_format": "wav"}]
    assert {r.headers["prefer"] for r in env.sent()} == {"wait=885"}
    args = json.loads(env.seen.read_text())
    assert args[args.index("-f") + 1] == "wav" and args[-3:] == ["-f", "mp3", "out.mp3"]
    assert "-protocol_whitelist" in args and args[args.index("-c:a") + 1] == "libmp3lame"
    assert audio.content.startswith(b"ID3") and audio.headers["content-type"] == "audio/mpeg"
    assert audio.headers["x-content-type-options"] == "nosniff"
    assert audio.headers["content-disposition"].startswith("inline; filename=\"Essai.mp3\"")
    assert down.headers["content-disposition"].startswith("attachment;")
    assert env.lines[-1][3:5] == ("/ui/music/jobs", 200)


def test_la_generation_et_son_annulation_passent_par_le_chemin_regle(env, monkeypatch):
    """[music].path : la génération et l'annulation du job abandonné vont à
    ce chemin ; la disponibilité se lit toujours au catalogue du backend,
    jamais sous ce chemin (il chargerait le modèle derrière llama-swap)."""
    path = "/upstream/yue2-3b/v1/audio/music"
    monkeypatch.setitem(music.config.CONFIG, "music", {"path": path})
    monkeypatch.setattr(music, "BACKEND_PATH", music.backend_path())
    env.music = httpx2.Response(202, json={"id": "audio_abc", "status": "in_progress"})

    async def scenario():
        c = await logged("sk-a")
        assert (await c.post("/ui/music/jobs", json=BODY)).status_code == 202
        return await settled(c)

    assert asyncio.run(scenario())["state"] == "failed"
    assert {(r.method, r.url.path) for r in env.requests} == {
        ("GET", "/v1/models"), ("POST", path), ("DELETE", path + "/audio_abc")}


def test_un_chemin_de_generation_mal_forme_empeche_le_demarrage(monkeypatch):
    """[music].path : vide, la route de gufo ; une adresse complète (la clé
    du backend partirait chez un autre hôte) ou des paramètres, refusés."""
    monkeypatch.setitem(music.config.CONFIG, "music", {"path": ""})
    assert music.backend_path() == "/v1/audio/music"
    for path in ("http://autre/v1/audio/music", "//autre/v1/audio/music",
                 "upstream/x", "/v1/audio/music?a=1", "/v1/audio/music/"):
        monkeypatch.setitem(music.config.CONFIG, "music", {"path": path})
        with pytest.raises(SystemExit):
            music.backend_path()
            pytest.fail(path)


# ── instrumental ────────────────────────────────────────────────────────

def test_sans_un_mot_a_chanter_la_melodie_passe_a_l_instrument(env):
    """Paroles vides, ou des balises seules : le proxy demande d'abord la
    partition, donne la mélodie chantée à l'instrument (le chant ne garde
    que ses accords et des silences de même durée), puis la fait jouer,
    même graine, sans un mot dans les paroles. La bibliothèque garde la
    demande telle que la page l'a faite ; une seule ligne de statistiques."""
    cases = [("", "[Intro]\n\n[Verse]\n\n[Chorus]\n\n[Outro]"), ("[Solo]\n ", "[Solo]")]

    async def scenario():
        c = await logged("sk-a")
        out = []
        for lyrics, _ in cases:
            await c.post("/ui/music/jobs", json={**BODY, "lyrics": lyrics, "seed": 7})
            out.append(await settled(c))
        return out

    jobs = asyncio.run(scenario())
    sent = [json.loads(r.content) for r in env.sent()]
    assert len(sent) == 4 and len(env.lines) == 2
    for (lyrics, planned), job, plan, song in zip(cases, jobs, sent[::2], sent[1::2]):
        assert job["state"] == "done", job
        assert (job["track"]["prompt"], job["track"]["lyrics"]) == (BODY["prompt"], lyrics.strip())
        assert plan["plan_only"] is True and plan["lyrics"] == planned, lyrics
        assert song["prompt"] == plan["prompt"] and BODY["prompt"] in song["prompt"]
        assert "no vocals" in song["prompt"]
        assert (plan["seed"], song["seed"], song["duration"]) == (7, 7, 180)
        assert song["lyrics"] == "[Intro]\n\n[Pre-Chorus]\n\n[Outro]"
        assert song["score_format"] == "abc"
        assert song["score"].splitlines()[8:] == """% intro
V: Vocal
"Bb"z16|z16|
V: Ins
Z|f6f2f2a2c'2d2|
% pre-chorus
V: Vocal
"Gm"z3zz2zz"F/A"z2zz3zz|"Eb"z3z12z|Z|Z|
V: Ins
z3Bb2aa-a2^ff3=dg-|g3z12z|z8f8|_B,16|
% outro
V: Vocal
M:3/4
"Bb"z12|
V: Ins
M:3/4
b12|""".splitlines()


def test_une_partition_illisible_est_un_echec_dit_a_la_page(env):
    """Une partition d'une autre forme (coupée, une voix, des mesures en
    désaccord) n'est pas devinée : la génération échoue, rien n'est joué."""
    cases = [SCORE.rstrip("|\n"), "pas une partition",
             SCORE.replace("V: Ins\nZ|", "V: Ins\n"), SCORE.replace("Z2|", "[ceg]16|Z|"),
             SCORE.replace("d8z8|", "[K:D]d8z8|"), "", SCORE + "% " + "x" * music.MAX_SCORE_CHARS]

    async def scenario():
        c = await logged("sk-a")
        out = []
        for score in cases:
            env.score = score
            await c.post("/ui/music/jobs", json={**BODY, "lyrics": ""})
            out.append(await settled(c))
        return out

    for score, job in zip(cases, asyncio.run(scenario())):
        assert job["state"] == "failed" and "partition" in job["error"], score
    assert all(json.loads(r.content).get("plan_only") for r in env.sent())


def test_une_partition_modifiee_est_jouee_telle_quelle(env):
    """`score` dans la demande : le modèle n'en écrit pas d'autre, la joue
    telle quelle, même sans paroles (elle est déjà instrumentale), et la
    bibliothèque la garde. La génération en cours dit son étape, sans
    porter la partition. Trop longue : refusée."""
    edited = SCORE.strip().replace("Q:1/4=70", "Q:1/4=96")
    env.hold = asyncio.Event()

    async def scenario():
        c = await logged("sk-a")
        out = []
        for body in (BODY, {**BODY, "score": edited}, {**BODY, "lyrics": "", "score": edited}):
            env.hold.clear()
            seen = len(env.sent())
            assert (await c.post("/ui/music/jobs", json=body)).status_code == 202
            while len(env.sent()) == seen:
                await asyncio.sleep(0)
            running = (await c.get("/ui/music/jobs/current")).json()["job"]
            env.hold.set()
            out.append((running, await settled(c)))
        long = await c.post("/ui/music/jobs", json={
            **BODY, "score": "x" * (music.MAX_SCORE_CHARS + 1)})
        return out, long

    out, long = asyncio.run(scenario())
    assert [running["step"] for running, _ in out] == ["plan", "play", "play"]
    assert all("score" not in running["request"] for running, _ in out)
    assert [job["step"] for _, job in out] == [None] * 3
    sent = [json.loads(r.content) for r in env.sent()]
    assert ["plan_only" in f for f in sent] == [True, False, False, False]
    assert [f["score"] for f in sent[2:]] == [edited, edited]
    assert [job["track"]["score"] for _, job in out] == [SCORE, edited, edited]
    assert "no vocals" in sent[3]["prompt"] and sent[3]["lyrics"].startswith("[Intro]")
    assert long.status_code == 400


def test_une_base_d_avant_les_partitions_garde_ses_morceaux(env):
    """La table sans la colonne `score` la reçoit, vide."""
    def old(c):
        c.execute("""CREATE TABLE music_tracks (
            owner TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
            prompt TEXT NOT NULL, lyrics TEXT NOT NULL, duration INTEGER NOT NULL,
            seconds REAL NOT NULL, seed INTEGER NOT NULL, created REAL NOT NULL,
            mp3 BLOB NOT NULL, PRIMARY KEY (owner, id))""")
        c.execute("INSERT INTO music_tracks VALUES ('a', 'x', 'Ancien', 'rock', '', "
                  "180, 2.5, 7, 1.0, x'494433')")
    conversations.run(old)
    assert [(t["title"], t["score"], t["size"]) for t in library.list_all("a")] == [
        ("Ancien", "", 3)]


def test_un_morceau_se_lit_par_parties(env, monkeypatch):
    """`Range` : une plage → 206 et ses octets, hors du morceau → 416 ;
    une autre forme, ou aucune → le morceau entier."""
    async def scenario():
        c = await logged("sk-a")
        url = "/ui/music/tracks/abc/audio"
        whole = await c.get(url)
        return whole, [(h, await c.get(url, headers={"range": h})) for h in cases]

    cases = {"bytes=0-": (0, 1000), "bytes=3-9": (3, 10), "bytes=5-99999": (5, 1000),
             "bytes=-4": (996, 1000), "bytes=-99999": (0, 1000),
             "bytes=99999-": 416, "bytes=-0": 416,
             "bytes=9-3": 200, "bytes=0-1,4-5": 200, "bytes=-": 200, "lignes=1-2": 200}
    # Aucune partie n'y a de double.
    mp3 = b"ID3" + b"".join(b"%d," % n for n in range(400))[:997]
    monkeypatch.setattr(library, "audio", lambda owner, tid: ("t", mp3))

    whole, got = asyncio.run(scenario())
    assert (whole.status_code, whole.content) == (200, mp3)
    assert whole.headers["accept-ranges"] == "bytes"
    for header, r in got:
        want = cases[header]
        if isinstance(want, int):
            assert r.status_code == want, header
            assert want == 416 or r.content == mp3, header
            continue
        start, end = want
        assert (r.status_code, r.content) == (206, mp3[start:end]), header
        assert r.headers["content-range"] == f"bytes {start}-{end - 1}/1000", header
        assert r.headers["content-type"] == "audio/mpeg", header


def test_l_avancement_se_lit_sur_le_job_dont_le_post_est_ouvert(env, monkeypatch):
    """Le proxy choisit l'identifiant du job et lit son état pendant que le
    POST attend : l'étape et son pourcentage, qui ne recule pas d'une phase
    à l'autre d'une même étape ; une phase inconnue ne change rien. Un
    backend qui ne connaît pas le job (404) n'est plus interrogé après
    trois fois, et le morceau arrive."""
    monkeypatch.setattr(music, "FOLLOW_EVERY", 0.001)
    states = [("queued", 0, 0, None), ("semantic", 0, 0, ("play", None)),
              ("acoustic", 64, 40, ("render", 40)), ("decode", 10, 5, ("render", 40)),
              ("autre", 10, 90, ("render", 40)), ("decode", 10, 99, ("render", 99))]
    seen = []
    real = music.Job.at

    def at(job, *args):
        real(job, *args)
        seen.append((job.view()["step"], job.view()["progress"]))

    monkeypatch.setattr(music.Job, "at", at)

    async def scenario():
        c = await logged("sk-a")
        env.hold = asyncio.Event()
        env.jobs = [{"status": "in_progress", "progress": percent,
                     "gufo": {"phase": phase, "total": total}}
                    for phase, total, percent, _ in states]
        await c.post("/ui/music/jobs", json={**BODY, "score": SCORE})
        gets = lambda: [r for r in env.requests if r.method == "GET"  # noqa: E731
                        and r.url.path != "/v1/models"]
        while len(gets()) < len(states) + 3:
            await asyncio.sleep(0.001)
        # Le suivi s'arrête de lui-même, le POST encore ouvert.
        while any(t.get_coro().__name__ == "_follow" for t in asyncio.all_tasks()):
            await asyncio.sleep(0)
        env.hold.set()
        return gets(), await settled(c)

    gets, job = asyncio.run(scenario())
    digits = env.sent()[0].headers["x-gufo-job-id"]
    assert len(digits) == 24 and set(digits) <= set("0123456789abcdef")
    assert {r.url.path for r in gets} == {f"/v1/audio/music/audio_{digits}"}
    assert len(gets) == len(states) + 3
    assert seen == [("play", None)] + [want for *_, want in states[1:4]] + [("render", 99)]
    assert (job["state"], job["step"], job["progress"]) == ("done", None, None)


STATE = {"status": "in_progress", "progress": 40,
         "gufo": {"phase": "acoustic", "total": 64}}


def traced(env) -> list:
    """Les requêtes du job, dans l'ordre, « POST fini » compris ; le DELETE
    laisse tourner la boucle avant de répondre."""
    order = []
    real = env.handler

    async def handler(request):
        if request.url.path != "/v1/models":
            order.append(request.method)
        if request.method == "POST":
            try:
                return await real(request)
            finally:
                order.append("POST fini")
        if request.method == "DELETE":
            for _ in range(50):
                await asyncio.sleep(0)
            order.append("DELETE fini")
        return await real(request)

    env.backend.client = httpx2.AsyncClient(base_url=env.backend.url,
                                            transport=httpx2.MockTransport(handler))
    return order


@pytest.mark.parametrize("score", ["", SCORE], ids=["partition", "morceau"])
def test_annuler_annule_le_job_avant_de_lacher_le_post(env, monkeypatch, score):
    """Le DELETE part pendant que le POST est encore ouvert, et le suivi
    s'arrête avant lui : après, un llama-swap aurait pu changer de modèle et
    le rechargerait. Une seconde annulation ne coupe pas la première."""
    monkeypatch.setattr(music, "FOLLOW_EVERY", 0)
    order = traced(env)
    env.hold = asyncio.Event()
    env.jobs = [STATE] * 10_000

    async def scenario():
        c = await logged("sk-a")
        await c.post("/ui/music/jobs", json={**BODY, "score": score})
        while len(order) < (3 if score else 1):
            await asyncio.sleep(0)
        await c.delete("/ui/music/jobs/current")
        while "DELETE" not in order:
            await asyncio.sleep(0)
        assert "DELETE fini" not in order
        await c.delete("/ui/music/jobs/current")
        return await settled(c)

    assert asyncio.run(scenario())["state"] == "cancelled"
    digits = env.sent()[0].headers["x-gufo-job-id"]
    assert len(env.sent(f"/v1/audio/music/audio_{digits}", "DELETE")) == 1
    assert order[order.index("DELETE"):] == ["DELETE", "DELETE fini", "POST fini"]
    assert ("GET" in order) == bool(score)


def test_le_suivi_finit_avec_le_post(env, monkeypatch):
    """Aucune lecture du job après son POST, même si le backend y
    répondrait encore."""
    monkeypatch.setattr(music, "FOLLOW_EVERY", 0)
    order = traced(env)
    env.hold = asyncio.Event()
    env.jobs = [STATE] * 10_000

    async def scenario():
        c = await logged("sk-a")
        await c.post("/ui/music/jobs", json={**BODY, "score": SCORE})
        while order.count("GET") < 3:
            await asyncio.sleep(0)
        env.hold.set()
        return await settled(c)

    assert asyncio.run(scenario())["state"] == "done"
    assert order[0] == "POST" and order[-1] == "POST fini"


def test_un_backend_a_quotas_n_est_pas_suivi(env, monkeypatch):
    """Chaque lecture du job y compterait comme une requête."""
    quota_limited(monkeypatch, env.backend, accepted=1)
    followed = []
    monkeypatch.setattr(music, "_follow", lambda *a: followed.append(a))

    async def scenario():
        c = await logged("sk-a")
        await c.post("/ui/music/jobs", json={**BODY, "score": SCORE})
        return await settled(c)

    assert asyncio.run(scenario())["state"] == "done"
    assert followed == []


LONG_TITLE = ("Une chanson pop rock sur un serveur qui ronronne la nuit pendant qu'il "
             "fait tourner des modèles de langage")


def test_un_style_long_part_tel_quel_et_seul_le_corps_est_borne(env, monkeypatch):
    """Le style n'a pas de borne à lui : 5 000 caractères partent tels
    quels au backend et sont gardés ; seul le corps de la demande est borné
    (music_routes.MAX_BODY, 413), sans rien envoyer au backend."""
    style = ("indie pop, warm piano, female vocal, " * 140)[:5000].strip() + " fin"

    async def scenario():
        c = await logged("sk-a")
        r = await c.post("/ui/music/jobs", json={**BODY, "prompt": style})
        job = await settled(c)
        monkeypatch.setattr(music_routes, "MAX_BODY", 1000)
        big = await c.post("/ui/music/jobs", json={**BODY, "prompt": "x" * 2000})
        return r, job, big

    r, job, big = asyncio.run(scenario())
    assert r.status_code == 202 and len(style) > 5000
    assert json.loads(env.sent()[0].content)["prompt"] == style
    assert job["track"]["prompt"] == style
    assert big.status_code == 413 and len(env.sent()) == 2


def test_un_titre_long_est_coupe_au_mot_et_la_generation_part(env):
    """Un titre (sa première ligne : plus de 100 caractères) dépasse la borne
    de la bibliothèque : le proxy le coupe au mot, avec une ellipse, au lieu
    de refuser ; sans titre, le style sert de titre."""
    assert len(LONG_TITLE) > library.MAX_TITLE + 20

    async def scenario():
        c = await logged("sk-a")
        r = await c.post("/ui/music/jobs", json={**BODY, "title": LONG_TITLE + "\nsuite"})
        first = await settled(c)
        await c.post("/ui/music/jobs", json=BODY)
        return r, first, await settled(c)

    r, first, second = asyncio.run(scenario())
    assert r.status_code == 202, r.text
    title = first["track"]["title"]
    assert len(title) <= library.MAX_TITLE and title.endswith("…"), title
    assert LONG_TITLE.startswith(title[:-1]) and LONG_TITLE[len(title) - 1] == " ", title
    assert second["track"]["title"] == BODY["prompt"]


def test_une_generation_a_la_fois_par_compte_et_une_file_bornee(env, monkeypatch):
    """Un compte ne lance pas une seconde génération tant que la sienne
    court (409) ; les générations passent au backend l'une après l'autre ;
    l'annulation arrête la sienne, et la suivante passe."""
    env.hold = asyncio.Event()
    monkeypatch.setattr(music, "QUEUE", 2)

    async def scenario():
        a, b = await logged("sk-a"), await logged("sk-b")
        assert (await a.post("/ui/music/jobs", json=BODY)).status_code == 202
        while len(env.sent()) < 1:
            await asyncio.sleep(0.01)
        again = await a.post("/ui/music/jobs", json=BODY)
        assert (await b.post("/ui/music/jobs", json=BODY)).status_code == 202
        b_job = (await b.get("/ui/music/jobs/current")).json()["job"]
        # Une seule requête au backend tant que la première court, même
        # quand tout ce qui pouvait avancer a avancé.
        await scheduled()
        in_flight = len(env.sent())
        cancelled = await a.delete("/ui/music/jobs/current")
        a_job = await settled(a)
        env.hold.set()
        b_done = await settled(b)
        none = await a.delete("/ui/music/jobs/current")
        return again, b_job, in_flight, cancelled, a_job, b_done, none

    again, b_job, in_flight, cancelled, a_job, b_done, none = asyncio.run(scenario())
    assert again.status_code == 409 and "déjà en cours" in again.json()["error"]["message"]
    assert b_job["state"] == "queued"
    assert in_flight == 1
    assert cancelled.json() == {"id": a_job["id"], "cancelled": True}
    assert a_job["state"] == "cancelled"
    assert b_done["state"] == "done" and len(env.sent()) == 3
    assert none.status_code == 404


def test_la_file_pleine_refuse_un_autre_compte(env, monkeypatch):
    env.hold = asyncio.Event()
    monkeypatch.setattr(music, "QUEUE", 1)

    async def scenario():
        a, b = await logged("sk-a"), await logged("sk-b")
        assert (await a.post("/ui/music/jobs", json=BODY)).status_code == 202
        full = await b.post("/ui/music/jobs", json=BODY)
        env.hold.set()
        await settled(a)
        return full

    full = asyncio.run(scenario())
    assert full.status_code == 429 and "en file" in full.json()["error"]["message"]


def test_les_erreurs_du_backend_deviennent_une_raison_lisible(env):
    """Chaque réponse du backend → l'état de la génération, sa raison
    (le champ refusé nommé), et rien dans la bibliothèque. Un 202 (délai
    écoulé chez le backend) annule son job."""
    cases = [
        (httpx2.Response(400, json={"error": {"param": "lyrics",
                                              "code": "unsupported_parameter"}}),
         "champ « lyrics »"),
        (httpx2.Response(404, json={"error": {"code": "model_not_found"}}), "n'est pas servi"),
        (httpx2.Response(429, json={"error": {"code": "queue_full"}}), "occupé"),
        (httpx2.Response(500, text="boom"), "HTTP 500"),
        (httpx2.Response(409, json={"error": {"code": "job_cancelled"}}), "annulée par le backend"),
        (httpx2.Response(202, json={"id": "audio_abc", "status": "in_progress"}),
         "annulation demandée"),
        (httpx2.Response(200, content=b"<html>pas un wav</html>"), "audio lisible"),
    ]

    async def scenario():
        c = await logged("sk-a")
        out = []
        for reply, _ in cases:
            env.music = reply
            assert (await c.post("/ui/music/jobs", json=BODY)).status_code == 202
            out.append(await settled(c))
        return out, (await c.get("/ui/music")).json()["tracks"]

    jobs, tracks = asyncio.run(scenario())
    for (reply, words), job in zip(cases, jobs):
        assert (job["state"], words in job["error"]) == ("failed", True), (reply.status_code, job)
    assert tracks == []
    deleted = env.sent("/v1/audio/music/audio_abc", "DELETE")
    # `model` dans le corps : un relais peut router sur lui.
    assert [json.loads(r.content) for r in deleted] == [{"model": "yue2-3b"}]


def test_le_wav_trop_gros_est_coupe_et_refuse(env, monkeypatch):
    """[music].max_wav_bytes : le WAV n'est pas lu au-delà, la génération
    échoue sans rien garder."""
    monkeypatch.setattr(music, "MAX_WAV_BYTES", 1000)

    async def scenario():
        c = await logged("sk-a")
        await c.post("/ui/music/jobs", json=BODY)
        return await settled(c), (await c.get("/ui/music")).json()["tracks"]

    job, tracks = asyncio.run(scenario())
    assert job["state"] == "failed" and "trop long" in job["error"] and tracks == []


def test_un_refus_du_quota_ecrit_aussi_sa_ligne_de_statistiques(env, monkeypatch):
    """Backend à quotas épuisé : la génération échoue (429) et écrit sa
    ligne, sans rien demander au backend."""
    quota_limited(monkeypatch, env.backend, accepted=0)

    async def scenario():
        c = await logged("sk-a")
        await c.post("/ui/music/jobs", json=BODY)
        return await settled(c)

    job = asyncio.run(scenario())
    assert job["state"] == "failed" and "limite de débit" in job["error"]
    assert [line[3:5] for line in env.lines] == [("/ui/music/jobs", 429)]
    assert env.sent() == []


def test_la_ligne_de_statistiques_dit_le_statut_reellement_rendu(env, monkeypatch):
    """Un 200 du backend qui n'aboutit pas (WAV trop gros : 413, pas un
    WAV : 502) s'écrit sous le statut rendu, pas sous 200 ; un backend
    injoignable, 503 sans quotas (comme les autres outils), et l'erreur de
    la génération porte le même ; une annulation pendant la requête, 499."""
    async def scenario():
        c = await logged("sk-a")
        out = []
        monkeypatch.setattr(music, "MAX_WAV_BYTES", 1000)
        await c.post("/ui/music/jobs", json=BODY)
        out.append(await settled(c))
        monkeypatch.setattr(music, "MAX_WAV_BYTES", 200_000_000)
        env.music = httpx2.Response(200, content=b"<html>pas un wav</html>")
        await c.post("/ui/music/jobs", json=BODY)
        out.append(await settled(c))
        env.music = None
        env.hold = asyncio.Event()
        await c.post("/ui/music/jobs", json=BODY)
        while len(env.sent()) < 5:
            await asyncio.sleep(0)
        await c.delete("/ui/music/jobs/current")
        out.append(await settled(c))
        return out

    jobs = asyncio.run(scenario())
    assert [j["state"] for j in jobs] == ["failed", "failed", "cancelled"]
    assert [line[4] for line in env.lines] == [413, 502, 499]


def test_un_backend_injoignable_s_ecrit_et_se_dit_503_sans_quotas(env, monkeypatch):
    async def handler(request):
        if request.url.path == "/v1/models":
            return httpx2.Response(200, json={"data": [{"id": "yue2-3b"}]})
        raise httpx2.ConnectError("refusé", request=request)

    env.backend.client = httpx2.AsyncClient(base_url=env.backend.url,
                                            transport=httpx2.MockTransport(handler))
    seen = []
    real = music.compose

    async def compose(*args):
        try:
            return await real(*args)
        except music.MusicError as exc:
            seen.append(exc.status)
            raise

    monkeypatch.setattr(music, "compose", compose)

    async def scenario():
        c = await logged("sk-a")
        await c.post("/ui/music/jobs", json=BODY)
        return await settled(c)

    job = asyncio.run(scenario())
    assert job["state"] == "failed" and "injoignable" in job["error"]
    assert seen == [503] and [line[4] for line in env.lines] == [503]


def test_le_backend_qui_ne_repond_pas_dans_le_delai(env, monkeypatch):
    async def handler(request):
        if request.url.path == "/v1/models":
            return httpx2.Response(200, json={"data": [{"id": "yue2-3b"}]})
        raise httpx2.ReadTimeout("lent", request=request)

    env.backend.client = httpx2.AsyncClient(base_url=env.backend.url,
                                            transport=httpx2.MockTransport(handler))

    async def scenario():
        c = await logged("sk-a")
        await c.post("/ui/music/jobs", json=BODY)
        return await settled(c)

    job = asyncio.run(scenario())
    # Le temps réellement écoulé, pas le délai réglé.
    assert job["state"] == "failed" and "n'a pas répondu en 0 s" in job["error"]


def test_refus_avant_de_demander_au_backend(env, monkeypatch):
    """Demande invalide (un nombre non fini compris : Infinity, NaN, 1e400
    sont du JSON pour Python), ffmpeg absent, corps non JSON : refusés à la
    requête, sans rien envoyer au backend."""
    async def scenario():
        c = await logged("sk-a")
        out = []
        for body in [{"lyrics": "x"}, {**BODY, "seed": 2**31}, {**BODY, "seed": -1},
                     [1]]:
            out.append(("demande", body, (await c.post("/ui/music/jobs", json=body)).status_code))
        for raw in ['{"prompt": "x", "seed": Infinity}', '{"prompt": "x", "seed": NaN}',
                    '{"prompt": "x", "seed": 1e400}']:
            r = await c.post("/ui/music/jobs", content=raw,
                             headers={"content-type": "application/json"})
            out.append(("non fini", raw, r.status_code))
        out.append(("non JSON", None, (await c.post(
            "/ui/music/jobs", content=b"{}", headers={"content-type": "text/plain"})).status_code))
        monkeypatch.setattr(music, "FFMPEG", "")
        out.append(("ffmpeg", None, (await c.post("/ui/music/jobs", json=BODY)).status_code))
        return out

    got = asyncio.run(scenario())
    assert [s for *_, s in got] == [400] * 7 + [415, 503], got
    assert env.sent() == []


def test_la_bibliotheque_pleine_refuse_la_generation(env, monkeypatch):
    async def scenario():
        c = await logged("sk-a")
        await c.post("/ui/music/jobs", json=BODY)
        first = await settled(c)
        monkeypatch.setattr(library, "MAX_LIBRARY_BYTES", first["track"]["size"])
        return first, await c.post("/ui/music/jobs", json=BODY)

    first, full = asyncio.run(scenario())
    assert first["state"] == "done"
    assert full.status_code == 413 and "pleine" in full.json()["error"]["message"]
    assert len(env.sent()) == 2


def test_la_bibliotheque_remplie_pendant_la_generation_refuse_l_enregistrement(env, monkeypatch):
    """La place, vérifiée au lancement, l'est encore à l'enregistrement :
    remplie entre-temps, le morceau n'est pas gardé et la raison est dite."""
    env.hold = asyncio.Event()

    async def scenario():
        c = await logged("sk-a")
        assert (await c.post("/ui/music/jobs", json=BODY)).status_code == 202
        while not env.sent():
            await asyncio.sleep(0)
        monkeypatch.setattr(library, "MAX_LIBRARY_BYTES", 10)
        env.hold.set()
        return await settled(c), (await c.get("/ui/music")).json()["tracks"]

    job, tracks = asyncio.run(scenario())
    assert job["state"] == "failed" and "bibliothèque pleine" in job["error"] and tracks == []


def test_une_annulation_pendant_l_enregistrement_garde_le_morceau_et_le_dit(env, monkeypatch):
    """L'enregistrement lancé va au bout : annulée à ce moment, la
    génération dit « terminé », et le morceau est dans la bibliothèque."""
    entered, release = threading.Event(), threading.Event()
    real = library.add

    def slow_add(*args):
        entered.set()
        release.wait(5)
        return real(*args)

    monkeypatch.setattr(library, "add", slow_add)

    async def scenario():
        c = await logged("sk-a")
        await c.post("/ui/music/jobs", json=BODY)
        while not entered.is_set():
            await asyncio.sleep(0)
        cancelled = await c.delete("/ui/music/jobs/current")
        release.set()
        return cancelled, await settled(c), (await c.get("/ui/music")).json()["tracks"]

    cancelled, job, tracks = asyncio.run(scenario())
    assert cancelled.status_code == 200
    assert job["state"] == "done" and [t["id"] for t in tracks] == [job["track"]["id"]]


def test_un_autre_compte_n_annule_pas_la_generation_d_un_compte(env):
    env.hold = asyncio.Event()

    async def scenario():
        a, b = await logged("sk-a"), await logged("sk-b")
        assert (await a.post("/ui/music/jobs", json=BODY)).status_code == 202
        while not env.sent():
            await asyncio.sleep(0)
        refused = await b.delete("/ui/music/jobs/current")
        env.hold.set()
        return refused, await settled(a)

    refused, job = asyncio.run(scenario())
    assert refused.status_code == 404 and job["state"] == "done"


def test_un_compte_ne_voit_ni_n_ecoute_ni_ne_supprime_les_morceaux_d_un_autre(env):
    async def scenario():
        a, b = await logged("sk-a"), await logged("sk-b")
        await a.post("/ui/music/jobs", json=BODY)
        tid = (await settled(a))["track"]["id"]
        seen = (await b.get("/ui/music")).json()
        heard = await b.get(f"/ui/music/tracks/{tid}/audio")
        gone = (await b.delete(f"/ui/music/tracks/{tid}")).json()
        job = (await b.get("/ui/music/jobs/current")).json()
        still = (await a.get("/ui/music")).json()["tracks"]
        mine = (await a.delete(f"/ui/music/tracks/{tid}")).json()
        return tid, seen, heard, gone, job, still, mine, (await a.get("/ui/music")).json()

    tid, seen, heard, gone, job, still, mine, after = asyncio.run(scenario())
    assert seen["tracks"] == [] and seen["used"] == 0 and seen["job"] is None
    assert heard.status_code == 404 and gone == {"id": tid, "deleted": False}
    assert job == {"job": None}
    assert [t["id"] for t in still] == [tid]
    assert mine == {"id": tid, "deleted": True} and after["tracks"] == []


# ── conversion réelle ───────────────────────────────────────────────────

@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg absent")
def test_le_vrai_ffmpeg_rend_un_mp3_et_la_duree_se_lit_dans_le_wav(monkeypatch):
    monkeypatch.setattr(music, "FFMPEG", shutil.which("ffmpeg"))
    mp3 = asyncio.run(music.to_mp3(wav(1.0, 16000)))
    assert library.conversations.files.sniff_audio(mp3) == "audio/mpeg"
    assert music.seconds_of(wav(2.0)) == 2.0 and music.seconds_of(b"pas un wav") == 0.0
    with pytest.raises(music.MusicError, match="MP3"):
        asyncio.run(music.to_mp3(b"RIFF\x00\x00\x00\x00WAVEnimporte quoi"))
