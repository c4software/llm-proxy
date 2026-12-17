"""
La partition d'un morceau INSTRUMENTAL (ui/music.py). YuE2 écrit toujours
une mélodie pour la voix chantée, même sans paroles et avec « no vocals »
dans le style ; jouée telle quelle, elle est chantée. `instrumental` la
fait jouer par l'instrument, selon la méthode des auteurs de YuE2
(skill yue2-music) : la voix chantée n'a plus que ses accords et des
silences.

LE FORMAT est celui que YuE2 écrit, pas tout l'ABC : deux voix, par
groupes de une à quatre mesures,

    % verse
    V: Vocal
    "Bb"z3Bd2ff3dc3BB-|"Gm"B3z12z|
    V: Ins
    Z2|

`Z` à `Z4` : des mesures entières de silence ; `M:` et `K:` peuvent
précéder la musique d'un groupe. Autre chose : ValueError, rien n'est
deviné.
"""

import re

_CHORD = r'"[^"\n]*"'
_FIELD = r"\[K:[^\]\n]+\]"
_NOTE = r"(?:\^\^|__|\^|_|=)?[A-Ga-g][,']*"
_BAR = re.compile(rf"(?:{_CHORD}|{_FIELD}|{_NOTE}[0-9]*-?|z[0-9]*|\s)+")
# Un accord ou un champ, à laisser tels quels, ou une note et sa durée.
_PARTS = re.compile(rf"({_CHORD}|{_FIELD})|{_NOTE}([0-9]*)-?")
_REST = re.compile(r"Z([2-4])?")


def _bars(line: str) -> list[str]:
    """Les mesures d'une ligne de musique, les silences dépliés."""
    if not line.endswith("|"):
        raise ValueError(f"ligne de musique attendue : {line[:40]!r}")
    out = []
    for bar in line[:-1].split("|"):
        bar = bar.strip()
        if (rest := _REST.fullmatch(bar)) is not None:
            out += ["Z"] * int(rest.group(1) or 1)
        elif _BAR.fullmatch(bar):
            out.append(bar)
        else:
            raise ValueError(f"mesure illisible : {bar[:40]!r}")
    return out


def _sung(bar: str) -> bool:
    return any(m.group(1) is None for m in _PARTS.finditer(bar))


def _silent(bar: str) -> str:
    """La mesure, chaque note remplacée par un silence de sa durée."""
    return _PARTS.sub(lambda m: m.group(1) or "z" + m.group(2), bar)


def _unheld(bar: str) -> tuple[str, bool]:
    """La mesure, la note qu'elle tient de la précédente en silence (seule,
    elle perdrait son altération) ; et si elle est tenue au-delà. Cette
    note porte une altération, qui vaut pour la suite de la mesure : toute
    la mesure est en silence."""
    if bar[:1] in ("^", "_", "="):
        return _silent(bar), bar.endswith("-")
    held = True

    def part(m):
        nonlocal held
        if m.group(1) or not held:
            return m.group(0)
        held = m.group(0).endswith("-")
        return "z" + m.group(2)
    return _PARTS.sub(part, bar), held


def _moved(vocal: list[str], ins: list[str]) -> list[str]:
    """Les mesures de l'instrument : celles du chant là où il chante (sans
    ses accords, qui restent à leur voix), les siennes ailleurs. Une de
    ses notes tenue à travers le passage s'arrête à la mesure prise."""
    out = []
    orphan = False      # la mesure précédente tenait une note, perdue
    for k, (sung, own) in enumerate(zip(vocal, ins)):
        if _sung(sung):
            if re.findall(_FIELD, sung) != re.findall(_FIELD, own):
                raise ValueError("les deux voix changent de tonalité séparément")
            if k and not _sung(vocal[k - 1]):
                out[-1] = out[-1].removesuffix("-")
            out.append(re.sub(_CHORD, "", sung))
            orphan = own.endswith("-")
        else:
            if orphan:
                own, orphan = _unheld(own)
            out.append(own)
    return out


def instrumental(score: str) -> str:
    """La partition, la mélodie chantée passée à l'instrument."""
    lines = score.splitlines()
    places: dict[str, list[int]] = {"Vocal": [], "Ins": []}
    voice = None
    for n, line in enumerate(lines):
        if line in ("V: Vocal", "V: Ins"):
            voice = line[3:]
        elif voice is not None and not line.startswith(("M:", "K:")):
            places[voice].append(n)
            voice = None
    vocal = [_bars(lines[n]) for n in places["Vocal"]]
    ins = [_bars(lines[n]) for n in places["Ins"]]
    if not vocal or [len(g) for g in vocal] != [len(g) for g in ins]:
        raise ValueError("partition sans ses deux voix, mesure pour mesure")
    moved = iter(_moved([b for g in vocal for b in g], [b for g in ins for b in g]))
    for group, at_vocal, at_ins in zip(vocal, places["Vocal"], places["Ins"]):
        lines[at_vocal] = "|".join(map(_silent, group)) + "|"
        lines[at_ins] = "|".join(next(moved) for _ in group) + "|"
    return "\n".join(lines) + "\n"


def sections(score: str) -> str:
    """Les parties de la partition (`% verse`) en balises de paroles, sans
    un mot à chanter."""
    return "\n\n".join(f"[{line[2:].strip().title()}]" for line in score.splitlines()
                       if line.startswith("% "))
