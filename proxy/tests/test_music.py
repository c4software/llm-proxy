"""L'onglet Musique (ui/music.py, ui/music_routes.py, storage/music.py)
contre un FAUX backend — httpx2.MockTransport, aucun réseau : son
catalogue, sa route `/v1/audio/music` et son chat pour les aides. Les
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
from llm_proxy.ui import music

MODEL = "silentchuck/yue2-3b"


def wav(seconds: float = 0.5, rate: int = 8000) -> bytes:
    """Un vrai WAV PCM 16 bits mono, de silence."""
    data = bytes(int(seconds * rate) * 2)
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", len(data)) + data)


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
    pour un WAV ; `hold` : un Event qui retient la réponse), celle du chat
    (`chat` : le texte rendu, ou une httpx2.Response), et les requêtes
    reçues."""

    def __init__(self):
        self.listed = ["yue2-3b", "chat"]
        self.music = None
        self.chat = "[Verse]\nla la"
        self.hold = None
        self.requests = []

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/v1/models":
            return httpx2.Response(200, json={"data": [{"id": m} for m in self.listed]})
        if path == "/v1/chat/completions":
            if isinstance(self.chat, httpx2.Response):
                return self.chat
            return httpx2.Response(200, json={
                "choices": [{"message": {"content": self.chat}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
        if request.method == "DELETE":
            return httpx2.Response(200, json={"deleted": True})
        if self.hold is not None:
            await self.hold.wait()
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
    for name, value in {"MODEL": MODEL, "ASSIST_MODEL": "silentchuck/chat",
                        "FFMPEG": str(faux), "MAX_SECONDS": 180, "SECONDS": 90,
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


BODY = {"prompt": "indie pop, warm piano, female vocal", "lyrics": "[Verse]\nla la",
        "duration": 30}


# ── visibilité ──────────────────────────────────────────────────────────

def test_l_onglet_n_apparait_que_si_le_modele_est_configure_et_servi(env, monkeypatch):
    """`music` de /ui/session : vrai seulement si [music].model est listé
    par son backend. Sans [music].model, tout est fermé ; non listé, la
    bibliothèque reste lisible mais rien ne se génère."""
    async def scenario():
        c = await logged("sk-a")
        out = []
        for model, listed in [("", ["yue2-3b"]), (MODEL, ["chat"]), (MODEL, ["yue2-3b"])]:
            monkeypatch.setattr(music, "MODEL", model)
            env.listed = listed
            music.catalog.forget()
            session = (await c.get("/ui/session")).json()
            out.append((session["music"], (await c.get("/ui/music")).status_code,
                        (await c.post("/ui/music/jobs", json=BODY)).status_code))
            await settled(c) if out[-1][2] == 202 else None
        return out

    assert asyncio.run(scenario()) == [(False, 404, 404), (False, 200, 404), (True, 200, 202)]


# ── génération ──────────────────────────────────────────────────────────

def test_une_generation_va_au_bout_et_entre_dans_la_bibliotheque(env):
    """POST /ui/music/jobs : 202, la tâche continue sans la requête ; le
    backend reçoit la demande (graine tirée, `Prefer: wait` sous le délai),
    le WAV est converti en MP3 par ffmpeg (arguments fixes), le morceau est
    servi au compte sous son seul type, en ligne ou en pièce jointe."""
    async def scenario():
        c = await logged("sk-a")
        r = await c.post("/ui/music/jobs", json={**BODY, "idea": "Essai"})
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
            track["seconds"]) == ("Essai", BODY["prompt"], BODY["lyrics"], 30, 0.5)
    assert lib["tracks"] == [track] and lib["used"] == track["size"]
    sent = env.sent()[0]
    fields = json.loads(sent.content)
    assert {k: v for k, v in fields.items() if k != "seed"} == {
        "model": "yue2-3b", "prompt": BODY["prompt"], "lyrics": BODY["lyrics"],
        "duration": 30, "response_format": "wav"}
    assert isinstance(fields["seed"], int) and fields["seed"] == track["seed"]
    assert sent.headers["prefer"] == "wait=885"
    args = json.loads(env.seen.read_text())
    assert args[args.index("-f") + 1] == "wav" and args[-3:] == ["-f", "mp3", "out.mp3"]
    assert "-protocol_whitelist" in args and args[args.index("-c:a") + 1] == "libmp3lame"
    assert audio.content.startswith(b"ID3") and audio.headers["content-type"] == "audio/mpeg"
    assert audio.headers["x-content-type-options"] == "nosniff"
    assert audio.headers["content-disposition"].startswith("inline; filename=\"Essai.mp3\"")
    assert down.headers["content-disposition"].startswith("attachment;")
    assert env.lines[-1][3:5] == ("/ui/music/jobs", 200)


LONG_IDEA = ("Une chanson pop rock sur un serveur qui ronronne la nuit pendant qu'il "
             "fait tourner des modèles de langage")


def test_une_idee_longue_donne_un_titre_coupe_au_mot_et_la_generation_part(env):
    """La première ligne de l'idée (plus de 100 caractères) dépasse la borne du
    titre : le proxy la coupe au mot, avec une ellipse, au lieu de refuser ;
    sans idée, le style sert de titre."""
    assert len(LONG_IDEA) > library.MAX_TITLE + 20

    async def scenario():
        c = await logged("sk-a")
        r = await c.post("/ui/music/jobs", json={**BODY, "idea": LONG_IDEA + "\nsuite"})
        first = await settled(c)
        await c.post("/ui/music/jobs", json=BODY)
        return r, first, await settled(c)

    r, first, second = asyncio.run(scenario())
    assert r.status_code == 202, r.text
    title = first["track"]["title"]
    assert len(title) <= library.MAX_TITLE and title.endswith("…"), title
    assert LONG_IDEA.startswith(title[:-1]) and LONG_IDEA[len(title) - 1] == " ", title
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
    assert b_done["state"] == "done" and len(env.sent()) == 2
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
    # `model` dans le corps : llama-swap route sur lui.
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
    """Backend à quotas épuisé : la génération et l'aide échouent (429) et
    chacune écrit sa ligne, sans rien demander au backend."""
    quota_limited(monkeypatch, env.backend, accepted=0)

    async def scenario():
        c = await logged("sk-a")
        await c.post("/ui/music/jobs", json=BODY)
        job = await settled(c)
        helped = await c.post("/ui/music/assist/style", json={"idea": "x"})
        return job, helped

    job, helped = asyncio.run(scenario())
    assert job["state"] == "failed" and "limite de débit" in job["error"]
    assert helped.status_code == 429
    assert [line[3:5] for line in env.lines] == [("/ui/music/jobs", 429),
                                                 ("/ui/music/assist", 429)]
    assert env.sent() == [] and env.sent("/v1/chat/completions") == []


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
    requête, sans rien envoyer au backend ; de même pour les aides."""
    async def scenario():
        c = await logged("sk-a")
        out = []
        for body in [{"lyrics": "x"}, {**BODY, "duration": 181}, {**BODY, "seed": -1},
                     {**BODY, "prompt": "x" * 1001}, [1]]:
            out.append(("demande", body, (await c.post("/ui/music/jobs", json=body)).status_code))
        # Les aides ne lisent que `duration` parmi les nombres.
        for path, raw in [("/ui/music/jobs", '{"prompt": "x", "duration": Infinity}'),
                          ("/ui/music/jobs", '{"prompt": "x", "seed": NaN}'),
                          ("/ui/music/jobs", '{"prompt": "x", "duration": 1e400}'),
                          ("/ui/music/assist/lyrics", '{"idea": "x", "duration": Infinity}'),
                          ("/ui/music/assist/style", '{"idea": "x", "duration": 1e400}')]:
            r = await c.post(path, content=raw, headers={"content-type": "application/json"})
            out.append(("non fini", (path, raw), r.status_code))
        out.append(("non JSON", None, (await c.post(
            "/ui/music/jobs", content=b"{}", headers={"content-type": "text/plain"})).status_code))
        monkeypatch.setattr(music, "FFMPEG", "")
        out.append(("ffmpeg", None, (await c.post("/ui/music/jobs", json=BODY)).status_code))
        return out

    got = asyncio.run(scenario())
    assert [s for *_, s in got] == [400] * 10 + [415, 503], got
    assert env.sent() == [] and env.sent("/v1/chat/completions") == []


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
    assert len(env.sent()) == 1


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


# ── aides ───────────────────────────────────────────────────────────────

def test_les_aides_demandent_au_modele_de_chat_paroles_et_style(env, monkeypatch):
    """« Écrire les paroles » et « Proposer un style » : la consigne part au
    modèle des aides avec l'idée, la réponse revient nettoyée (sans bloc de
    code). Sans modèle d'aide, sans idée, ou aide inconnue : refusé."""
    async def scenario():
        c = await logged("sk-a")
        out = {}
        env.chat = "```\n[Verse]\nUn serveur qui ronronne\n```"
        out["lyrics"] = await c.post("/ui/music/assist/lyrics",
                                     json={"idea": "un serveur la nuit", "duration": 60})
        env.chat = '"french pop rock, male vocal, 120 BPM"'
        out["style"] = await c.post("/ui/music/assist/style",
                                    json={"idea": "un serveur la nuit", "lyrics": "[Verse]\nla"})
        out["vide"] = await c.post("/ui/music/assist/lyrics", json={"idea": " "})
        out["inconnue"] = await c.post("/ui/music/assist/title", json={"idea": "x"})
        monkeypatch.setattr(music, "ASSIST_MODEL", "")
        monkeypatch.setattr(music, "UI_CHAT_MODEL", "")
        out["sans modèle"] = await c.post("/ui/music/assist/lyrics", json={"idea": "x"})
        out["limits"] = (await c.get("/ui/music")).json()["limits"]["assist"]
        return out

    out = asyncio.run(scenario())
    assert out["lyrics"].json() == {"text": "[Verse]\nUn serveur qui ronronne"}
    assert out["style"].json() == {"text": "french pop rock, male vocal, 120 BPM"}
    asks = [json.loads(r.content) for r in env.sent("/v1/chat/completions")]
    assert [a["model"] for a in asks] == ["chat", "chat"]
    lyrics_ask, style_ask = (a["messages"][0]["content"] for a in asks)
    assert "un serveur la nuit" in lyrics_ask and "60 seconds" in lyrics_ask
    assert "[Verse]\nla" in style_ask
    assert [out[k].status_code for k in ("vide", "inconnue", "sans modèle")] == [400, 404, 503]
    assert out["limits"] is False


def test_les_erreurs_du_modele_de_chat_des_aides(env):
    """Le modèle des aides refuse ou échoue : 429 s'il est occupé, 502
    sinon ; une réponse vide aussi."""
    cases = [(httpx2.Response(429, json={"error": {"message": "busy"}}), 429),
             (httpx2.Response(500, text="boom"), 502),
             (httpx2.Response(200, json={"choices": [{"message": {"content": "  "}}]}), 502)]

    async def scenario():
        c = await logged("sk-a")
        out = []
        for reply, _ in cases:
            env.chat = reply
            out.append((await c.post("/ui/music/assist/lyrics", json={"idea": "x"})).status_code)
        return out

    got = asyncio.run(scenario())
    assert got == [code for _, code in cases], got


# ── conversion réelle ───────────────────────────────────────────────────

@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg absent")
def test_le_vrai_ffmpeg_rend_un_mp3_et_la_duree_se_lit_dans_le_wav(monkeypatch):
    monkeypatch.setattr(music, "FFMPEG", shutil.which("ffmpeg"))
    mp3 = asyncio.run(music.to_mp3(wav(1.0, 16000)))
    assert library.conversations.files.sniff_audio(mp3) == "audio/mpeg"
    assert music.seconds_of(wav(2.0)) == 2.0 and music.seconds_of(b"pas un wav") == 0.0
    with pytest.raises(music.MusicError, match="MP3"):
        asyncio.run(music.to_mp3(b"RIFF\x00\x00\x00\x00WAVEnimporte quoi"))
