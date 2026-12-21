"""Contrôle du système de fichiers d'un bac : tout ce que l'outil promet
au modèle DE BASE est là et tourne. Lancé à la CONSTRUCTION de l'image (le
build échoue sinon), et relançable dans un vrai bac :

    exec(open("/usr/local/share/sandbox/check.py").read())

N'écrit que dans le dossier courant et /tmp, comme un programme du modèle.

Le bac de base est réduit : le shell, Python et ses bibliothèques de
données, Node.js, PHP, gcc (l'éditeur de liens de Rust, C et C++), et
mise / `devbox dev-env` pour le reste — qui
s'installe à la demande, quand la sortie vers les dépôts est ouverte :
rien de cela n'est contrôlé ici (pas de réseau au contrôle).
"""
import importlib
import os
import shutil
import subprocess
import sys
import tempfile

MODULES = ("numpy", "pandas", "scipy", "sympy", "sklearn", "networkx",
           "matplotlib", "seaborn", "PIL", "openpyxl", "docx", "pypdf",
           "reportlab", "tabulate", "yaml")
COMMANDS = ("sh", "bash", "timeout", "touch", "find", "tar", "sleep",
            "cat", "mkdir", "rm", "mv", "mktemp", "gzip",
            "python3", "pip", "node", "npm", "php", "composer",
            "jq", "sqlite3", "bc", "file", "zip", "unzip", "gawk",
            "cc", "gcc", "g++",
            "mise", "devbox", "dev-box-dev-env")

# Chaque interpréteur lit un programme sur son entrée standard, comme
# l'exécuteur le lui donne (sandbox.LANGS).
PROGRAMS = {
    "python3": (["python3", "-"], b"print(6 * 7)"),
    "node": (["node", "-"], b"console.log(6 * 7)"),
    "php": (["php"], b"<?php echo 6 * 7, \"\\n\";"),
    "bash": (["bash", "-s"], b"echo $((6 * 7))"),
}

failed = []
for name in MODULES:
    try:
        importlib.import_module(name)
    except Exception as exc:
        failed.append(f"module {name}: {type(exc).__name__}: {exc}")
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.plot([0, 1, 2], [0, 1, 4])
    plt.savefig("/tmp/_check.png")
    with open("/tmp/_check.png", "rb") as fh:
        assert fh.read(8) == b"\x89PNG\r\n\x1a\n"
except Exception as exc:
    failed.append(f"matplotlib → PNG: {type(exc).__name__}: {exc}")
for name in COMMANDS:
    if shutil.which(name) is None:
        failed.append(f"commande {name}: absente")

for name, (argv, program) in PROGRAMS.items():
    if shutil.which(argv[0]) is None:
        continue
    out = subprocess.run(argv, input=program, capture_output=True)
    if out.stdout.strip() != b"42":
        failed.append(f"{name} sur l'entrée standard: code {out.returncode}, "
                      f"{(out.stderr or out.stdout)[-200:]!r}")

# cc et g++ : un exécutable lié (cc est l'éditeur de liens de Rust), dans
# un dossier à soi : le contrôle se relance dans un bac, où /tmp reste.
COMPILED = {
    "cc": (["cc", "-x", "c"],
           b'#include <stdio.h>\nint main(void){printf("%d\\n",6*7);}'),
    "g++": (["g++", "-x", "c++"],
            b'#include <iostream>\nint main(){std::cout<<6*7<<std::endl;}'),
}
with tempfile.TemporaryDirectory(dir="/tmp") as build:
    for name, (argv, program) in COMPILED.items():
        if shutil.which(argv[0]) is None:
            continue
        binary = os.path.join(build, "main")
        try:
            run = subprocess.run([*argv, "-", "-o", binary], input=program,
                                 capture_output=True)
            if run.returncode == 0:
                run = subprocess.run([binary], capture_output=True)
            if run.returncode != 0 or run.stdout.strip() != b"42":
                failed.append(f"{name}: code {run.returncode}, "
                              f"{(run.stderr or run.stdout)[-200:]!r}")
        except OSError as exc:
            failed.append(f"{name}: {type(exc).__name__}: {exc}")

# `devbox dev-env` : le script de dev-box, sa bibliothèque et ses recettes
# se chargent (la liste ne télécharge rien).
if shutil.which("devbox"):
    out = subprocess.run(["devbox", "dev-env", "--list"], capture_output=True,
                         env={**os.environ, "HOME": "/tmp", "NO_COLOR": "1"})
    if out.returncode != 0 or b"java" not in out.stdout:
        failed.append(f"devbox dev-env --list: code {out.returncode}, "
                      f"{(out.stderr or out.stdout)[-300:]!r}")

if failed:
    sys.exit("bac à sable INCOMPLET :\n  " + "\n  ".join(failed))
print(f"bac à sable complet : Python {sys.version.split()[0]}, "
      f"{len(MODULES)} modules, {len(COMMANDS)} commandes, {', '.join(PROGRAMS)} sur l'entrée "
      f"standard, {', '.join(COMPILED)}, devbox dev-env prêt")
