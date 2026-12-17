"""
La partition d'un morceau (ui/music.py), au format de YuE2. Ce n'est pas
tout l'ABC : un en-tête, puis deux voix, chacune à une note à la fois, par
groupes de une à quatre mesures,

    % verse
    V: Vocal
    "Bb"z3Bd2ff3dc3BB-|"Gm"B3z12z|
    V: Ins
    Z2|

`Z` à `Z4` : des mesures entières de silence ; `M:` et `K:` peuvent
précéder la musique d'un groupe.

`check` lit une partition écrite ailleurs (une autre IA, un éditeur), dit
ce qui gêne, et la réécrit à ce format si rien n'est à deviner.

`instrumental` : YuE2 écrit toujours une mélodie pour la voix chantée,
même sans paroles et avec « no vocals » dans le style ; jouée telle
quelle, elle est chantée. La mélodie passe à l'instrument, selon la
méthode des auteurs de YuE2 (skill yue2-music) : la voix chantée n'a plus
que ses accords et des silences. Cette fonction ne lit que le format
ci-dessus ; autre chose : ValueError, rien n'est deviné.
"""

import re
from fractions import Fraction
from math import lcm

_CHORD = r'"[^"\n]*"'
_FIELD = r"\[K:[^\]\n]{1,40}\]"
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


# ── une partition écrite ailleurs ───────────────────────────────────────

HEAD = ('V: Vocal clef=treble name="Vocal Melody" snm="Vocal"',
        'V: Ins clef=treble name="Ins Melody" snm="Inst."')
# Les parties que YuE2 écrit ; « pre-chorus » se cherche avant « chorus ».
PARTS = ("intro", "verse", "pre-chorus", "chorus", "bridge", "interlude", "outro")
_VOICES = {"Vocal": "chant", "Ins": "instrument"}
MAX_PROBLEMS = 20
MAX_BARS = 2000                 # par voix
_LENGTH = r"[0-9]{0,4}(?:/[0-9]{1,4}|/{1,4})?"
_TOKEN = re.compile(
    rf"(?P<keep>{_CHORD}|{_FIELD})|(?P<note>{_NOTE})(?P<length>{_LENGTH})(?P<tie>-?)"
    rf"|(?P<rest>[zx])(?P<pause>{_LENGTH})"
    # Ornements, liaisons d'expression, commentaire : sans effet, ôtés.
    r"|(?P<drop>\s+|![^!]*!|\+[^+]*\+|\{[^}]*\}|%.*|\((?![0-9])|[).~HLMOPSTuvy\\]|\$)")
_BARLINE = re.compile(rf"({_CHORD}|{_FIELD}|![^!]*!|%.*)|(:?\|[\]|]?:?|::)")


def _value(length: str) -> Fraction:
    """La durée ABC écrite après une note : « 3 », « 3/2 », « / », « // »."""
    num, slash, den = length.partition("/")
    if not slash:
        return Fraction(int(num or 1))
    halves = den.count("/")
    den = den.lstrip("/")
    den = int(den) if den else 2 ** (halves + 1)
    return Fraction(int(num or 1), den) if den else Fraction(0)


def _key(text: str) -> str | None:
    """La tonalité écrite comme YuE2 : « C major » → « C », « A min » → « Am »."""
    m = re.fullmatch(r"([A-G][#b]?)\s*(?:((?i:maj|min|ion|aeo|mix|dor|phr|lyd|loc))[A-Za-z]*|(m)|)"
                     r"(?:\s+clef=treble)?", text.strip())
    if m is None:
        return None
    mode = (m[2] or m[3] or "").lower()
    return m[1] + {"maj": "", "ion": "", "min": "m", "aeo": "m", "m": "m"}.get(mode, mode.title())


class _Reading:
    """La lecture d'une partition : ses mesures par voix, et ce qui gêne."""

    def __init__(self):
        self.problems: list[dict] = []
        self.blocked = False
        self.head: dict[str, str] = {}
        # Par voix : [mesure, ligne, métrique, champs M:/K: qui la précèdent].
        # Une mesure : None (silence entier) ou [texte, durée | None, liaison]….
        self.bars: dict[str, list] = {v: [] for v in _VOICES}
        self.parts: dict[int, str] = {}

    def say(self, text: str, line: int | None = None, fixable: bool = False) -> None:
        self.blocked = self.blocked or not fixable
        same = [p["text"] for p in self.problems if p["fixable"] == fixable]
        if len(same) < MAX_PROBLEMS and text not in same:
            self.problems.append({"line": line, "text": text, "fixable": fixable})

    def bar(self, text: str, n: int) -> list | None:
        """Les signes d'une mesure ; None : illisible (dit)."""
        out, at = [], 0
        while at < len(text):
            m = _TOKEN.match(text, at)
            if m is None:
                rest = text[at:at + 12]
                self.say("plusieurs notes à la fois (« [ »), une seule par voix" if rest[0] == "["
                         else "triolets et autres n-olets non gérés" if rest[0] == "("
                         else "rythme pointé (« > », « < ») non géré : écrire les durées" if rest[0] in "<>"
                         else f"signe illisible : {rest}", n)
                return None
            at = m.end()
            if m["drop"]:
                continue
            keep = m["keep"]
            if keep and keep[0] == '"' and "|" in keep:
                self.say(f"« | » dans un accord : {keep[:16]}", n)
                return None
            if keep and keep.startswith("[K:"):
                if (tone := _key(keep[3:-1])) is None:
                    self.say(f"tonalité illisible : {keep[:16]}", n)
                    return None
                keep = f"[K:{tone}]"
            length = None if keep else _value(m["length"] or m["pause"] or "")
            if length == 0:
                self.say("durée nulle", n)
                return None
            out.append([keep or m["note"] or "z", length, m["tie"] or ""])
        return out

    def music(self, voice: str, line: str, n: int, meter, fields: list) -> None:
        """Une ligne de musique, ajoutée à sa voix."""
        pieces, last = [], 0
        for m in _BARLINE.finditer(line):
            if m[1]:
                continue
            if ":" in m[2]:
                self.say("reprises (« |: :| ») non gérées : écrire les mesures en entier", n)
            pieces.append(line[last:m.start()])
            last = m.end()
        pieces.append(line[last:])
        for piece in pieces:
            whole = re.fullmatch(r"\s*[ZX]([1-9][0-9]{0,2})?\s*", piece)
            if whole:
                found = [None] * int(whole[1] or 1)
            else:
                bar = self.bar(piece, n)
                if not bar:
                    continue
                found = [bar]
            if len(self.bars[voice]) + len(found) > MAX_BARS:
                self.say(f"plus de {MAX_BARS} mesures", n)
                return
            for bar in found:
                self.bars[voice].append([bar, n, meter, fields])
                fields = []

    def read(self, score: str) -> None:
        voice, shared = None, False
        meter = None
        meters = dict.fromkeys(_VOICES)
        fields: dict[str, list] = {v: [] for v in _VOICES}
        waiting = []
        body = False
        for n, line in enumerate(score.split("\n"), 1):
            line = line.strip()
            if inline := re.match(r"\[V:\s*([^\]]*)\]\s*", line):
                if not body:
                    self.say("voix avant « K: » : l'en-tête se termine par la tonalité", n)
                    return
                voice, shared = self.voice(inline[1], n), False
                line = line[inline.end():]
            if not line:
                continue
            if line.startswith("%"):
                if body and (name := line.strip("% ").lower()):
                    waiting.append((name, n))
                    shared = True
                continue
            field = re.match(r"([A-Za-z]):(?![|:])\s*(.*)", line)
            if field is None:
                if voice is None:
                    self.say("musique sans voix : écrire « V: Vocal » ou « V: Ins » avant", n)
                    return
                # Un champ, une partie, s'attachent à la mesure qui suit :
                # attendus tant que la ligne n'en apporte pas.
                at, shared = len(self.bars[voice]), False
                self.music(voice, line, n, meters[voice], fields[voice])
                if len(self.bars[voice]) > at:
                    fields[voice] = []
                    for name, where in waiting:
                        self.part(name, at, where)
                    waiting = []
                continue
            key, value = field[1], field[2].split("%")[0].strip()
            if key == "V":
                if body:
                    voice, shared = self.voice(value, n), False
            elif key == "M":
                value = {"C": "4/4", "C|": "2/2"}.get(value, value)
                if not (m := re.fullmatch(r"([1-9][0-9]?)/(1|2|4|8|16)", value)):
                    self.say(f"métrique illisible : M:{value[:12]}", n)
                    return
                meter = Fraction(int(m[1]), int(m[2]))
                for v in _VOICES if shared or not body or voice is None else [voice]:
                    meters[v] = meter
                    if body:
                        fields[v].append(f"M:{value}")
                if not body:
                    self.head["M"] = value
            elif key == "K":
                if (tone := _key(value)) is None:
                    self.say(f"tonalité illisible : K:{value[:12]}", n)
                    return
                if not body:
                    self.head["K"], body = tone, True
                    continue
                for v in _VOICES if shared or voice is None else [voice]:
                    fields[v].append(f"K:{tone}")
            elif key in "wW":
                self.say("paroles dans la partition : ôtées, elles vont dans « Paroles »", n, True)
            elif key in "LQ" and body:
                self.say(f"« {key}: » ne peut pas changer en cours de morceau", n)
            elif key in "LQ":
                self.head[key] = value

    def voice(self, text: str, n: int) -> str | None:
        name = text.split()[0] if text.split() else ""
        for voice in _VOICES:
            if name.lower() == voice.lower():
                return voice
        self.say(f"voix inconnue : « {name[:20]} » (attendues : Vocal et Ins)", n)
        return None

    def part(self, name: str, at: int, n: int) -> None:
        known = next((p for p in PARTS if p in name), None)
        if known is None:
            self.say(f"partie inconnue : « {name[:40]} » devient « verse »", n, True)
        elif name != known:
            self.say("noms des parties à simplifier", n, True)
        self.parts.setdefault(at, known or "verse")

    def unit(self) -> int | None:
        """L'unité écrite (1/n), ou la première plus fine où toutes les
        durées sont entières : elles y sont alors converties."""
        default = "1/8" if Fraction(self.head["M"]) >= Fraction(3, 4) else "1/16"
        m = re.fullmatch(r"1/(1|2|4|8|16|32|64)", self.head.get("L", default).replace(" ", ""))
        if m is None:
            self.say(f"unité illisible : L:{self.head['L'][:12]}")
            return None
        was = int(m[1])
        notes = [t for v in self.bars.values() for bar, *_ in v for t in bar or () if t[1] is not None]
        # Le facteur qui rend toute durée entière ; une mesure entière est
        # elle aussi un nombre d'unités.
        meters = {b[2] for v in self.bars.values() for b in v}
        k = lcm(*{t[1].denominator for t in notes}, *{(x * was).denominator for x in meters})
        unit = was * k
        if k & (k - 1) or unit > 64:
            self.say("durées trop fines (moins d'une quadruple croche) ou hors des divisions par deux")
            return None
        if unit != was:
            self.say("durées fractionnaires, ou unité « L: » trop longue", None, True)
        for t in notes:
            t[1] = t[1] * unit / was
        return unit

    def durations(self, unit: int) -> None:
        """Chaque mesure à la durée de sa métrique, la même aux deux voix."""
        for voice, label in _VOICES.items():
            for k, (bar, n, meter, _) in enumerate(self.bars[voice], 1):
                if bar is None:
                    continue
                got, want = sum(t[1] or 0 for t in bar), meter * unit
                if got != want:
                    self.say(f"mesure {k} ({label}) : durée {got} au lieu de {want}", n)
        for k, (a, b) in enumerate(zip(*self.bars.values()), 1):
            if a[2] != b[2]:
                self.say(f"mesure {k} : les deux voix n'ont pas la même métrique", b[1])
                return

    def chords(self, unit: int) -> None:
        """Les accords de l'instrument passent à la voix, où YuE2 les
        écrit, au même temps : un silence de la voix est coupé pour les
        recevoir, une note chantée les reçoit à son début. Ceux d'une
        mesure où la voix a déjà les siens sont ôtés."""
        for sung, own in zip(self.bars["Vocal"], self.bars["Ins"]):
            put, at = [], 0
            for text, length, _ in own[0] or ():
                if text[0] == '"':
                    put.append((at, text))
                elif length is not None:
                    at += length
            if not put:
                continue
            own[0] = [t for t in own[0] if t[0][0] != '"']
            if any(t[0][0] == '"' for t in sung[0] or ()):
                self.say("accords aussi écrits sur l'instrument : ôtés, ceux de la voix restent", own[1], True)
                continue
            self.say("accords écrits sur l'instrument : ils vont sur la voix", own[1], True)
            out, at = [], 0
            for text, length, tie in sung[0] if sung[0] is not None else [["z", sung[2] * unit, ""]]:
                while length is not None and put and put[0][0] < at + length:
                    when, chord = put.pop(0)
                    if when > at and text == "z":
                        out.append(["z", when - at, ""])
                        length, at = length - (when - at), when
                    elif when > at:
                        self.say("accord avancé au début de la note chantée qui le couvre", own[1], True)
                    out.append([chord, None, ""])
                out.append([text, length, tie])
                at += length or 0
            sung[0] = out + [[chord, None, ""] for _, chord in put]

    def even(self) -> None:
        """La voix la plus courte, complétée par des silences."""
        sizes = {v: len(b) for v, b in self.bars.items()}
        if len(set(sizes.values())) == 1:
            return
        self.say(", ".join(f"{label} : {sizes[v]} mesures" for v, label in _VOICES.items())
                 + " ; la plus courte est complétée par des silences", None, True)
        size = max(sizes.values())
        longest = max(self.bars.values(), key=len)
        for bars in self.bars.values():
            for k in range(len(bars), size):
                fields = [f for f in longest[k][3]]
                bars.append([None, longest[k][1], longest[k][2], fields])

    def tempo(self) -> int | None:
        m = re.fullmatch(r'(?:"[^"]*"\s*)?(?:([1-9][0-9]?)/([1-9][0-9]?)\s*=\s*)?([0-9]{2,3})(?:\s*"[^"]*")?',
                         self.head.get("Q", ""))
        if m is None:
            self.say("tempo absent ou illisible : écrire par exemple « Q:1/4=90 » avant « K: »")
            return None
        bpm = round(int(m[3]) * Fraction(int(m[1] or 1), int(m[2] or 4)) * 4)
        if not 20 <= bpm <= 400:
            self.say(f"tempo hors de 20 à 400 noires par minute : {bpm}")
            return None
        return bpm

    def written(self, unit: int, tempo: int) -> str:
        out = ["X:1", "T:", f"M:{self.head['M']}", f"L:1/{unit}", f"Q:1/4={tempo}", *HEAD,
               f"K:{self.head['K']}"]
        size = len(self.bars["Vocal"])
        at = 0
        while at < size:
            if at in self.parts:
                out.append(f"% {self.parts[at]}")
            end = at + 1
            while end < min(at + 4, size) and end not in self.parts \
                    and not any(b[end][3] for b in self.bars.values()):
                end += 1
            for voice, bars in self.bars.items():
                out += [f"V: {voice}", *bars[at][3], self.line([b[0] for b in bars[at:end]])]
            at = end
        return "\n".join(out) + "\n"

    @staticmethod
    def line(bars: list) -> str:
        out, silent = [], 0
        for bar in [*bars, []]:
            if bar is None:
                silent += 1
                continue
            if silent:
                out.append(f"Z{silent if silent > 1 else ''}")
                silent = 0
            out.append("".join(text + ("" if length in (None, 1) else str(length)) + tie
                               for text, length, tie in bar))
        return "|".join(out)


def check(score: str, sung: bool) -> tuple[str | None, list[dict]]:
    """Une partition écrite ailleurs → (elle, au format de YuE2, ce qui
    gêne : {line, text, fixable}). `fixable` : le format le corrige ; un
    seul problème qui ne l'est pas, et la partition rendue est None. Sans
    problème, la partition est déjà bonne. `sung` faux : un instrumental,
    sa mélodie passe à l'instrument."""
    score = score.replace("\r\n", "\n").strip()
    got = _Reading()
    got.read(score)
    for key, what in (("M", "métrique absente : écrire par exemple « M:4/4 »"),
                      ("K", "tonalité absente : écrire par exemple « K:Am »")):
        if not got.head.get(key):
            got.say(what)
    if not got.blocked and not any(got.bars.values()):
        got.say("aucune note")
    if not got.blocked and (unit := got.unit()) is not None:
        got.durations(unit)
        got.even()
        got.chords(unit)
        tempo = got.tempo()
    if got.blocked:
        # Ce que le format ne corrigera qu'une fois le reste réglé, après.
        got.problems.sort(key=lambda p: p["fixable"])
        return None, got.problems[:MAX_PROBLEMS]
    out = got.written(unit, tempo)
    if not sung and any(b[0] and any(t[1] is not None and t[0] != "z" for t in b[0]) for b in got.bars["Vocal"]):
        got.say("la mélodie est sur la voix : un instrumental la ferait chanter", None, True)
        # Les changements de tonalité d'une mesure : en tête de ligne, ou dedans.
        keys = lambda bar: [f for f in bar[3] if f[0] == "K"] \
            + [t[0][1:-1] for t in bar[0] or () if t[0].startswith("[K:")]  # noqa: E731
        apart = next(((a if keys(a) else b)[1] for a, b in zip(*got.bars.values()) if keys(a) != keys(b)), None)
        if apart is not None:
            got.say("les deux voix changent de tonalité séparément : la mélodie ne peut pas passer à l'instrument", apart)
            got.problems.sort(key=lambda p: p["fixable"])
            return None, got.problems[:MAX_PROBLEMS]
        try:
            # Relue, pour la mise en page du modèle (silences regroupés).
            out = check(instrumental(out), False)[0] or out
        except ValueError as exc:
            got.say(str(exc))
            got.problems.sort(key=lambda p: p["fixable"])
            return None, got.problems[:MAX_PROBLEMS]
    if not got.problems and out.rstrip("\n") != score:
        got.say("mise en page différente de celle du modèle", None, True)
    return out, got.problems
