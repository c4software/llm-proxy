"""Les courses du chat de la page (ui/run_routes.py) : une réponse de
/ui/chat/completions qui va au bout sans la connexion qui l'a demandée,
où la page se rebranche, qu'elle arrête, et que le proxy range quand
elle finit sans lecteur. Par l'application entière (fixture `ui`) ; la
déconnexion du navigateur passe par un pilote ASGI (`drive`), le client
de test de Starlette ne sachant pas raccrocher en plein flux."""

import asyncio
import json

import pytest

from fakes import ANSWER_TURN, KEY, FakeUpstream, chunk, everywhere, login, stream
from llm_proxy import app as A
from llm_proxy.storage import conversations, stats
from llm_proxy.ui import dashboard, run_routes

RID = "course-0123456789abcdef"
BODY = {"model": "essai/qwen", "stream": True,
        "messages": [{"role": "user", "content": "Bonjour"}]}
# Cinq morceaux de texte, puis la fin : six événements et [DONE].
WORDS = ["Un ", "deux ", "trois ", "quatre ", "cinq."]
ANSWER = stream(*[chunk({"content": w}) for w in WORDS], *ANSWER_TURN)


class Held(FakeUpstream):
    """Un backend qui rend son premier événement, puis attend `release`
    avant le reste : la réponse est en cours tant qu'il ne l'a pas reçu."""

    def __init__(self, body: bytes):
        super().__init__(body)
        self.release = asyncio.Event()

    async def aiter_raw(self):
        head, _, rest = self.body.partition(b"\n\n")
        yield head + b"\n\n"
        await self.release.wait()
        for i in range(0, len(rest), 64):
            yield rest[i:i + 64]


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(conversations, "DB_PATH", str(tmp_path / "conversations.db"))
    monkeypatch.setattr(run_routes, "RUNS", {})


@pytest.fixture
def lines(monkeypatch):
    """Les statuts des lignes de statistiques écrites."""
    seen = []
    everywhere(monkeypatch, stats, "record", lambda *a: seen.append(a[4]))
    return seen


def cookie(ui, key=KEY) -> str:
    ui.client.cookies.clear()
    login(ui, key)
    return "; ".join(f"{k}={v}" for k, v in ui.client.cookies.items())


async def drive(path, cookie, *, method="GET", body=None, headers=None, take=None):
    """Une requête à l'application, lue morceau par morceau ; après `take`
    morceaux du corps, le client raccroche (http.disconnect). → (statut,
    octets lus)."""
    raw = json.dumps(body).encode() if body is not None else b""
    path, _, query = path.partition("?")
    hdrs = {"cookie": cookie, **({"content-type": "application/json"} if body is not None else {}),
            **(headers or {})}
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": method, "scheme": "http", "path": path, "raw_path": path.encode(),
             "query_string": query.encode(), "root_path": "", "client": ("127.0.0.1", 5000),
             "server": ("testserver", 80),
             "headers": [(k.encode(), v.encode()) for k, v in hdrs.items()]}
    gone = asyncio.Event()
    sent = False
    out = {"status": 0, "body": b"", "parts": 0}

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            out["status"] = message["status"]
        elif message["type"] == "http.response.body" and message.get("body"):
            out["body"] += message["body"]
            out["parts"] += 1
            if take is not None and out["parts"] >= take:
                gone.set()

    await A.app(scope, receive, send)
    return out["status"], out["body"]


def start(cookie, take=None, rid=RID, **headers):
    return drive("/ui/chat/completions", cookie, method="POST", body=BODY, take=take,
                 headers={"x-run": rid, "x-message": "m1", "x-conversation": "c1", **headers})


def texts(raw: bytes) -> list[str]:
    return [c["delta"].get("content", "") for line in raw.decode().split("\n")
            if line.startswith("data: {") for c in json.loads(line[6:])["choices"]]


def last_id(raw: bytes) -> int:
    return [int(line[4:]) for line in raw.decode().split("\n") if line.startswith("id: ")][-1]


async def settled(run):
    """Attend que la course soit finie (un état observable, pas un délai)."""
    while not run.done:
        await asyncio.sleep(0)


def test_une_reponse_coupee_va_au_bout_et_se_reprend_sans_doublon(ui, lines):
    """Le navigateur raccroche après deux événements : la réponse continue
    (le backend la finit, la ligne de stats est un 200, pas un 499), et la
    page, rebranchée après le dernier numéro lu, reçoit la suite exacte."""
    c = cookie(ui)
    upstream = Held(ANSWER)
    ui.replies = [upstream]

    async def scenario():
        status, head = await start(c, take=1)
        assert status == 200
        run = next(iter(run_routes.RUNS.values()))
        assert run.readers == 0 and not run.done
        upstream.release.set()
        await settled(run)
        status, tail = await drive(f"/ui/chat/runs/{RID}?after={last_id(head)}", c)
        return status, head, tail

    status, head, tail = asyncio.run(scenario())
    assert status == 200
    assert "".join(texts(head) + texts(tail)) == "".join(WORDS) + "Voilà."
    assert tail.endswith(b"data: [DONE]\nid: %d\n\n" % last_id(tail))
    assert upstream.closed and lines == [200]


def test_un_autre_compte_ne_suit_ni_n_arrete_ni_ne_relit_la_course(ui, monkeypatch):
    c, other = cookie(ui), cookie(ui, "sk-bob")
    upstream = Held(ANSWER)
    ui.replies = [upstream]
    now = [1000.0]
    monkeypatch.setattr(run_routes, "clock", lambda: now[0])

    async def scenario():
        await start(c, take=1)
        seen = [(await drive(f"/ui/chat/runs/{RID}", other))[0],
                (await drive(f"/ui/chat/runs/{RID}/stop", other, method="POST", body={}))[0]]
        upstream.release.set()
        await settled(next(iter(run_routes.RUNS.values())))
        now[0] += run_routes.KEEP + 1       # finie sans lecteur : rangée
        await run_routes.sweep()
        seen.append((await drive(f"/ui/chat/runs/{RID}", other))[0])
        seen.append((await drive(f"/ui/chat/runs/{RID}", c))[0])
        return seen

    assert asyncio.run(scenario()) == [404, 404, 404, 200]


def test_une_course_sans_lecteur_est_arretee_apres_le_delai(ui, lines, monkeypatch):
    """Sans lecteur au-delà de [ui].stream_detach_timeout, le balayage
    arrête la course : backend fermé, consommation comptée en 499. À -1,
    jamais."""
    c = cookie(ui)
    now = [1000.0]
    monkeypatch.setattr(run_routes, "clock", lambda: now[0])

    async def scenario(detach):
        monkeypatch.setattr(run_routes, "DETACH", detach)
        run_routes.RUNS.clear()
        upstream = Held(ANSWER)
        ui.replies = [upstream]
        await start(c, take=1, rid=f"{RID}{detach + 1}")
        run = next(iter(run_routes.RUNS.values()))
        now[0] += 3600
        await run_routes.sweep()
        if detach < 0:                       # jamais arrêtée : le backend finit
            upstream.release.set()
        await settled(run)
        return upstream.closed

    # Le backend n'est jamais relâché : seul l'arrêt peut finir la course.
    assert asyncio.run(scenario(600)) is True
    assert lines == [499]
    assert asyncio.run(scenario(-1)) is True
    assert lines == [499, 200]


def test_l_arret_de_la_page_ferme_le_backend_et_ne_range_rien(ui, lines, monkeypatch):
    c = cookie(ui)
    upstream = Held(ANSWER)
    ui.replies = [upstream]
    now = [1000.0]
    monkeypatch.setattr(run_routes, "clock", lambda: now[0])

    async def scenario():
        await start(c, take=1)
        status, raw = await drive(f"/ui/chat/runs/{RID}/stop", c, method="POST", body={})
        await settled(next(iter(run_routes.RUNS.values())))
        now[0] += run_routes.KEEP + 1
        await run_routes.sweep()
        return status, json.loads(raw), (await drive(f"/ui/chat/runs/{RID}", c))[0]

    assert asyncio.run(scenario()) == (200, {"id": RID, "stopped": True}, 404)
    assert upstream.closed and lines == [499]


def test_une_course_finie_sans_page_est_rangee_puis_oubliee_avec_sa_conversation(ui, monkeypatch):
    """Finie sans lecteur, la course est rangée : la page la relit depuis
    le début en rouvrant la conversation, même après l'oubli de la mémoire
    (KEEP) ; la conversation supprimée, la course aussi. En incognito, ou
    lue jusqu'au bout par la page, rien n'est rangé."""
    c = cookie(ui)
    now = [1000.0]
    monkeypatch.setattr(run_routes, "clock", lambda: now[0])
    backends = [Held(ANSWER), Held(ANSWER)]
    ui.replies = [*backends, FakeUpstream(ANSWER)]
    secret = f"{RID}-incognito"
    read = f"{RID}-lue"

    async def scenario():
        await start(c, take=1)
        await start(c, take=1, rid=secret, **{"x-incognito": "1"})
        await start(c, rid=read)
        for upstream in backends:
            upstream.release.set()
        for run in list(run_routes.RUNS.values()):
            await settled(run)
        now[0] += run_routes.KEEP + 1
        await run_routes.sweep()
        return [await drive(f"/ui/chat/runs/{rid}", c) for rid in (RID, secret, read)]

    (status, raw), (hidden, _), (delivered, _) = asyncio.run(scenario())
    assert run_routes.RUNS == {}
    assert status == 200 and "".join(texts(raw)) == "".join(WORDS) + "Voilà."
    assert (hidden, delivered) == (404, 404)
    ui.client.cookies.clear()
    login(ui)
    ui.client.put("/ui/conversations/c1", json={"id": "c1", "title": "t", "created": 1,
                                               "updated": 1, "messages": []})
    assert ui.client.delete("/ui/conversations/c1").json()["deleted"] is True
    assert asyncio.run(drive(f"/ui/chat/runs/{RID}", c))[0] == 404


def test_bornes_de_la_course(ui, monkeypatch):
    """Un identifiant déjà pris (409) ou mal formé (400), une course de
    trop pour le compte (429 ; les courses finies ne comptent pas), un
    rebranchement en deçà des événements gardés (410), un second onglet
    sur une course suivie (409 avec `alone`), un arrêt sans corps JSON
    (415)."""
    c = cookie(ui)
    monkeypatch.setattr(run_routes, "MAX_PER_OWNER", 1)
    monkeypatch.setattr(run_routes, "MAX_BYTES", 200)
    upstream = Held(ANSWER)
    ui.replies = [FakeUpstream(ANSWER), upstream, FakeUpstream(ANSWER)]

    async def scenario():
        finished, _ = await start(c, rid=RID + "-fini")
        follow = asyncio.create_task(start(c))
        while not follow.done() and not any(k[1] == RID and r.readers
                                            for k, r in run_routes.RUNS.items()):
            await asyncio.sleep(0)
        assert not follow.done(), await follow
        seen = {
            "pris": (await start(c))[0],
            "mal formé": (await start(c, rid="court"))[0],
            "de trop": (await start(c, rid=RID + "-2"))[0],
            "autre onglet": (await drive(f"/ui/chat/runs/{RID}?alone=1", c, take=1))[0],
            "arrêt sans JSON": (await drive(f"/ui/chat/runs/{RID}/stop", c, method="POST"))[0],
        }
        upstream.release.set()
        await follow
        seen["en deçà"] = (await drive(f"/ui/chat/runs/{RID}?after=-1", c))[0]
        seen["après la fin"] = (await start(c, rid=RID + "-3"))[0]
        return finished, seen

    assert asyncio.run(scenario()) == (200, {
        "pris": 409, "mal formé": 400, "de trop": 429, "autre onglet": 409,
        "arrêt sans JSON": 415, "en deçà": 410, "après la fin": 200})


def test_sans_x_run_ou_sans_flux_aucune_course(ui):
    """Une requête sans X-Run (un client de l'API sous /ui), ou une réponse
    qui n'est pas un flux (sans `stream`) : aucune course, la réponse telle
    quelle."""
    login(ui)
    ui.replies = [FakeUpstream(ANSWER)]
    r = ui.client.post("/ui/chat/completions", json=BODY)
    assert r.status_code == 200 and b"id: " not in r.content
    ui.replies = [FakeUpstream(json.dumps({"choices": [{"index": 0, "message": {
        "role": "assistant", "content": "Bonjour"}, "finish_reason": "stop"}]}).encode())]
    r = ui.client.post("/ui/chat/completions", json={**BODY, "stream": False},
                       headers={"x-run": RID, "x-message": "m1"})
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "Bonjour"
    assert run_routes.RUNS == {}


def test_les_courses_sont_fermees_sans_le_chat_de_la_page(ui, monkeypatch):
    c = cookie(ui)
    everywhere(monkeypatch, dashboard, "UI_CHAT", False)

    async def scenario():
        return [(await drive(f"/ui/chat/runs/{RID}", c))[0],
                (await drive(f"/ui/chat/runs/{RID}/stop", c, method="POST", body={}))[0]]

    assert asyncio.run(scenario()) == [404, 404]
