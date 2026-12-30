"""Le graphe des connaissances, calculé à la lecture.

Les notes de `memory` citent une autre note avec `[[cible]]` ou
`[[cible|texte affiché]]`, et une solution avec `[[solution:<identifiant>]]`.
Aucune table de liens n'est écrite : le graphe est reconstruit depuis les
contenus et les corrections gardées, pour le seul client qui le demande.

La syntaxe ignore les blocs de code clôturés et les passages de code en
ligne. Une cible sans extension peut désigner un fichier ; si plusieurs
fichiers la désignent, elle est ambiguë au lieu d'en choisir un au hasard.
"""

import posixpath
import re

from ..storage import memories
from ..storage import solutions as solution_store

# Les lignes ajoutées à `memory view` sont bornées, en-têtes compris.
MAX_LINK_LINES = 40
_LINK = re.compile(r"\[\[([^\[\]\r\n]+)\]\]")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_CODE_BREAK = re.compile(r"\0|\r?\n[^\S\r\n]*\r?\n")
_BACKTICK_RUN = re.compile(r"`+")


def _blank(chars, masked, start, end):
    """Masque un intervalle sans effacer les sauts de ligne."""
    for i in range(start, end):
        if not masked[i] and chars[i] not in "\r\n":
            chars[i] = " "
            masked[i] = 1


def _without_code(content: str) -> str:
    """Garde le texte hors code, à la même longueur que `content`.

    Les blocs clôturés sont masqués ligne par ligne. Pour le code en ligne,
    les runs sont appariés dans chaque segment : une ligne vide ou un bloc
    clôturé termine le segment. Le prochain run de même longueur est précalculé
    à rebours, donc l'analyse reste linéaire même avec de nombreux accents.
    """
    chars = list(content)
    masked = bytearray(len(content))
    offset = 0
    fence = None
    for line in content.splitlines(keepends=True):
        end = offset + len(line)
        body = line.rstrip("\r\n")
        if fence is not None:
            _blank(chars, masked, offset, end)
            marker = re.match(r"^ {0,3}(`{3,}|~{3,})[ \t]*$", body)
            if marker and marker.group(1)[0] == fence[0] \
                    and len(marker.group(1)) >= fence[1]:
                fence = None
            offset = end
            continue
        opening = _FENCE.match(body)
        if opening:
            fence = (opening.group(1)[0], len(opening.group(1)))
            _blank(chars, masked, offset, end)
        offset = end

    # Un sentinel distingue les blocs déjà masqués des accents ordinaires.
    # Il ne sert qu'à la recherche ; `chars` conserve le texte masqué en blanc.
    search = chars.copy()
    for i, value in enumerate(chars):
        if masked[i] and value not in "\r\n":
            search[i] = "\0"
    text = "".join(search)
    segments = []
    start = 0
    for match in _CODE_BREAK.finditer(text):
        if start < match.start():
            segments.append((start, match.start()))
        start = match.end()
    if start < len(text):
        segments.append((start, len(text)))

    for start, end in segments:
        runs = [(start + match.start(), start + match.end())
                for match in _BACKTICK_RUN.finditer(text[start:end])]
        next_same = [None] * len(runs)
        last = {}
        for i in range(len(runs) - 1, -1, -1):
            length = runs[i][1] - runs[i][0]
            next_same[i] = last.get(length)
            last[length] = i
        i = 0
        while i < len(runs):
            close = next_same[i]
            if close is None:
                i += 1
                continue
            _blank(chars, masked, runs[i][0], runs[close][1])
            i = close + 1
    return "".join(chars)


def _citations(content: str) -> list[str]:
    """Les cibles citées, dans l'ordre, sans doublon de texte brut."""
    found = []
    seen = set()
    for match in _LINK.finditer(_without_code(content)):
        target = match.group(1).split("|", 1)[0].strip()
        if not target:
            continue
        solution = target.casefold().startswith("solution:")
        key = ("solution:" if solution else "note:") + target.casefold()
        if key in seen:
            continue
        seen.add(key)
        found.append(target)
    return found


def _relative(target: str):
    """Le chemin relatif d'une cible de note, ou None hors /memories."""
    raw = target.strip()
    explicit = raw.casefold().startswith("/memories/") or "/" in raw
    if raw.casefold().startswith("/memories/"):
        raw = raw[len("/memories/"):]
    elif raw.startswith("/"):
        return None, explicit
    if ".." in raw.split("/"):
        return None, explicit
    raw = raw.replace("//", "/")
    norm = posixpath.normpath(raw)
    if norm in ("", ".", "..") or norm.startswith("../") or norm.startswith("/"):
        return None, explicit
    return norm, explicit


def _matches_note(target: str, notes: list[dict]):
    """Les notes désignées par une cible, sans choix implicite.

    Le nom exact passe avant la comparaison du nom sans sa dernière
    extension. Ainsi `v1.2` trouve `v1.2.md`, mais `notes` ne trouve pas
    `notes.2026.md`.
    """
    relative, explicit = _relative(target)
    if relative is None:
        return []
    wanted = relative.casefold()
    exact, extended = [], []
    for note in notes:
        path = note["path"][len(memories.ROOT) + 1:].casefold()
        candidate = path if explicit else path.rsplit("/", 1)[-1]
        if candidate == wanted:
            exact.append(note)
        elif posixpath.splitext(candidate)[0] == wanted:
            extended.append(note)
    matches = exact or extended
    return sorted(matches, key=lambda note: note["path"].casefold())


def _missing_id(target: str, solution: bool = False) -> str:
    relative, _ = _relative(target) if not solution else (None, False)
    if solution:
        return "missing:solution:" + target.split(":", 1)[1].strip().casefold()
    if relative is None:
        relative = target.strip().lstrip("/").casefold()
    else:
        relative = relative.casefold()
    # Les notes sont des Markdown : `zeta`, `zeta.md` et leur chemin absolu
    # complet désignent la même cible absente.
    if relative.endswith(".md"):
        relative = relative[:-3]
    return "missing:note:" + relative


def graph(owner: str, memory_enabled: bool = True, solutions_enabled: bool = True, *,
          notes: list[dict] | None = None, saved: list[dict] | None = None) -> dict:
    """Le graphe public d'un client : nœuds et liens, jamais de contenu.

    `memory_enabled` et `solutions_enabled` retirent entièrement l'outil
    désactivé. Les identifiants de solutions d'un autre client ne sont pas
    lus : ils deviennent des cibles manquantes. `notes` et `saved` permettent
    à `view_links` de réutiliser un instantané déjà lu.
    """
    if notes is None:
        notes = memories.contents(owner) if memory_enabled else []
    if saved is None:
        saved = solution_store.graph_entries(owner) if solutions_enabled else []
    solution_by_id = {s["id"].casefold(): s for s in saved}
    missing = {}
    links = []
    link_keys = set()

    def add_missing(target: str, is_solution: bool = False, candidates=None):
        mid = _missing_id(target, is_solution)
        if mid not in missing:
            node = {"id": mid, "kind": "missing", "name": target,
                    "target": target, "ambiguous": bool(candidates)}
            if candidates:
                node["candidates"] = list(candidates)
            missing[mid] = node
        return mid

    def add_link(source: str, target: str, kind: str, candidates=None):
        key = (source, target, kind)
        if key in link_keys:
            return
        link_keys.add(key)
        link = {"source": source, "target": target, "kind": kind}
        if candidates:
            candidates = sorted(set(candidates), key=str.casefold)
            link["candidates"] = candidates
            link["ambiguous"] = True
            # Une cible ambiguë peut être rencontrée par plusieurs notes ;
            # les candidats sont les mêmes, mais on les garde sur le nœud.
            node = missing.get(target)
            if node is not None and not node.get("candidates"):
                node["candidates"] = candidates
                node["ambiguous"] = True
        links.append(link)

    for note in notes:
        source = "note:" + note["path"]
        for target in _citations(note["content"]):
            is_solution = target.casefold().startswith("solution:")
            if is_solution and not solutions_enabled:
                continue
            if is_solution:
                sid = target.split(":", 1)[1].strip()
                if not sid:
                    continue
                saved_solution = solution_by_id.get(sid.casefold())
                if saved_solution is not None:
                    add_link(source, "solution:" + saved_solution["id"], "solution")
                else:
                    mid = add_missing(target, True)
                    add_link(source, mid, "missing")
                continue

            matches = _matches_note(target, notes)
            if len(matches) == 1:
                destination = matches[0]
                if destination["path"].casefold() == note["path"].casefold():
                    continue
            elif len(matches) > 1:
                candidates = [note_["path"] for note_ in matches]
                mid = add_missing(target, candidates=candidates)
                add_link(source, mid, "ambiguous", candidates)
                continue
            else:
                mid = add_missing(target)
                add_link(source, mid, "missing")
                continue
            add_link(source, "note:" + destination["path"], "note")

    # Une correction ne peut pointer que vers une solution du même client.
    for saved_solution in saved:
        replaced = saved_solution["replaces"].casefold()
        destination = solution_by_id.get(replaced)
        if destination is not None and \
                destination["id"].casefold() != saved_solution["id"].casefold():
            add_link("solution:" + saved_solution["id"],
                     "solution:" + destination["id"], "correction")
    # Les notes précèdent les manquants et les solutions ; le tri final
    # rend la réponse stable malgré l'ordre des requêtes SQL.
    note_nodes = [{"id": "note:" + n["path"], "kind": "note", "name": n["path"],
                   "path": n["path"]} for n in sorted(notes, key=lambda n: n["path"].casefold())]
    missing_nodes = sorted(missing.values(), key=lambda n: n["id"])
    solution_nodes = [{"id": "solution:" + s["id"], "kind": "solution",
                       "name": s["title"], "solution": s["id"]}
                      for s in sorted(saved, key=lambda s: s["id"].casefold())]
    nodes = [*note_nodes, *missing_nodes, *solution_nodes]
    links.sort(key=lambda link: (link["source"].casefold(), link["target"].casefold(),
                                 link["kind"]))
    return {"nodes": nodes, "links": links}


def _bounded(lines: list[str]) -> list[str]:
    if len(lines) <= MAX_LINK_LINES:
        return lines
    if "Backlinks:" in lines:
        # Ne pas sacrifier les rétroliens devant une longue liste sortante.
        split = lines.index("Backlinks:")
        outgoing, backlinks = lines[2:split], lines[split + 1:]
        per_section = (MAX_LINK_LINES - 4) // 2
        return ["[Links]", "Outgoing:", *outgoing[:per_section],
                "Backlinks:", *backlinks[:per_section], "[Links truncated]"]
    omitted = len(lines) - MAX_LINK_LINES + 1
    return lines[:MAX_LINK_LINES - 1] + [f"[Links truncated: {omitted} more lines]"]


def view_links(owner: str, path: str, solutions_enabled: bool,
               content: str | None = None) -> str:
    """Le suffixe de `memory view`, ou une chaîne vide sans lien.

    Les cibles résolues sont des chemins ; les cibles manquantes, ambiguës
    et les solutions restent explicitement signalées. Les rétroliens ne
    comptent que les liens réellement résolus vers la note.
    """
    if content is None:
        content = memories.read(owner, path)
    paths, linked = memories.contents_for_graph(owner)
    by_path = {note["path"]: note["content"] for note in linked}
    if content is not None:
        by_path[path] = content
    notes = [{"path": path_, "content": by_path.get(path_, "")} for path_ in paths]
    saved = solution_store.graph_entries(owner) if solutions_enabled else []
    data = graph(owner, True, solutions_enabled, notes=notes, saved=saved)
    current = "note:" + path
    nodes = {node["id"]: node for node in data["nodes"]}
    outgoing = [link for link in data["links"] if link["source"] == current]
    backlinks = [link for link in data["links"]
                 if link["target"] == current and link["source"].startswith("note:")]
    if not outgoing and not backlinks:
        return ""
    lines = ["[Links]", "Outgoing:"]
    if not outgoing:
        lines.append("  none")
    for link in outgoing:
        target = nodes[link["target"]]
        if link["kind"] == "note":
            lines.append("  " + target["path"])
        elif link["kind"] == "solution":
            lines.append("  solution: " + target["solution"])
        elif link["kind"] == "ambiguous":
            lines.append(f"  ambiguous: {target['target']} "
                         f"({len(target.get('candidates', []))} candidates)")
        elif link["target"].startswith("missing:solution:"):
            lines.append("  missing solution: " + target["target"].split(":", 1)[1])
        else:
            lines.append("  missing: " + target["target"])
    lines.append("Backlinks:")
    if not backlinks:
        lines.append("  none")
    for link in backlinks:
        source = nodes[link["source"]]
        lines.append("  " + source["path"])
    return "\n" + "\n".join(_bounded(lines))
