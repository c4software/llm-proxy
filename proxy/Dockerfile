# Contexte de build : la racine du dépôt (l'image embarque
# data/config.example.toml). À la main :
#   docker build -f proxy/Dockerfile .

# Les runtimes WASM des bacs du navigateur (PHP, SQLite, PostgreSQL…) : construits
# depuis proxy/wasm, versions et empreintes figées par package-lock.json.
FROM node:24-slim AS wasm
WORKDIR /wasm
COPY proxy/wasm/package.json proxy/wasm/package-lock.json ./
# La libc de l'image (Debian : glibc) dite à npm : sa détection échoue par
# moments dans un build, et npm saute alors les paquets natifs optionnels
# (le binaire de rolldown, que Vite exige).
RUN npm ci --no-audit --no-fund --libc=glibc
COPY proxy/wasm/build.mjs proxy/wasm/php.js proxy/wasm/sql.js proxy/wasm/pglite.js proxy/wasm/chart.js proxy/wasm/sucrase.js proxy/wasm/typescript.js proxy/wasm/xterm.js proxy/wasm/highlight.js proxy/wasm/abcjs.js ./
RUN node build.mjs /vendor

# La PAGE (web/static, composants .vue) construite par Vite → /llm_proxy/ui/web/dist.
# Une étape à part : changer la page ne reconstruit ni vendor/ ni la VM Linux.
FROM wasm AS page
COPY proxy/wasm/vite.config.mjs ./
COPY proxy/llm_proxy/ui/web/static/ /llm_proxy/ui/web/static/
RUN npx vite build && npx vite build --mode share

# La VM LINUX du navigateur (run_shell, panneau Terminal ; docs/linux.md) :
# le noyau Linux compilé en WebAssembly (unkernel) et une Alpine aarch64
# en lecture seule (linux.erofs). L'arborescence : l'Alpine d'unkernel,
# démarrée sous Node avec le réseau du build, y installe LINUX_PACKAGES
# (proxy/linux/tree.mjs).
FROM wasm AS linux-tree
# La page lit l'image à la demande : un paquet pèse sur l'image du proxy, et
# sur le téléchargement de ceux qui s'en servent (docs/linux.md, « Ajouter
# des paquets »). La description de run_shell (prompts/page.toml) les annonce.
ARG LINUX_PACKAGES="bash coreutils findutils grep sed gawk diffutils patch less tree file nano htop procps util-linux-misc \
 make bc jq sqlite git ripgrep curl openssl tzdata tar xz zstd zip unzip 7zip xmlstarlet poppler-utils \
 tcc tcc-libs-static musl-dev python3 py3-pandas py3-openpyxl py3-matplotlib py3-reportlab py3-pypdf \
 py3-yaml py3-beautifulsoup4 py3-jinja2 py3-dateutil py3-tabulate"
# Seuls le script et la configuration de l'invité : retoucher le pilote ou la
# vérification ne refait pas l'arborescence.
COPY proxy/linux/tree.mjs /linux/
COPY proxy/linux/guest/ /linux/guest/
RUN LINUX_PACKAGES="$LINUX_PACKAGES" node /linux/tree.mjs /guest

# L'image : mkfs.erofs avec zstd, la plus petite (celui d'Alpine est
# construit sans), étiquetée kwroot comme l'attend l'initramfs d'unkernel ;
# erofs-utils à la version de l'outillage d'unkernel.
FROM alpine:3.24.2 AS linux-erofs
ARG EROFS_UTILS_VERSION=1.9.4
ARG EROFS_UTILS_SHA256=7d135aa2550326a5acf20f53c518aea5a8900015ce50700044e40f818c31dd80
RUN apk add --no-cache build-base autoconf automake libtool pkgconf lz4-dev zstd-dev util-linux-dev zlib-dev curl \
 && cd /tmp && curl -fsSLo e.tgz "https://git.kernel.org/pub/scm/linux/kernel/git/xiang/erofs-utils.git/snapshot/erofs-utils-$EROFS_UTILS_VERSION.tar.gz" \
 && echo "$EROFS_UTILS_SHA256  e.tgz" | sha256sum -c \
 && tar xzf e.tgz && cd "erofs-utils-$EROFS_UTILS_VERSION" && ./autogen.sh && ./configure --with-libzstd --enable-lz4 \
 && make -j"$(nproc)" && make install && cd / && rm -rf /tmp/*
COPY --from=linux-tree /guest/ /guest/
RUN mkfs.erofs --quiet -Lkwroot -zzstd,level=19 -C262144 -Efragments --tar=f /guest/linux.erofs /guest/tree.tar \
 && rm /guest/tree.tar

# Ce que la page charge, l'image démarrée et vérifiée par le pilote
# (proxy/linux/image.mjs) → /vendor/linux.
FROM wasm AS linux
COPY --from=linux-erofs /guest/ /guest/
COPY proxy/linux/ /linux/
RUN node /linux/image.mjs /guest /vendor/linux

# Les seuls fichiers de la VM, pour proxy/linux/build.sh (docker build
# --target linux-vendor --output …).
FROM scratch AS linux-vendor
COPY --from=linux /vendor/linux/ /

FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# ffmpeg : `transcribe` convertit en WAV l'audio que le modèle ne lit
# pas ([tools.transcribe].convert) ; sans lui, ces fichiers sont refusés.
# L'onglet Musique convertit en MP3 le WAV du modèle de musique ; sans
# lui, aucune génération n'est lancée.
# upgrade : l'image python:3.13-slim n'est pas republiée à chaque correctif
# de sécurité Debian (zlib1g deb13u1 en novembre 2026) ; on les prend au build,
# comme l'exécuteur. git : l'outil repository, pour une source « git »
# (les forges passent par leur API d'archives).
# APT_REFRESH (la CI passe l'id du run) : cette couche n'est jamais reprise
# du cache gha, sinon un tag pourrait garder l'upgrade d'un build précédent.
ARG APT_REFRESH=0
RUN echo "apt $APT_REFRESH" \
 && apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends ffmpeg git \
 && rm -rf /var/lib/apt/lists/*

COPY proxy/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY proxy/main.py .
COPY proxy/llm_proxy/ llm_proxy/
COPY --from=linux /vendor/ llm_proxy/ui/web/static/vendor/
COPY --from=page /llm_proxy/ui/web/dist/ llm_proxy/ui/web/dist/
# Le modèle documenté seul : data/ est un volume ; sans config.toml, le
# proxy démarre en mode installation (/ui la génère).
COPY data/config.example.toml data/

# La version de l'image (le tag, sinon sha-xxxxxxx) et l'adresse de son
# dépôt (la CI les passe en --build-arg), affichées en bas du menu de /ui,
# la version en lien vers le dépôt. En dernier : la version change à
# chaque build sans invalider les couches au-dessus.
ARG VERSION=dev
ARG SOURCE=""
ENV LLM_PROXY_VERSION=$VERSION LLM_PROXY_SOURCE=$SOURCE

RUN useradd --create-home --uid 10001 appuser \
 && chown -R appuser:appuser /app/data
USER appuser

VOLUME ["/app/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status==200 else 1)"

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
