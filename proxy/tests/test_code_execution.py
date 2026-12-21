"""L'outil hébergé `code_execution` (llm_proxy/tools/code_execution.py)
contre un FAUX exécuteur — httpx2.MockTransport, aucun réseau, aucun
conteneur — et le magasin des fichiers rendus (llm_proxy/storage/files.py). La
configuration est posée par monkeypatch sur les constantes des modules.

Ce qui est vérifié : ce que l'outil envoie, le texte qu'il écrit pour le
modèle, ses codes d'erreur, les fichiers qu'il rend ; les fichiers
d'entrée (`files`) téléchargés d'un faux web, sous le garde-fou et leurs
bornes ; les bornes du magasin et les en-têtes sous lesquels un fichier
est servi. L'exécuteur lui-même est dans test_executor.py."""

import base64
import io
import json
import tarfile

import conftest  # noqa: F401 — pose CONFIG_PATH avant tout import du paquet
import httpx2
import pytest

from fakes import PUBLIC, fake_dns, go, net_guard, rendu as run
from llm_proxy.storage import files
from llm_proxy import tools
from llm_proxy.tools import code_execution

PNG = b"\x89PNG\r\n\x1a\n" + bytes(40)
TOOL = code_execution.TOOL


@pytest.fixture(autouse=True)
def reglages(monkeypatch):
    monkeypatch.setattr(code_execution, "ENABLED", True)
    monkeypatch.setattr(code_execution, "URL", "http://executor.test:8080")
    monkeypatch.setattr(code_execution, "TOKEN", "jeton")
    monkeypatch.setattr(code_execution, "TIMEOUT", 30)
    monkeypatch.setattr(code_execution, "MAX_CALLS", 8)
    monkeypatch.setattr(code_execution, "MAX_OUTPUT_CHARS", 12_000)
    monkeypatch.setattr(code_execution, "MAX_FILES", 8)
    monkeypatch.setattr(code_execution, "MAX_FILE_BYTES", 1000)
    monkeypatch.setattr(code_execution, "MAX_FILES_BYTES", 2500)
    monkeypatch.setattr(code_execution, "DOWNLOAD_TIMEOUT", 60)
    # Le garde-fou commun ([tools.net]), et un DNS sans réseau.
    net_guard(monkeypatch, blocked=["interdit.test"])
    fake_dns(monkeypatch, {"site.test": [PUBLIC], "interdit.test": ["1.1.1.1"],
                           "intern.test": ["10.0.0.5"]})
    monkeypatch.setattr(files, "PUBLIC_URL", "https://proxy.test")
    monkeypatch.setattr(files, "STORE", files.Store(3600, 10_000, 4_000))
    monkeypatch.setattr(tools, "MAX_RESULT_CHARS", 24_000)


def answer(**doc):
    """Une réponse 200 de l'exécuteur ; `files` : {nom: octets}."""
    return {"exit_code": 0, "timed_out": False, "output": "", "truncated": False,
            "fresh": False, "reset": False, "seconds": 0.1, "skipped": [],
            **doc, "files": [
                {"name": n, "size": len(d), "data": base64.b64encode(d).decode()}
                for n, d in doc.get("files", {}).items()]}


def executor(reply, seen=None):
    """Le faux exécuteur : `reply` est un document (200), un statut, ou
    une exception à lever ; `seen` reçoit les requêtes."""
    def handler(request):
        if seen is not None:
            seen.append(request)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return httpx2.Response(reply, json={"error": {
                "code": "x", "message": "détail de podman"}})
        return httpx2.Response(200, content=reply) if isinstance(reply, bytes) \
            else httpx2.Response(200, json=reply)
    return httpx2.MockTransport(handler)


CSV = b"mois,ventes\njanvier,12\n"


def web(request):
    """Le faux web d'où viennent les fichiers d'entrée."""
    path = request.url.path
    if path == "/data/ventes.csv":
        return httpx2.Response(200, content=CSV,
                              headers={"content-type": "text/csv"})
    if path == "/export":
        return httpx2.Response(200, content=b"PK" + bytes(598), headers={
            "content-disposition": 'attachment; filename="rapport 2026.xlsx"'})
    if path == "/suivre":
        return httpx2.Response(302, headers={"location": "/data/ventes.csv"})
    if path == "/fuite":
        return httpx2.Response(302, headers={"location": "http://intern.test/x"})
    if path == "/gros.bin":
        return httpx2.Response(200, content=b"0" * 1001)
    if path == "/vide.csv":
        return httpx2.Response(200, content=b"")
    return httpx2.Response(404, text="rien")


def rendu(args, reply=None, session="conv", seen=None, hosts=None) -> tools.Result:
    """Ce que tools.Hosted fait d'un `run` appelé à la main. `hosts` : les
    sites connus de la conversation (None : hors conversation)."""
    call = tools.Call(client="clientA", session=session, endpoint="/v1/tools",
                      hosts=hosts)
    return run(TOOL.run(args, call, transport=executor(
        answer() if reply is None else reply, seen),
        downloads=httpx2.MockTransport(web)))


CODE = {"language": "python", "code": "print(6 * 7)"}


def test_contrat_de_l_outil():
    assert (TOOL.name, TOOL.kinds) == ("code_execution", ("code_execution",))
    assert TOOL.responses is None and TOOL.anthropic is None
    # Son délai couvre le téléchargement des fichiers d'entrée, le programme
    # et le travail de l'exécuteur ; ses appels sont comptés à part.
    assert TOOL.timeout == 30 + 120 + 60 + 45
    assert TOOL.max_calls == 8 and TOOL.enabled
    fn = TOOL.spec({"code_execution"})["function"]
    assert fn["name"] == "code_execution"
    assert fn["parameters"]["required"] == ["language", "code"]
    # Sans sortie vers les dépôts (`packages`), le bac de base seulement :
    # ni Go ni Rust (à installer), ni bibliothèque Python.
    assert fn["parameters"]["properties"]["language"]["enum"] == [
        "python", "bash", "javascript", "php"]
    assert "NO network" in fn["description"] and "30 s" in fn["description"]
    assert "numpy, pandas" in fn["description"]
    assert "no other Python package" in fn["description"]
    assert TOOL.summary({"language": "bash"}) == {
        "type": "code_execution", "language": "bash"}


def test_contrat_des_fichiers_d_entree(monkeypatch):
    fn = TOOL.spec({"code_execution"})["function"]
    entry = fn["parameters"]["properties"]["files"]["items"]
    assert entry["required"] == ["url"] and set(entry["properties"]) == {
        "url", "name"}
    assert "list its URL in `files`" in fn["description"]
    assert "do not list it again" in fn["description"]
    # Ce qui n'est qu'à LIRE a ses outils — nommés s'ils sont présentés.
    assert "web_fetch" not in fn["description"]
    fn = TOOL.spec({"code_execution", "web_fetch", "ocr"})["function"]
    assert "To only READ a page or a document, use web_fetch or ocr " \
        "instead." in fn["description"]
    # max_files = 0 : le paramètre n'est ni offert, ni accepté.
    monkeypatch.setattr(code_execution, "MAX_FILES", 0)
    fn = TOOL.spec({"code_execution"})["function"]
    assert "files" not in fn["parameters"]["properties"]
    assert "`files`" not in fn["description"]
    r = rendu({**CODE, "files": ["https://site.test/data/ventes.csv"]})
    assert r.error == "invalid_input" and "without `files`" in r.text


def test_fichiers_d_entree():
    """Téléchargés sous le garde-fou, nommés, passés à l'exécuteur ; ceux
    qui manquent sont dits, et le programme tourne quand même."""
    seen = []
    here = "https://site.test"
    r = rendu({**CODE, "files": [
        {"url": f"{here}/data/ventes.csv"},
        f" {here}/export?id=3 ",                         # une URL nue
        {"url": f"{here}/data/ventes.csv", "name": "../mes données.csv"},
        {"url": f"{here}/data/ventes.csv"},              # le même nom
        {"url": f"{here}/suivre"},
        {"url": f"{here}/gros.bin"},
        {"url": f"{here}/fuite"},
        {"url": "https://interdit.test/a.csv"}]}, answer(
            output="ok\n", inputs=[
                {"name": "ventes.csv", "size": 23},
                {"name": "rapport_2026.xlsx", "size": 600},
                {"name": "ventes-2.csv", "size": 23},
                {"name": "jamais-envoye.txt", "size": 1}],
            rejected=[{"name": "mes_données.csv", "reason": "too large"}]),
        seen=seen)
    sent = json.loads(seen[0].content)["inputs"]
    assert [f["name"] for f in sent] == [
        "ventes.csv", "rapport_2026.xlsx", "mes_données.csv", "ventes-2.csv",
        "suivre.csv"]
    assert base64.b64decode(sent[0]["data"]) == CSV
    assert (r.error, r.files) == (None, ())
    assert r.text == (
        "Exit code: 0\n"
        "Files copied into the working directory before the run (kept there "
        "for the next calls):\n"
        f"- ventes.csv (23 bytes), from {here}/data/ventes.csv\n"
        f"- rapport_2026.xlsx (600 bytes), from {here}/export?id=3\n"
        f"- ventes-2.csv (23 bytes), from {here}/data/ventes.csv\n"
        "Files NOT copied — the program ran without them:\n"
        f"- {here}/data/ventes.csv: the sandbox did not accept it (too "
        "large).\n"
        f"- {here}/suivre: the sandbox did not accept it (could not be "
        "written).\n"
        f"- {here}/gros.bin: is larger than 1000 bytes, the limit for a "
        "file.\n"
        # Le garde-fou vaut à CHAQUE saut, et les listes de [tools.net].
        f"- {here}/fuite: intern.test is a private or local address, which "
        "this proxy does not read.\n"
        "- https://interdit.test/a.csv: interdit.test is not a domain this "
        "proxy is allowed to read.\n"
        "Output:\nok\n")
    assert r.meta["inputs"] == ["ventes.csv", "rapport_2026.xlsx",
                                "ventes-2.csv"]
    # Sans `files` : la requête ne porte pas le champ.
    for none in ([], None):
        rendu({**CODE, "files": none}, seen=seen)
        assert "inputs" not in json.loads(seen[-1].content)
    # Un exécuteur qui ne connaît pas le dépôt ignore le champ : le texte
    # le dit.
    r = rendu({**CODE, "files": [f"{here}/data/ventes.csv"]}, session="")
    assert r.error is None and r.text == (
        "Exit code: 0\n"
        "Sandbox: single-use — nothing is kept after this call.\n"
        "Files NOT copied — the program ran without them:\n"
        f"- {here}/data/ventes.csv: the sandbox service is too old to "
        "receive files.\nOutput:\n(no output)")


def test_fichiers_d_entree_refuses(monkeypatch):
    seen = []
    here = "https://site.test"
    # AUCUN fichier n'entre : rien n'est exécuté, et le code est celui du
    # refus — le leur s'il est unique.
    r = rendu({**CODE, "files": [f"{here}/absent.csv", f"{here}/suivre/.."]},
              seen=seen)
    assert r.error == "not_accessible" and r.text == (
        "Error: the program was NOT run: none of its files could be copied "
        "into the sandbox.\n"
        f"- {here}/absent.csv: returned HTTP 404.\n"
        f"- {here}/suivre/..: returned HTTP 404.")
    for asked, code in (([f"{here}/gros.bin", f"{here}/vide.csv"], "unsupported"),
                        (["ftp://site.test/a.csv"], "invalid_input"),
                        (["http://intern.test/a.csv"], "not_allowed"),
                        ([f"{here}/gros.bin", f"{here}/absent.csv"],
                         "not_accessible")):
        assert rendu({**CODE, "files": asked}, seen=seen).error == code, asked
    # Dans une conversation, une URL d'entrée n'ouvre qu'un site connu
    # (provenance) : sinon sa query string ferait sortir la conversation.
    r = rendu({**CODE, "files": [f"{here}/data/ventes.csv?d=secret"]}, seen=seen,
              hosts=frozenset({"autre.test"}))
    assert r.error == "not_allowed" and "has not appeared in this conversation" in r.text
    r = rendu({**CODE, "files": [f"{here}/data/ventes.csv"]},
              answer(inputs=[{"name": "ventes.csv", "size": len(CSV)}]),
              hosts=frozenset({"site.test"}))
    assert r.error is None
    # Le total de l'appel : le fichier de trop est refusé, pas coupé.
    monkeypatch.setattr(code_execution, "MAX_FILES_BYTES", 620)
    r = rendu({**CODE, "files": [f"{here}/export", f"{here}/data/ventes.csv"]},
              answer(inputs=[{"name": "export", "size": 600}]))
    assert r.error is None and "would take the files of this call over 620 " \
        "bytes in total." in r.text
    assert len(seen) == 0
    # Le temps donné à tous les téléchargements.
    monkeypatch.setattr(code_execution, "DOWNLOAD_TIMEOUT", 0)
    r = rendu({**CODE, "files": [f"{here}/data/ventes.csv"]}, seen=seen)
    assert r.error == "not_accessible" and "took too long" in r.text
    # Arguments inutilisables : refusés avant tout téléchargement.
    for asked in ("https://site.test/a.csv", [3], [{"name": "a.csv"}],
                  [{"url": ""}], [{"url": f"{here}/a.csv", "name": 3}],
                  [f"{here}/a.csv"] * 9):
        r = rendu({**CODE, "files": asked}, seen=seen)
        assert r.error == "invalid_input", asked
    assert seen == []
    # Les bornes d'ici au-delà de celles de l'exécuteur : il refuse le
    # corps, le modèle sait quoi faire.
    monkeypatch.setattr(code_execution, "DOWNLOAD_TIMEOUT", 60)
    r = rendu({**CODE, "files": [f"{here}/data/ventes.csv"]}, 413)
    assert r.error == "unsupported" and "fewer or smaller files" in r.text


def test_requete_et_resultat():
    seen = []
    r = rendu({"language": " JavaScript ", "code": "console.log(42)"}, answer(
        output="42\n", fresh=True,
        files={"out/graphique.png": PNG, "table.csv": b"a,b\n1,2\n"},
        skipped=[{"name": "gros.bin", "reason": "too large"}]), seen=seen)
    (request,) = seen
    assert str(request.url) == "http://executor.test:8080/v1/execute"
    assert request.headers["authorization"] == "Bearer jeton"
    assert json.loads(request.content) == {
        "client": "clientA", "session": "conv", "language": "node",
        "code": "console.log(42)", "timeout": 30}
    assert r.error is None
    assert r.text == (
        "Exit code: 0\n"
        "Sandbox: new and empty — no file from an earlier call exists here.\n"
        "Files delivered to the user (shown with your answer; do not write "
        "links or paths to them):\n"
        "- out/graphique.png (image/png, 48 bytes)\n"
        "- table.csv (text/csv, 8 bytes)\n"
        "Files NOT delivered to the user:\n"
        "- gros.bin: too large\n"
        "Output:\n42\n")
    # Les fichiers : un nom sans chemin, le type lu dans les OCTETS pour
    # une image, les octets.
    assert r.files == (
        tools.Artifact("graphique.png", "image/png", PNG),
        tools.Artifact("table.csv", "text/csv", b"a,b\n1,2\n"))
    assert r.meta == {"exit_code": 0, "timed_out": False, "fresh": True,
                      "files": ["out/graphique.png", "table.csv"]}
    # Aucune URL, aucun jeton dans ce que lit (et que garde) le modèle.
    assert "http" not in r.text
    # Les langages partent sous le nom de l'exécuteur.
    for said, sent in (("PHP", "php"), ("golang", "go"), ("Rust", "rust"),
                       ("js", "node")):
        rendu({"language": said, "code": "x"}, seen=seen)
        assert json.loads(seen[-1].content)["language"] == sent, said


def test_un_programme_en_echec_est_un_resultat():
    """Code de sortie, délai, bac neuf ou perdu : du TEXTE, jamais une
    erreur de l'outil."""
    cases = [
        (dict(exit_code=1, output="Traceback…\nValueError: non\n"), "conv",
         "Exit code: 1\nOutput:\nTraceback…\nValueError: non\n"),
        (dict(exit_code=137), "conv",
         "Exit code: 137 (killed — most likely out of memory)\nOutput:\n(no output)"),
        (dict(exit_code=None, timed_out=True, output="début\n"), "conv",
         "Timed out: the program was killed after 30 s.\nOutput:\ndébut\n"),
        (dict(exit_code=None, timed_out=True, reset=True), "conv",
         "Timed out: the program was killed after 30 s.\nSandbox: destroyed "
         "by this run — its files are gone, the next call starts in an "
         "empty one.\nOutput:\n(no output)"),
        # Sans session (appel direct) : le bac ne vit qu'un appel.
        (dict(fresh=True, output="1\n"), "",
         "Exit code: 0\nSandbox: single-use — nothing is kept after this "
         "call.\nOutput:\n1\n"),
    ]
    for doc, session, text in cases:
        r = rendu(CODE, answer(**doc), session=session)
        assert (r.error, r.text) == (None, text), doc
        assert r.files == ()


def test_sortie_longue_coupee_au_milieu(monkeypatch):
    monkeypatch.setattr(code_execution, "MAX_OUTPUT_CHARS", 100)
    r = rendu(CODE, answer(output="DEBUT" + "x" * 5000 + "FIN",
                           files={"a.txt": b"a"}))
    assert r.text.endswith("x" * 47 + "FIN") and "DEBUT" in r.text
    assert "[… 4908 characters omitted …]" in r.text
    # La liste des fichiers est AVANT la sortie : une coupe de l'exécuteur
    # du proxy (max_result_chars) ne l'emporte pas.
    assert r.text.index("- a.txt") < r.text.index("Output:")


def test_erreurs_de_l_outil():
    seen = []
    for args in ({}, {"code": "1"}, {"language": "cobol", "code": "1"},
                 {"language": 3, "code": "1"}, {"language": "python"},
                 {"language": "python", "code": "   "},
                 {"language": "python", "code": ["print(1)"]},
                 {"language": "python", "code": "x" * 200_001}):
        r = rendu(args, seen=seen)
        assert r.error == "invalid_input" and r.text.startswith("Error: "), args
    assert seen == []       # refusé avant tout appel
    for reply, code, said in (
            (httpx2.ConnectError("refusé"), "unavailable", "unreachable (ConnectError)"),
            (httpx2.ReadTimeout("long"), "unavailable", "unreachable (ReadTimeout)"),
            (429, "too_many_requests", "every sandbox is busy"),
            (503, "unavailable", "failed (HTTP 503)"),
            (401, "unavailable", "failed (HTTP 401)"),
            (b"<html>", "unavailable", "unreadable answer"),
            (b"[1, 2]", "unavailable", "unreadable answer"),
            ({"exit_code": "zéro"}, "unavailable", "unreadable answer")):
        r = rendu(CODE, reply)
        assert r.error == code and said in r.text, reply
        # Le détail de l'exécuteur reste dans le journal du proxy.
        assert "podman" not in r.text and r.files == ()


def test_non_configure(monkeypatch):
    seen = []
    for name in ("URL", "TOKEN"):
        with monkeypatch.context() as m:
            m.setattr(code_execution, name, "")
            r = rendu(CODE, seen=seen)
            assert r.error == "unavailable" and "not configured" in r.text
    assert seen == []


def test_fichier_que_le_magasin_ne_garderait_pas(monkeypatch):
    """Un fichier n'est annoncé comme rendu que s'il peut l'être."""
    reply = answer(files={"petit.txt": b"x" * 10, "gros.bin": b"0" * 5000})
    reply["files"].append({"name": "casse.bin", "size": 3, "data": "%%%"})
    reply["files"] += [{"name": 3, "data": ""}, "x"]
    r = rendu(CODE, reply)
    assert [a.name for a in r.files] == ["petit.txt"]
    assert "- gros.bin: larger than 4000 bytes" in r.text
    assert "- casse.bin: could not be read" in r.text
    # Sans adresse publique, aucun lien ne peut être écrit : rien n'est rendu.
    monkeypatch.setattr(files, "PUBLIC_URL", "")
    r = rendu(CODE, reply)
    assert r.files == () and "Files delivered" not in r.text
    assert "- petit.txt: no public URL is configured on this proxy" in r.text


def test_par_l_executeur_du_proxy(monkeypatch):
    """Par tools.Hosted.run, le chemin de toutes les surfaces : la
    session et le client arrivent à l'exécuteur, les fichiers en
    reviennent."""
    seen = []

    class Branche(code_execution.CodeExecution):
        async def run(self, args, call):
            return await super().run(args, call, transport=executor(
                answer(output="42\n", files={"a.png": PNG}), seen))

    hosted = tools.Hosted([Branche()], tools.Memory(4, 60))
    r = go(hosted.run("code_execution", json.dumps(CODE), 0,
                      endpoint="/v1/chat/completions", client="clientA",
                      session="conv-7"))
    assert r.error is None and [a.name for a in r.files] == ["a.png"]
    sent = json.loads(seen[0].content)
    assert (sent["client"], sent["session"]) == ("clientA", "conv-7")
    # Son propre plafond d'appels, pas celui des outils web.
    monkeypatch.setattr(code_execution, "MAX_CALLS", 2)
    r = go(hosted.run("code_execution", json.dumps(CODE), 2))
    assert r.error == "limit" and len(seen) == 1


def tgz(*members) -> bytes:
    """Une archive tar.gz : (TarInfo, contenu ou None)."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for info, data in members:
            info.size = len(data or b"")
            tar.addfile(info, io.BytesIO(data) if data else None)
    return out.getvalue()


def member(name, kind=tarfile.REGTYPE, **attrs):
    info = tarfile.TarInfo(name)
    info.type = kind
    for k, v in attrs.items():
        setattr(info, k, v)
    return info


def test_le_dossier_de_travail_s_archive_et_se_deplie(monkeypatch):
    """pack : l'archive du bac existant, refaite (fichiers réguliers et
    dossiers seulement, chemins relatifs, ni propriétaire ni droits
    spéciaux) ; b"" sans rien à garder (pas de bac, bac recréé aussitôt
    détruit, dossier vide) ; None si l'archivage échoue. unpack : l'archive
    déposée et dépliée, vrai seulement si le programme a réussi."""
    W, S = code_execution.WORKSPACE, "conversation-c"

    def bac(reply, seen=None, present=True):
        def handler(request):
            if seen is not None:
                seen.append(request)
            if request.url.path == "/v1/sessions":
                return httpx2.Response(200, json={"data": [{"session": S}] if present else []})
            if request.url.path == "/v1/destroy":
                return httpx2.Response(200, json={"destroyed": True})
            return httpx2.Response(reply) if isinstance(reply, int) \
                else httpx2.Response(200, json=reply)
        return httpx2.MockTransport(handler)

    hostile = tgz((member("src", tarfile.DIRTYPE, mode=0o7777), None),
                  (member("src/a.py", mode=0o4755, uid=0, uname="root"), b"print(1)"),
                  (member("../evil"), b"x"), (member("/etc/passwd"), b"x"),
                  (member("lien", tarfile.SYMTYPE, linkname="/etc/shadow"), None),
                  (member("dur", tarfile.LNKTYPE, linkname="src/a.py"), None),
                  (member("fifo", tarfile.FIFOTYPE), None))
    seen = []
    got = run(code_execution.pack("clientA", S, bac(answer(files={W: hostile}), seen)))
    with tarfile.open(fileobj=io.BytesIO(got), mode="r:gz") as tar:
        kept = {m.name: (m.type, m.mode, m.uid, m.uname) for m in tar}
    assert kept == {"src": (tarfile.DIRTYPE, 0o755, 0, ""),
                    "src/a.py": (tarfile.REGTYPE, 0o755, 0, "")}, kept
    body = json.loads(seen[1].content)
    assert (body["client"], body["session"], body["language"]) == ("clientA", S, "bash")

    seen.clear()
    assert run(code_execution.pack("clientA", S, bac(answer(), seen, present=False))) == b""
    assert [r.url.path for r in seen] == ["/v1/sessions"]
    seen.clear()
    assert run(code_execution.pack("clientA", S, bac(answer(fresh=True), seen))) == b""
    assert [r.url.path for r in seen] == ["/v1/sessions", "/v1/execute", "/v1/destroy"]
    assert run(code_execution.pack("clientA", S, bac(answer(exit_code=3)))) == b""
    only_links = tgz((member("lien", tarfile.SYMTYPE, linkname="/etc"), None))
    assert run(code_execution.pack("clientA", S, bac(answer(files={W: only_links})))) == b""

    monkeypatch.setattr(code_execution, "WORKSPACE_MAX_ENTRIES", 1)
    for reply in (answer(files={W: hostile}), answer(files={W: b"pas une archive"}),
                  answer(skipped=[{"name": W, "reason": "too large"}]), 500):
        assert run(code_execution.pack("clientA", S, bac(reply))) is None, reply
    assert run(code_execution.pack("clientA", S, executor(500))) is None

    seen.clear()
    assert run(code_execution.unpack("clientA", "s", b"tgz", executor(answer(), seen)))
    assert json.loads(seen[0].content)["inputs"] == [
        {"name": W, "data": base64.b64encode(b"tgz").decode()}]
    for reply in (answer(exit_code=2), 500):
        assert not run(code_execution.unpack("clientA", "s", b"tgz", executor(reply))), reply


def test_le_dossier_de_travail_se_lit_en_direct():
    """peek : les fichiers du bac de (client, session), décodés ; une
    entrée mal formée est ignorée ; None si l'exécuteur ne répond pas ou
    ne connaît pas la route (trop ancien)."""
    seen = []
    reply = {"open": True, "skipped": [{"name": "gros.bin", "reason": "too large"}, "x"],
             "files": [{"name": "src/main.rs", "data": base64.b64encode(b"fn main() {}").decode()},
                       {"name": "abime", "data": "pas du base64 !"}, {"data": "AA=="}]}
    got = run(code_execution.peek("clientA", "conversation-c", executor(reply, seen)))
    assert got == {"open": True, "files": [{"name": "src/main.rs", "data": b"fn main() {}"}],
                   "skipped": [{"name": "gros.bin", "reason": "too large"}]}
    assert seen[0].url.path == "/v1/peek"
    assert json.loads(seen[0].content) == {"client": "clientA", "session": "conversation-c"}
    assert run(code_execution.peek("clientA", "s", executor({"open": False, "files": []}))) \
        == {"open": False, "files": [], "skipped": []}
    for status in (404, 500):
        assert run(code_execution.peek("clientA", "s", executor(status))) is None, status


# ── le magasin des fichiers rendus ──────────────────────────────────────

def test_magasin_jeton_et_bornes(monkeypatch):
    store = files.Store(ttl=60, max_bytes=100, max_file_bytes=60)
    a = store.put("out/rapport final.pdf", b"%PDF" + b"a" * 36, "clientA")
    b = store.put("b.bin", b"b" * 40)
    # Un jeton par fichier, imprévisible (192 bits), jamais le nom.
    assert a.token != b.token and len(a.token) == 32 and a.owner == "clientA"
    assert store.get(a.token, "rapport_final.pdf") is a
    # Jeton inconnu, nom d'un autre : la même absence.
    for token, name in ((a.token, "b.bin"), (a.token, ""), ("x" * 32, "b.bin"),
                        (b.token + "x", "b.bin")):
        assert store.get(token, name) is None
    assert (len(store), store.size) == (2, 80)
    # Par fichier : refusé. En tout : les plus anciens sortent.
    assert store.put("gros", b"0" * 61) is None
    c = store.put("c.bin", b"c" * 40)
    assert store.get(a.token, a.name) is None and store.get(b.token, "b.bin") is b
    assert (len(store), store.size) == (2, 80)
    # Durée : passé le délai, le fichier n'existe plus.
    clock = files.time.monotonic()
    monkeypatch.setattr(files.time, "monotonic", lambda: clock + 61)
    assert store.get(c.token, "c.bin") is None
    assert store.put("d.bin", b"d") is not None and (len(store), store.size) == (1, 1)


def test_servi_sans_risque():
    """Seule une image matricielle, reconnue à ses octets, s'affiche ;
    tout le reste se télécharge, sous un type inerte."""
    store = files.Store(60, 10_000, 5_000)
    cases = [
        ("a.png", PNG, "image/png", True),
        ("photo", b"\xff\xd8\xff\xe0" + bytes(8), "image/jpeg", True),
        ("a.gif", b"GIF89a" + bytes(8), "image/gif", True),
        ("a.webp", b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp", True),
        # Le nom ment, ou le contenu s'exécuterait : jamais en ligne.
        ("faux.png", b"<html><script>alert(1)</script>", "application/octet-stream", False),
        ("page.html", b"<!doctype html><script>", "application/octet-stream", False),
        ("dessin.svg", b"<svg xmlns='http://www.w3.org/2000/svg' onload='x()'>",
         "application/octet-stream", False),
        ("doc.pdf", b"%PDF-1.7", "application/octet-stream", False),
        ("t.csv", b"a,b\n", "application/octet-stream", False),
    ]
    for name, data, kind, inline in cases:
        stored = store.put(name, data)
        h = stored.headers()
        assert (h["Content-Type"], stored.inline) == (kind, inline), name
        assert h["Content-Disposition"].startswith(
            "inline; " if inline else "attachment; "), name
        assert h["X-Content-Type-Options"] == "nosniff"
        assert h["Content-Security-Policy"].startswith("sandbox")
        assert stored.markdown.startswith("[![" if inline else "["), name
        assert stored.markdown.endswith(f"]({stored.url})"), name
    stored = store.put("a.png", PNG)
    assert stored.url == f"https://proxy.test/v1/files/{stored.token}/a.png"
    assert stored.markdown == f"[![a.png]({stored.url})]({stored.url})"
    assert stored.headers()["Cache-Control"].startswith("private, max-age=")


def test_nom_servi():
    for name, safe in (
            ("graphique.png", "graphique.png"),
            ("out/2026/table.csv", "table.csv"),
            ("../../etc/passwd", "passwd"),
            ("C:\\temp\\x.txt", "x.txt"),
            ("mon rapport (final).pdf", "mon_rapport_final_.pdf"),
            ("a](javascript:alert(1)).png", "a_javascript_alert_1_.png"),
            ('x"\r\nSet-Cookie: a=b.txt', "x_Set-Cookie_a_b.txt"),
            ("été.png", "été.png"),
            (".bashrc", "bashrc"), ("...", "file"), ("", "file"),
            ("a" * 200 + ".xlsx", "a" * 75 + ".xlsx")):
        assert files.safe_name(name) == safe, name
    # Un nom non ASCII : en clair dans filename*, neutralisé dans filename.
    h = files.Store(60, 100, 100).put("été.png", PNG[:20]).headers()
    assert h["Content-Disposition"] == (
        "inline; filename=\"_t_.png\"; filename*=UTF-8''%C3%A9t%C3%A9.png")
    h["Content-Disposition"].encode("latin-1")      # un en-tête émissible


def test_ranger_les_fichiers_d_un_resultat(monkeypatch):
    """files.keep : ce qu'une surface appelle avec Result.files."""
    produced = (tools.Artifact("a.png", "image/png", PNG),
                tools.Artifact("gros.bin", "application/octet-stream", b"0" * 5000),
                tools.Artifact("t.csv", "text/csv", b"a,b\n"))
    kept = files.keep(produced, "clientA")
    assert [s.name for s in kept] == ["a.png", "t.csv"]
    assert files.STORE.get(kept[0].token, "a.png").data == PNG
    assert "\n\n".join(s.markdown for s in kept) == (
        f"[![a.png]({kept[0].url})]({kept[0].url})\n\n"
        f"[t.csv](https://proxy.test/v1/files/{kept[1].token}/t.csv)")
    monkeypatch.setattr(files, "PUBLIC_URL", "")
    assert files.keep(produced) == [] and len(files.STORE) == 2
