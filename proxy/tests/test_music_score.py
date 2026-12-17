"""
La partition écrite hors du modèle (ui/music_score.check, POST
/ui/music/score) : ce qui gêne est dit, ce qui se corrige sans deviner est
réécrit au format de YuE2. La partition d'un instrumental est aussi
vérifiée dans test_music.py, par la génération.
"""

import pytest

from fakes import SCORE, login
from llm_proxy.ui import music, music_score

HEAD = "X:1\nM:4/4\nL:1/8\nQ:1/4=90\nK:C\n"
NATIVE = ("X:1\nT:\nM:4/4\nL:1/8\nQ:1/4=90\n" + "\n".join(music_score.HEAD) + "\nK:C\n")


def fixed(body: str, sung: bool = True, head: str = HEAD) -> str:
    """La partition remise au format, qui l'est alors pour de bon."""
    out, problems = music_score.check(head + body, sung)
    assert out is not None, problems
    assert problems and all(p["fixable"] for p in problems), problems
    assert music_score.check(out, sung) == (out, []), out
    return out


def refused(text: str) -> list[dict]:
    out, problems = music_score.check(text, True)
    assert out is None
    return [p for p in problems if not p["fixable"]]


def test_une_partition_du_modele_est_rendue_telle_quelle():
    """Rien à dire, rien de changé ; l'instrumental qu'il en fait se joue
    aussi. Une mise en page autre se dit, sans bloquer."""
    assert music_score.check(SCORE, True) == (SCORE, [])
    played = music_score.instrumental(SCORE)
    assert music_score.check(played, False)[0] is not None
    out = fixed(SCORE, sung=False, head="")
    assert music_score.check(out, False) == (out, [])
    for score in (SCORE.replace("V: Vocal\nM:3/4", "V: Vocal\nM:3/4\nV: Vocal"), SCORE.replace("T:", "T:Pluie")):
        out, problems = music_score.check(score, True)
        assert out is not None and [p["text"] for p in problems] == ["mise en page différente de celle du modèle"]


def test_la_mise_au_format_corrige_sans_deviner():
    """Lignes vides, espaces, double barre, voix écrites d'un bloc, noms de
    partie, accords sur l'instrument, voix trop courte, ornements."""
    got = fixed("""
% Intro - calm
V:Vocal
z8 | z8 |
V:Ins
"C"c4 "G"d4 | !f!c8 |

% The big Chorus
V:Vocal
"C"(c4 e4) | "F"f8 | "G"g8 | "C".c8 | "C"c8 ||
""")
    assert got == NATIVE + """% intro
V: Vocal
"C"z4"G"z4|z8|
V: Ins
c4d4|c8|
% chorus
V: Vocal
"C"c4e4|"F"f8|"G"g8|"C"c8|
V: Ins
Z4|
V: Vocal
"C"c8|
V: Ins
Z|
"""


def test_les_accords_de_l_instrument_vont_a_la_voix_au_meme_temps():
    """Un silence de la voix est coupé pour les recevoir ; une note qui
    couvre l'accord le reçoit à son début, et c'est dit."""
    got = fixed('V: Vocal\nz2c6|z8|"G"c8|\nV: Ins\n"C"e4"F"f4|"Am"a8|"D"d8|\n')
    assert '\n"C"z2"F"c6|"Am"z8|"G"c8|\nV: Ins\ne4f4|a8|d8|\n' in got
    texts = [p["text"] for p in music_score.check(HEAD + 'V: Vocal\nz2c6|z8|"G"c8|\nV: Ins\n"C"e4"F"f4|"Am"a8|"D"d8|', True)[1]]
    assert "accord avancé au début de la note chantée qui le couvre" in texts
    assert "accords aussi écrits sur l'instrument : ôtés, ceux de la voix restent" in texts


def test_un_changement_de_mesure_reste_a_sa_voix_et_a_sa_place():
    """Un champ précède la mesure qui suit, même après une ligne sans
    mesure ; écrit dans une voix, il n'atteint pas l'autre."""
    got = fixed("V: Vocal\n% verse\nc8|\nK:G\n!f!\nd8|\nV: Ins\n% verse\ne8|\nf8|\n")
    assert got.endswith("% verse\nV: Vocal\nc8|\nV: Ins\ne8|\nV: Vocal\nK:G\nd8|\nV: Ins\nf8|\n"), got


def test_un_commentaire_ne_fait_pas_de_mesure():
    got = fixed("V: Vocal\nc8 | % fin | d8\n")
    assert "\nc8|\nV: Ins\nZ|\n" in got


def test_les_durees_fractionnaires_changent_d_unite():
    got = fixed("V: Vocal\nc/d/e3/2f/g4z|\nV: Ins\nZ|\n")
    assert "\nL:1/16\n" in got and "\ncde3fg8z2|\n" in got


def test_la_melodie_d_un_instrumental_passe_a_l_instrument():
    body = 'V: Vocal\n"C"c4e4|\nV: Ins\nZ|\n'
    assert music_score.check(NATIVE + body, True) == (NATIVE + body, [])
    assert '\nV: Vocal\n"C"z4z4|\nV: Ins\nc4e4|\n' in fixed(body, sung=False, head=NATIVE)


def test_la_tonalite_et_le_tempo_s_ecrivent_comme_le_modele():
    for written, want in {"C major": "C", "Cmaj": "C", "A minor": "Am", "Emin": "Em", "F#m": "F#m",
                          "Bb clef=treble": "Bb", "A MINOR": "Am", "D dorian": "DDor", "G Mixolydian": "GMix"}.items():
        got = fixed("V: Vocal\nc8|\n", head=HEAD.replace("K:C", "K:" + written))
        assert f"\nK:{want}\n" in got, written
    assert "\nc4[K:Am]e4|\n" in fixed("V: Vocal\nc4[K:A minor]e4|\n")
    for written, want in {"76": 76, "1/8=152": 76, '"Lent" 1/4=60': 60, "3/8=40": 60}.items():
        got = fixed("V: Vocal\nc8|\n", head=HEAD.replace("1/4=90", written))
        assert f"\nQ:1/4={want}\n" in got, written


def test_ce_qui_ne_se_corrige_pas_est_dit_avec_sa_ligne():
    """La partition n'est alors pas rendue."""
    cases = {"c4e2|": "durée 6 au lieu de 8", "[CEG]8|": "plusieurs notes", "(3cdec6|": "n-olets",
             "c>dc6|": "rythme pointé", "|:c8:|": "reprises", "c0c8|": "durée nulle", "c8?|": "illisible",
             "c//2c6z|": "illisible", "Z0|": "illisible", "c4[K:H]c4|": "tonalité illisible",
             '"C|G"c8|': "dans un accord"}
    for bar, want in cases.items():
        got = refused(HEAD + "V: Vocal\nc8|\nV: Ins\n" + bar)
        assert [(p["line"], want in p["text"]) for p in got] == [(9, True)], (bar, got)
    for text, want in {HEAD: "aucune note", HEAD + "c8|": "sans voix", HEAD + "V: Flute\nc8|": "voix inconnue",
                       "X:1\n[V: Vocal] c8|\nM:4/4\nK:C\n": "voix avant « K: »",
                       **{HEAD.replace("K:C", "K:" + k) + "V: Ins\nc8|": "tonalité illisible"
                          for k in ("H", "CM", "BB", "C clef=bass", "C transpose=-2")},
                       HEAD.replace("1/4=90", "1/4=00") + "V: Ins\nc8|": "tempo hors",
                       HEAD.replace("M:4/4\n", "") + "V: Ins\nc8|": "métrique absente",
                       HEAD.replace("Q:1/4=90\n", "") + "V: Ins\nc8|": "tempo absent"}.items():
        texts = [p["text"] for p in refused(text)]
        assert any(want in t for t in texts), (text, texts)
    # Ce qui bloque passe devant ce que le format corrigerait.
    parts = "".join(f"% p{k}\nV: Vocal\nc8|\nV: Ins\nZ|\n" for k in range(25))
    out, problems = music_score.check(HEAD + parts + "V: Vocal\n[K:G]c8|\nV: Ins\nZ|\n", False)
    assert out is None and not problems[0]["fixable"], problems[:2]
    # Un instrumental ne déplace pas la mélodie d'une tonalité à l'autre.
    out, problems = music_score.check(HEAD + "V: Vocal\nc8|\nK:G\nf8|\nV: Ins\ne8|\ne8|\n", False)
    assert out is None and problems[0] == {"line": 9, "fixable": False,
        "text": "les deux voix changent de tonalité séparément : la mélodie ne peut pas passer à l'instrument"}
    out, problems = music_score.check(HEAD + "V: Vocal\nz8|f8|\nV: Ins\n[K:G]e8|e8|\n", False)
    assert out is None and problems[0]["text"].startswith("les deux voix changent de tonalité"), problems


def test_une_partition_demesuree_est_refusee_sans_etre_depliee():
    got = refused(HEAD + "V: Vocal\n" + "Z999|" * 11_000)
    assert [p["text"] for p in got] == [f"plus de {music_score.MAX_BARS} mesures"]


# ── la route ────────────────────────────────────────────────────────────

def test_la_route_rend_la_partition_et_ce_qui_gene(ui, monkeypatch):
    monkeypatch.setattr(music, "MODEL", "silentchuck/yue2-3b")
    login(ui)
    post = ui.client.post
    url, body = "/ui/music/score", {"score": HEAD + "V: Vocal\nc8 |", "sung": True}
    good, bad, *others = [post(url, json=body),
                          post(url, json={**body, "score": HEAD + "V: Vocal\nc4|"}),
                          post(url, json={"score": body["score"]}),
                          post(url, json={**body, "score": "x" * (music.MAX_SCORE_CHARS + 1)}),
                          post(url, content="{}", headers={"content-type": "text/plain"})]
    monkeypatch.setattr(music, "MODEL", "")
    others.append(post(url, json=body))
    assert good.status_code == 200 and good.json()["score"] == NATIVE + "V: Vocal\nc8|\nV: Ins\nZ|\n"
    assert bad.status_code == 200 and bad.json()["score"] is None
    assert bad.json()["problems"][0] == {"line": 7, "text": "mesure 1 (chant) : durée 4 au lieu de 8",
                                         "fixable": False}
    assert [r.status_code for r in others] == [400, 400, 415, 404]
