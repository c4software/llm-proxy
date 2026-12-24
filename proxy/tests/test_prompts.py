"""Les prompts (llm_proxy/prompts/, ui/prompt_routes.py) : le catalogue des
textes que le modèle lit, et les textes que l'admin modifie dans
Configuration → Prompts — effectifs à la requête suivante, refusés s'ils
utilisent une variable que le code ne fournit pas, jamais écrits par un
utilisateur."""

import re
import threading
import tomllib
from pathlib import Path

from fakes import admin_and_user
from llm_proxy import prompts, tools
from llm_proxy.core import atomic, config, reload
from llm_proxy.tools.contract import NATIVE

SRC = Path(prompts.__file__).resolve().parents[1]
DEFAULT = prompts.CATALOG["web_fetch.description"][1]


def saved() -> dict:
    """[prompts] tel qu'écrit dans config.toml."""
    with open(config.CONFIG_PATH, "rb") as fh:
        return tomllib.load(fh).get("prompts", {})


def fetch_description(present=("web_fetch", "web_search")) -> str:
    tool = next(t for t in tools.REGISTRY if t.name == "web_fetch")
    return tool.spec(frozenset(present))["function"]["description"]


# ── l'accès ───────────────────────────────────────────────────────────

def test_un_utilisateur_ne_voit_ni_ne_modifie_les_prompts(idp):
    alice, bob, _ = admin_and_user(idp)
    assert bob.get("/ui/prompts").status_code == 403
    assert bob.put("/ui/prompts/web_fetch.description", json={"text": "x"}).status_code == 403
    assert bob.delete("/ui/prompts/web_fetch.description").status_code == 403
    assert saved() == {} and fetch_description().startswith(DEFAULT[:40])
    listing = alice.get("/ui/prompts").json()
    assert listing["max_chars"] == prompts.MAX_CHARS
    entry = next(p for p in listing["prompts"] if p["key"] == "web_fetch.description")
    assert entry == {"key": "web_fetch.description", "domain": "tools", "category": "Outils du proxy",
                     "essential": False, "default": DEFAULT, "override": None,
                     "variables": ["search_hint", "ocr_hint"]}


# ── modifier, rétablir ────────────────────────────────────────────────

def test_un_prompt_modifie_change_ce_que_le_modele_lit_puis_se_retablit(idp):
    """Le texte modifié remplace le défaut dès l'appel suivant, ses
    variables toujours remplies par le code ; il est écrit dans [prompts]
    de config.toml ; Rétablir l'en retire."""
    alice, _, _ = admin_and_user(idp)
    before = fetch_description()
    r = alice.put("/ui/prompts/web_fetch.description", json={"text": "Read a page. {search_hint}"})
    assert r.status_code == 200 and r.json()["override"] == "Read a page. {search_hint}"
    assert fetch_description() == "Read a page. Use it to read a page found with web_search. "
    assert fetch_description(("web_fetch",)) == "Read a page. "
    assert saved() == {"web_fetch.description": "Read a page. {search_hint}"}

    r = alice.delete("/ui/prompts/web_fetch.description")
    assert r.status_code == 200 and r.json()["override"] is None
    assert fetch_description() == before and saved() == {}
    # Un texte égal au défaut n'est pas gardé comme modification.
    alice.put("/ui/prompts/web_fetch.description", json={"text": DEFAULT})
    assert saved() == {}


def test_un_prompt_modifie_d_un_outil_du_navigateur_part_avec_la_session(idp):
    """La description d'un outil du navigateur (ses variables, les
    `settings`, toujours remplies) et la consigne de sa famille : la page les
    reçoit modifiées avec /ui/session, puis rétablies."""
    alice, _, _ = admin_and_user(idp)

    def page():
        got = alice.get("/ui/session").json()["chat"]["page"]
        tool = next(t for t in got["tools"] if t["name"] == "run_sql")
        family = next(f for f in got["families"] if f["key"] == "sql")
        return tool["spec"]["function"]["description"], family["guidance"]

    before = page()
    assert alice.put("/ui/prompts/run_sql.description",
                     json={"text": "Run SQL, {max_rows} rows at most."}).status_code == 200
    assert alice.put("/ui/prompts/family.sql.guidance", json={"text": "Prefer run_sql."}).status_code == 200
    assert page() == ("Run SQL, 200 rows at most.", "Prefer run_sql.")
    for key in ("run_sql.description", "family.sql.guidance"):
        assert alice.delete(f"/ui/prompts/{key}").status_code == 200
    assert page() == before


def test_un_texte_de_la_page_modifie_part_avec_la_session_sans_etre_rempli(idp):
    """Les textes que la page ajoute aux messages (le résumé, l'état des
    familles) : /ui/session les donne en gabarits, variables NON remplies
    (la page les remplit), modifiés puis rétablis."""
    alice, _, _ = admin_and_user(idp)

    def given():
        return alice.get("/ui/session").json()["chat"]["prompts"]

    before = given()
    assert before["compact.preamble"] == prompts.CATALOG["compact.preamble"][1]
    assert "{summary}" in before["compact.preamble"] and "family.folder.state" in before
    assert alice.put("/ui/prompts/compact.preamble", json={"text": "Summary:\n{summary}"}).status_code == 200
    assert given()["compact.preamble"] == "Summary:\n{summary}"
    assert alice.delete("/ui/prompts/compact.preamble").status_code == 200
    assert given() == before


def test_un_prompt_refuse_ne_change_rien(idp):
    alice, _, _ = admin_and_user(idp)
    cases = {
        "variable que le code ne fournit pas": ({"text": "{secret}"}, 400, "invalid_prompt"),
        "accolade seule": ({"text": "a { b"}, 400, "invalid_prompt"),
        "attribut": ({"text": "{search_hint.__class__}"}, 400, "invalid_prompt"),
        "format": ({"text": "{search_hint!r}"}, 400, "invalid_prompt"),
        "trop long": ({"text": "x" * (prompts.MAX_CHARS + 1)}, 400, "invalid_prompt"),
        "vide": ({"text": "  \n "}, 400, "invalid_prompt"),
        "pas un texte": ({"text": 3}, 400, "invalid_request_error"),
    }
    for case, (body, status, kind) in cases.items():
        r = alice.put("/ui/prompts/web_fetch.description", json=body)
        assert (r.status_code, r.json()["error"]["type"]) == (status, kind), case
    for r in (alice.put("/ui/prompts/inconnu.description", json={"text": "x"}),
              alice.delete("/ui/prompts/inconnu.description")):
        assert r.status_code == 404 and r.json()["error"]["type"] == "not_found"
    # Des accolades doublées écrivent une accolade : permis.
    assert alice.put("/ui/prompts/web_fetch.description", json={"text": "{{x}}"}).status_code == 200
    assert fetch_description() == "{x}"
    assert saved() == {"web_fetch.description": "{{x}}"}


def test_un_prompt_modifie_a_la_main_s_applique_au_rechargement(idp):
    """[prompts] écrit à la main dans config.toml : appliqué par le
    rechargement à chaud, sans redémarrer. Une modification devenue
    invalide (une mise à jour a retiré la variable du défaut, ou la clé)
    est ignorée, pas une erreur à l'appel."""
    before = fetch_description()
    path = Path(config.CONFIG_PATH)
    original = path.read_text(encoding="utf-8")
    path.write_text(original + '\n[prompts]\n"web_fetch.description" = "Restored."\n', encoding="utf-8")
    assert reload.reload()["applied"] == ["prompts"]
    assert fetch_description() == "Restored."
    path.write_text(original + '\n[prompts]\n"web_fetch.description" = "{disparue}"\n'
                    '"inconnu.cle" = "x"\n', encoding="utf-8")
    reload.reload()
    assert fetch_description() == before


def test_une_variable_d_environnement_n_entre_pas_dans_un_prompt(idp, monkeypatch):
    """«${VAR}» dans [prompts] n'est pas substitué (ce serait envoyer au
    modèle et à la page la valeur d'un secret d'environnement) : refusé par
    la page, ignoré dans le fichier, le texte par défaut s'applique."""
    alice, _, _ = admin_and_user(idp)
    monkeypatch.setenv("SECRET_DU_PROXY", "valeur-secrete")
    before = fetch_description()
    r = alice.put("/ui/prompts/web_fetch.description", json={"text": "Key: ${SECRET_DU_PROXY}"})
    assert (r.status_code, r.json()["error"]["type"]) == (400, "invalid_prompt")
    path = Path(config.CONFIG_PATH)
    path.write_text(path.read_text(encoding="utf-8")
                    + '\n[prompts]\n"compact.focus" = "x ${SECRET_DU_PROXY}"\n'
                    + '"web_fetch.description" = "${SECRET_DU_PROXY}"\n', encoding="utf-8")
    reload.reload()
    assert fetch_description() == before
    assert "valeur-secrete" not in alice.get("/ui/session").text


def test_un_texte_garde_ses_fins_de_ligne(idp):
    """Un texte à plusieurs lignes, fins de ligne Windows comprises, est
    écrit puis relu à l'identique."""
    alice, _, _ = admin_and_user(idp)
    text = "Line one.\r\nLine two.\n\tIndented {search_hint}"
    assert alice.put("/ui/prompts/web_fetch.description", json={"text": text}).status_code == 200
    assert saved()["web_fetch.description"] == text


def test_deux_modifications_simultanees_sont_gardees_toutes_les_deux(idp, monkeypatch):
    """Deux PUT sur deux clés à la fois (les routes écrivent depuis des
    fils) : aucune ne perd l'autre. L'écriture de la première est retenue
    le temps que la seconde arrive."""
    alice, _, _ = admin_and_user(idp)
    real_write, started, go = atomic.write_text, threading.Event(), threading.Event()

    def slow_write(path, text):
        if path == config.CONFIG_PATH and "web_fetch.param.url" in text and not go.is_set():
            started.set()
            go.wait(5)
        real_write(path, text)

    monkeypatch.setattr(atomic, "write_text", slow_write)
    first = threading.Thread(target=lambda: alice.put("/ui/prompts/web_fetch.param.url", json={"text": "A"}))
    first.start()
    assert started.wait(5)
    second = threading.Thread(target=lambda: alice.put("/ui/prompts/web_fetch.param.offset", json={"text": "B"}))
    second.start()
    second.join(0.3)              # bloquée par la première, si le verrou tient
    go.set()
    first.join(5)
    second.join(5)
    assert saved() == {"web_fetch.param.url": "A", "web_fetch.param.offset": "B"}


# ── le catalogue et le code ───────────────────────────────────────────

def test_chaque_texte_a_une_categorie_et_seule_la_prose_du_chat_est_essentielle(idp):
    """GET /ui/prompts annonce les catégories dans l'ordre d'affichage, les
    essentielles (montrées par défaut) d'abord ; chaque texte en a une. Sont
    essentiels les textes qui règlent le chat, pas les descriptions des
    outils ni de leurs paramètres."""
    alice, _, _ = admin_and_user(idp)
    listing = alice.get("/ui/prompts").json()
    labels = [c["label"] for c in listing["categories"]]
    assert labels == [label for label, _, _ in prompts.CATEGORIES]
    flags = [c["essential"] for c in listing["categories"]]
    assert flags == sorted(flags, reverse=True), "les essentielles d'abord"
    assert {p["category"] for p in listing["prompts"]} <= set(labels)
    by_key = {p["key"]: p for p in listing["prompts"]}
    for key, category in (("compact.preamble", "Compactage d'une conversation"),
                          ("messages.state", "État du moment"),
                          ("family.folder.state", "État du moment"),
                          ("family.linux.state_terminal", "État du moment"),
                          ("family.sql.guidance", "Consignes des familles d'outils"),
                          ("solution.guidance", "Consignes des familles d'outils"),
                          ("run_shell.failed", "Outils du navigateur"),
                          ("gemini_nano.protocol", "Gemini Nano"),
                          ("image_generation.upscale", "Agrandir une image"),
                          ("web_fetch.description", "Outils du proxy"),
                          ("run_sql.description", "Outils du navigateur"),
                          ("run_sql.param.sql", "Outils du navigateur"),
                          ("mcp_server.instructions", "Serveur MCP")):
        entry = by_key[key]
        essential = listing["categories"][labels.index(category)]["essential"]
        assert (entry["category"], entry["essential"]) == (category, essential), key


def test_chaque_cle_nommee_dans_le_code_est_au_catalogue_et_inversement():
    """Les clés écrites dans le code — du proxy, et de la page (qui n'a que
    celles que /ui/session lui donne) —, et celles qu'il DÉRIVE : la
    description de chaque outil natif du navigateur (`<nom>.description`,
    exigée), la consigne d'une famille native (`family.<clé>.guidance`, si
    elle en a une)."""
    named = set()
    for path in SRC.rglob("*.py"):
        named |= set(re.findall(r'prompts\.(?:text|ref|template)\(\s*"([^"]+)"', path.read_text("utf-8")))
    assert named, "aucune clé trouvée : le motif ne correspond plus au code"
    # La page : `prompt("…"` (lib/prompts.js) dans ses modules et ses
    # composants, hors des bibliothèques tierces.
    page = set()
    for path in (SRC / "ui" / "web" / "static").rglob("*"):
        if path.suffix in (".js", ".vue") and "vendor" not in path.parts:
            page |= set(re.findall(r'\bprompt\(\s*"([^"]+)"', path.read_text("utf-8")))
    assert page, "aucune clé de la page trouvée : le motif ne correspond plus au code"
    assert page == set(prompts.for_page()), "la page reçoit (/ui/session) les gabarits qu'elle remplit, eux seuls"
    named |= page
    named |= {f"{t.name}.description" for t in tools.PAGE if t.name in NATIVE}
    families = {f"family.{f.key}.guidance" for f in tools.FAMILIES}
    assert named - set(prompts.CATALOG) == set()
    assert set(prompts.CATALOG) - named - families == set()
