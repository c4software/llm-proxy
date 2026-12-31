# Architecture

Structure du dépôt, dépendances entre paquets et traitement d'une requête.

## Le dépôt

La racine contient les fichiers d'orchestration et les dossiers des
composants. Le proxy et ses services sont séparés par domaine, avec leurs
images et leurs tests.

```text
llm-proxy/
├── docker-compose.yml                    pile de base : le proxy et SearXNG
├── docker-compose.override.example.yml   le facultatif : exécuteur de code, adaptations à la machine
├── .env.example                          les secrets
├── data/       configuration et statistiques du déploiement (non versionnées),
│               config.example.toml, le modèle
├── docs/       la documentation et ses captures
├── proxy/      le proxy : Dockerfile, requirements*.txt, main.py, llm_proxy/, tests/,
│               wasm/ (l'outillage Node de la page : build Vite, tests, types, runtimes des bacs),
│               linux/ (la VM Linux du navigateur : image Alpine, pilote)
├── services/   les services tiers de la pile
│   ├── executor/   l'exécuteur de code : Dockerfile, executor/, sandbox/, tests/
│   └── searxng/    settings.yml, monté dans l'image officielle
└── bench/      les bancs de vrais clients, en conteneurs jetables
```

Commandes de développement :

- `proxy/` : `pytest`, `uvicorn main:app` ;
- `proxy/wasm/` :
  - `npm ci && npm run build` écrit les runtimes des bacs dans
    `llm_proxy/ui/web/static/vendor/`, puis construit la page (Vite) dans
    `llm_proxy/ui/web/dist/`, que le proxy sert ; tous deux non versionnés,
    l'image les construit elle-même ;
  - `npm run dev` sert la page sur `http://localhost:5173/ui/static/`, avec
    rechargement à chaud des `.vue`, et relaie le reste (`/ui/…`, `/v1/…`,
    `/hooks/…`, `/share/…`, `/healthz`) au proxy local (`LLM_PROXY_URL`,
    `http://127.0.0.1:8000` par défaut) ;
  - `npm run check` vérifie les types du code de la page (`vue-tsc`,
    `checkJs: true`), le registre de ses outils, ses tests (Vitest,
    `wasm/tests/`) et son build, dans un dossier temporaire — aussi lancé
    par pytest ;
- `proxy/linux/build.sh` : la VM Linux du navigateur, par Docker, dans
  `vendor/linux/` (voir [La VM Linux](linux.md)) ;
- `services/executor/` : `pytest` ;
- `bench/`, qui a son propre compose : `docker compose run --rm <client>`.

`docker compose` se lance depuis la racine. L'image du proxy s'y
construit aussi (`context: .`, `dockerfile: proxy/Dockerfile`), car elle
embarque `data/config.example.toml`.

`data/` est le seul dossier écrit à l'exécution (`config.toml`,
`stats.db`, bases SQLite). C'est le volume à monter.

## Le relais

Le relais traite les requêtes selon les étapes suivantes.

1. **`Call`** porte le backend, le modèle demandé, l'endpoint et le dialecte
   du client. Il écrit une seule ligne de statistiques, quelle que soit
   l'issue, et construit les erreurs au format attendu : `{"error": {…}}` ou
   `{"type": "error", …}` pour Anthropic.
2. **Porte (`gate`).** `share_gate` applique d'abord le partage équitable :
   un client qui dépasse sa part attend qu'elle se libère. Pour un backend
   `quotas = true`, `QuotaState` (`quotas.py`) réserve ensuite une place et la
   range dans `Call.tickets`. Après la réponse, la fenêtre est recalée sur
   l'`usage` réel. Le flux de `/v1/messages` (`pinged_stream`) ne renvoie pas
   une réponse HTTP par `gate` ; il applique les mêmes attentes et envoie des
   événements `event: ping`.
3. **Relais (`forward`).** Le proxy transmet la requête au backend. Le flux
   de réponse est traité par des composants qui l'observent ou le
   transforment :
   - `stats.UsageCollector` laisse passer le flux et lit l'`usage` ;
   - `chat_api.Translator` traduit les outils hébergés pour `/v1/chat/completions` ;
   - `anthropic_api.Translator` convertit le flux pour un client Anthropic ;
   - `responses_api.Translator` convertit le flux pour un client Responses.

   Les trois traducteurs héritent de `surfaces/robinet.py`, qui gère le
   découpage SSE, l'usage du dernier tour et l'agrégation des tours. Si
   l'upstream interrompt le flux, leur méthode `fail` (ou un chunk d'erreur
   en relais direct) renvoie une erreur et compte `502`. Si le client ferme
   la connexion pendant la réponse, le code `499` est compté avec les tokens
   déjà générés. Certains clients ferment la connexion dès la fin de la
   réponse, avant que l'upstream ait clos son flux : ce n'est pas compté
   `499` (`complete` du robinet : `[DONE]` vu par `UsageCollector`, réponse
   close par un traducteur).
4. **Outils hébergés.** Les traducteurs partagent le contrat `pending`,
   `resolve`, `next_turn`, `finalize`, `fail`. `hosted_loop` exécute les
   outils et relance le backend pour les trois surfaces.
   `endpoints.start_hosted` ouvre le premier tour et sélectionne le relais
   d'erreur, le flux ou la réponse JSON complète (`relaying.drain` arrête la
   boucle si le client se déconnecte).

`gate` et `forward` servent toutes les routes ; seul `pinged_stream` a
son propre chemin, sur les mêmes attentes.

### Sens des dépendances

`core/` ne dépend de rien d'autre du proxy, et `prompts/` uniquement de
`core/`. Puis, de bas en haut : `access/` et `storage/` ; `upstream/` (les
backends) ; `tools/` (qui appellent des backends) ; `surfaces/` et
`exposure/` ; `ui/`. Un paquet n'importe que des paquets plus bas. Écarts
assumés : les échanges latéraux entre `access/` et `storage/` (`auth` pose
`stats.CLIENT` et reconnaît les liens `files`, `oidc` lit `files.PUBLIC_URL`,
`backup` sauvegarde `accounts`), et `surfaces/endpoints` lit `ui/page_tools`,
une feuille qui ne dépend que de `core/` (les outils de la page refusés par
la configuration).

### Un seul processus

Les fenêtres du partage équitable et des limiteurs, les mémoires de résultats,
les fichiers rendus et les caches résident dans la mémoire du processus. Un
répertoire de données ne peut donc être utilisé que par un processus.
`startup.single_process` prend un verrou exclusif sur `stats.db.lock` ; un
second processus (`--workers`, `WEB_CONCURRENCY`) s'arrête au démarrage. La
configuration est lue à l'import et stockée dans des constantes de module.
`core/reload.py` recharge à chaud une liste blanche (`SAFE`) par signal SIGHUP
ou `POST /ui/config/reload`. Le rechargement réévalue les expressions
d'origine dans le code source et met à jour leurs copies (`from … import`).
Les autres réglages nécessitent un redémarrage.

## Fichiers

### Racine, données, services

| Fichier | Rôle |
|---|---|
| `AGENTS.md` | Les règles pour qui modifie le dépôt (agent ou personne) : code, documentation, tests (`CLAUDE.md` y renvoie) |
| `docker-compose.yml` | La pile de base, versionnée : le proxy et SearXNG |
| `docker-compose.override.example.yml` | Modèle de `docker-compose.override.yml` (non versionné, fusionné par Compose) : l'exécuteur et son réseau interne, les adaptations à la machine. Voir [Le compose de base et son override](execution-de-code.md#le-compose-de-base-et-son-override) |
| `data/config.example.toml` | Modèle de configuration documenté : chaque réglage, sa valeur par défaut |
| `docs/outils.md` | Le contrat des outils hébergés, et comment en écrire un |
| `services/executor/` | L'exécuteur de code : `entrypoint.sh`, `containers/` (podman sans root), `executor/` (`sandbox.py` : un bac par conversation, `server.py` : l'API, `validate.py`, `egress.py` : la sortie réseau, CONNECT:443 sur liste), `sandbox/` (contenu d'un bac : `check.py`, `forward.py`), `tests/` (faux podman) |
| `services/searxng/settings.yml` | Réglages de SearXNG : ses défauts plus le format JSON. Monté en lecture seule |
| `bench/` | Validation avec de vrais clients en conteneurs jetables, scénarios PASS/FAIL. Voir [bench/README.md](../bench/README.md) |

### Le proxy : l'image et l'assemblage

| Fichier | Rôle |
|---|---|
| `proxy/Dockerfile` | L'image du proxy. Contexte de build à la racine (`docker build -f proxy/Dockerfile .`), borné par `.dockerignore` |
| `proxy/requirements.txt`, `requirements-dev.txt` | Dépendances du proxy ; celles de ses tests |
| `proxy/main.py` | Point d'entrée (`uvicorn main:app`), trois lignes |
| `proxy/tests/` | Tests du proxy, sans réseau (`cd proxy && pytest`, `pytest.ini`) |
| `extension.py` | Le contrat public des extensions : réexporte `Tool`, `BrowserTool`, `Family`, `Result`, `Call`, `ToolError`, `Offer`, `Runs`… et `net.download`, `net.post` ; `settings(nom)`, `logger(nom)`, `API` |
| `app.py` | L'application FastAPI : routes et middlewares, catch-all en dernier |
| `startup.py` | Démarrage et arrêt : stats, clients upstream, partage équitable, serveurs MCP, journal, limites des backends à quotas |

Le code applicatif se trouve dans `proxy/llm_proxy/`, réparti en paquets par
domaine. Chaque paquet possède un `__init__.py` qui décrit son rôle. Les
chemins ci-dessous sont relatifs à `proxy/llm_proxy/`.

Les modules les plus volumineux sont divisés en sous-modules. Leur
`__init__.py` réexporte les symboles utilisés par le reste du proxy ; les
appels passent par le paquet, par exemple `responses_api.to_chat`. Les tests
qui remplacent un réglage de paquet utilisent `fakes.everywhere()` pour
remplacer aussi les copies importées dans ses sous-modules.

### `core/` : le noyau

| Fichier | Rôle |
|---|---|
| `core/cron.py` | Cron à cinq champs et fuseau IANA : prochaine occurrence, changements d'heure |
| `core/config.py` | Lecture de `data/config.toml` : `${VAR}`, accès typés ; absent, le mode installation (`SETUP`) |
| `core/settings.py` | La table `[proxy]` en constantes typées |
| `core/httputil.py` | Forme des erreurs (OpenAI ou Anthropic), reconnaissance d'un contexte plein (`context_full`), lecture des corps JSON, en-têtes propres d'un backend (`backend_headers`, `merge_headers`) |
| `core/identity.py` | Le client : condensé stable de sa clé (`owner`), secret `data/client.secret` |
| `core/limits.py` | La forme des règles `limits` d'un backend à quotas, du TOML comme d'un compte |
| `core/efforts.py` | Les niveaux de réflexion : celui de `chat_template_kwargs` (`template_effort`), la table `effort_map` d'un backend (`effort_map`, `remap`), celle de ses `model_efforts` (`model_efforts`), le niveau d'une requête Messages (`messages_effort`) et son plus proche parmi ceux d'un modèle (`closest`) |
| `core/reload.py` | Le rechargement à chaud : réglages rechargeables (`SAFE`), réévalués et propagés à leurs copies, tout ou rien |
| `core/config_file.py` | L'écriture de `data/config.toml` par la page : `diff` (le fichier de la page contre le fichier brut, secrets masqués et défauts écartés), `update` (tomlkit, valeur par valeur, sous verrou, empreinte `base`, copie dans `config-history/`), `restore`, `migrate` (les anciens `prompts.json` et `extensions.json`, une fois) |
| `core/atomic.py` | Écrire un fichier d'un coup (temporaire, puis `os.replace`) |
| `core/sqlite_store.py` | Une base de magasin (comptes, mémoire, conversations) : une connexion par processus, schéma posé une fois, opérations sous verrou |
| `core/config_docs.py` | La description de chaque réglage, lue dans `config.example.toml` (montrée par Configuration → Proxy, exigée par un test) |
| `core/multipart.py` | Champ `model` d'un corps multipart : lu pour router, préfixe retiré |

### `access/` : qui parle au proxy

| Fichier | Rôle |
|---|---|
| `access/auth.py` | Clés (TOML, comptes), session signée de la page, middleware d'auth |
| `access/accounts.py` | Comptes et clés gérées (`data/accounts.db`) : création, révocation, rôles, part de chacun, modèles permis (`MODELS`, posés par `auth.identify`) |
| `access/oidc.py` | La connexion de la page par OIDC (Authlib) |
| `access/fairshare.py` | Partage équitable : une part de tokens par client sur une heure glissante, puis attente |

### `upstream/` : les backends

| Fichier | Rôle |
|---|---|
| `upstream/backends.py` | Backends, clients HTTP, routage au préfixe de modèle ; les backends des comptes (`refresh`, `visible` ; `served` : ceux du TOML et les partagés, pour les outils hébergés et le partage équitable ; `watch_quotas` : la tâche de fond d'un backend à quotas, du TOML comme d'un compte) ; les modèles exposés d'un backend (`Backend.exposes`, réglage `models`), les modèles permis du compte (`permitted`, `no_route` : `404 model_not_found`, `403 model_not_allowed`) |
| `upstream/quotas.py` | Le limiteur des backends à quotas : fenêtres minute et jour, buckets (compte, règles `limits`, en-têtes, familles, générique), `settle`, `observe` (plafonds annoncés ; restant : `Window.announce`) |
| `upstream/albert.py` | Les limites du compte Albert : `/v1/limits`, un bucket par routeur, alias compris (`refresh`) |
| `upstream/mistral.py` | Le forfait mensuel d'un compte Mistral : `/v1/billing/budget` (`refresh`), lu par `backends.read_for_page` pour *Configuration → Quotas* |
| `upstream/rate_headers.py` | Les limites annoncées dans les en-têtes d'une réponse (Mistral, OpenAI, Groq, Anthropic) : `parse`, appliquées par `QuotaState.observe` depuis `send_upstream`, sur le bucket de la requête |
| `upstream/anthropic.py` | Le backend Anthropic natif (`api = "anthropic"`) : chat/completions ↔ Messages, flux compris |
| `upstream/responses.py` | Le chat d'un backend `openai` par `/v1/responses` pour les modèles que chat/completions ne sert pas en entier (catalogue, ou refus appris : `wants_responses`, `Backend.responses_models`) : chat/completions ↔ Responses, flux compris |
| `upstream/openai.py` | La réponse de chat d'un backend `openai` dont le `content` est une liste de morceaux (Mistral) ramenée à une chaîne et à `reasoning_content` (`normalize`, `Upstream`) ; l'enveloppe des adaptateurs de réponse (`Adapted`) |
| `upstream/activity.py` | L'activité en direct, en mémoire : les requêtes relayées en cours (`begin` à la création d'un `Call`, `end` à son `done` ; un `Call` disparu sans fin en sort seul) et celles finies dans la fenêtre glissante (`WINDOW`), avec client, compte, source (`stats.SOURCE`), modèle et backend |
| `upstream/relaying.py` | Le relais : `Call`, porte (`gate`, `share_gate`), le corps ajusté au backend (`inject_tool_choice`, `cap_max_tokens`, `fit_fields`), `forward`, `relay` (et la durée d'un flux, `generation` des statistiques), `drain` |
| `upstream/catalog.py` | Catalogue fusionné et préfixé (servi par `/v1/models`), type, contexte et niveaux de réflexion annoncés (`_announced_efforts`) de chaque modèle, celui à transmettre pour un client Anthropic (`accepted_effort`) ; leurs vitesses de génération (`speeds`), relues au plus une fois par `SPEEDS_TTL` |

### `surfaces/` : les API de conversation

| Fichier | Rôle |
|---|---|
| `surfaces/endpoints.py` | `/v1/chat/completions`, `/v1/messages` (et `count_tokens`), `/v1/responses`, `/v1/models`, `/v1/codex/models`, `/v1/model-catalog` ; `start_hosted`, `pinged_stream` |
| `surfaces/robinet.py` | La base commune des trois `Translator` |
| `surfaces/chat_api/` | Outils hébergés sur `/v1/chat/completions` : une seule réponse pour plusieurs tours upstream. Paquet : `common`, `declare`, `memory` (échanges cachés ; dans un tour de tâche longue, ceux d'avant les `[tasks].full_rounds` derniers rejoués condensés), `stream` (le `Translator` ; un lien par fichier rendu, le dernier ; un tour clos sans `[DONE]` ni `finish_reason` rendu en échec, `cut_short`) |
| `surfaces/responses_api/` | Traduction Responses ↔ chat/completions, flux compris ; outils hébergés ; `namespace` aplatis. Paquet : `common`, `request`, `response`, `stream` (le `Translator`), `codex` (le catalogue que lit Codex) |
| `surfaces/anthropic_api/` | Traduction Messages ↔ chat/completions, flux compris ; `model_map` ; outils serveur `web_search` et `web_fetch`. Paquet : `common`, `request`, `response`, `stream` (le `Translator`) |
| `surfaces/documents.py` | Les fichiers joints (`document`, `input_file`) remplacés par leur texte, gardé dans le cache web |
| `surfaces/tool_loop.py` | La boucle des outils hébergés, commune aux trois surfaces |
| `surfaces/vibe.py` | Le catalogue des modèles à la forme de Mistral Vibe |
| `surfaces/omarchy.py` | Les modèles vus par `omarchy models` : la liste `/local-ai/models.json`, `/local-ai/<id>/v1/chat/completions` relayé par `endpoints.chat` (`recipe_id` : nom préfixé → identifiant de recette) |
| `surfaces/relay_routes.py` | `GET /v1/audio/voices` et le catch-all (`forward_post_paths`, sinon `404`) ; l'audio pas à pas : [Voix](voix.md) |

### `tools/` : les outils hébergés

| Fichier | Rôle |
|---|---|
| `tools/__init__.py` | Le commun : registre, exécution bornée (délai, taille, appels par réponse), stats, mémoire des résultats |
| `tools/contract.py` | Le contrat de tous les outils : `Tool` (`runs` : proxy ou navigateur ; `offered` : api ou web), `BrowserTool`, `Family`, `Result`, `Call`, `ToolError`, codes d'erreur, liaisons aux protocoles, `ToolName` et `FamilyKey`. Voir [outils.md](outils.md) |
| `tools/net.py` | Garde-fou réseau (`[tools.net]`) : domaines, adresses publiques seulement, redirections vérifiées ; `net.download` (avec, pour une forge, des en-têtes limités à son origine), et `net.post` (un webhook sortant hors Apprise, un `response_url`) |
| `tools/webcache.py` | Cache web en mémoire vive, quelques minutes, borné |
| `tools/html_text.py` | HTML → texte lisible par un modèle |
| `tools/web_search.py` | `web_search` : requête à SearXNG, résultats numérotés, filtre par domaines |
| `tools/pdf.py` | Le texte d'un PDF, extrait dans un processus à part |
| `tools/web_fetch.py` | `web_fetch` : lecture d'une page ou du texte d'un PDF, tailles bornées |
| `tools/web_grep.py` | `web_grep` : expression régulière dans une page lue, avec contexte et offset |
| `tools/pattern.py` | Une expression régulière écrite par le modèle, lue dans le proxy (`web_grep`) : bibliothèque `regex`, délai et longueur bornés ; l'extrait autour d'une correspondance |
| `tools/ocr.py` | `ocr` : texte d'une image ou d'un PDF scanné, par un modèle de vision |
| `tools/transcribe.py` | `transcribe` : transcription d'un fichier audio par un backend, texte découpé et caché |
| `tools/ffmpeg.py` | Un passage de ffmpeg sur des octets (sous-processus sans shell, dossier temporaire, délai, sortie bornée) : la conversion de `transcribe` et le MP3 de l'onglet Musique |
| `tools/code_execution.py` | `code_execution` : client de l'exécuteur, texte et fichiers produits ; `execute`, l'appel à l'exécuteur, commun avec `repository` ; `session_of`, `pack`, `unpack`, `clean` : le bac d'une conversation et l'archive de son dossier de travail (tâches longues) |
| `tools/image_generation.py` | `image_generation` : génération ou retouche par un backend, image rendue en fichier |
| `tools/clock.py` | `clock` : l'heure du proxy, en UTC et dans un fuseau IANA ; `now()` est l'horloge que les tests décalent |
| `tools/memory.py` | `memory` : `view`, `create`, `str_replace`, `insert`, `delete`, `rename` ; `view` y joint les liens et rétroliens |
| `tools/knowledge.py` | Le graphe des connaissances, recalculé depuis les contenus : syntaxe `[[cible]]`, résolution des notes et solutions, ambiguïtés, manquants et suffixe borné de `view` |
| `tools/solution.py` | `solution` : `save`, `search`, `read` ; ni modification ni suppression |
| `tools/repository.py` | `repository` : lire un projet d'une forge (`tree`, `read`, `grep`). Le proxy télécharge l'archive (par `net.download`, ou `git fetch` + `git archive`) et la garde compressée ; un bac de l'exécuteur la décompresse et la lit |
| `tools/repository_bac.py` | Le script que `repository` fait tourner dans le bac : décompression sûre, `tree`, `read`, `grep` (un texte envoyé à l'exécuteur, pas un module importé) |
| `tools/finish_task.py` | `finish_task` : la tâche longue en cours finie ou bloquée, avec un résumé ; offert dans un tour de tâche seulement (`CURRENT`, l'échéance et l'issue du tour, que `clock` lit aussi) |
| `tools/reminder.py` | `reminder` : `create`, `list`, `delete` ; fige modèle, types d'outils et droits de la clé ; `HEADLESS` refuse toute commande dans un tour mené sans navigateur |
| `tools/webhook.py` | `webhook` : poste sur un webhook sortant du compte ; l'envoi (`post` : Apprise, sinon `send` en JSON par `net.post`) ; le format Slack dans les deux sens (`to_mrkdwn`, `from_slack`) |
| `tools/provenance.py` | Les sites connus d'une conversation : ceux qu'un outil qui lit une URL peut ouvrir |
| `tools/extensions.py` | Le chargement des extensions de `[extensions].path` (un sous-dossier chacune : `<nom>.py`, `<nom>.js`), appelé par `startup.lifespan` avant les serveurs MCP : dossiers et fichiers hors d'atteinte du proxy exigés, outils et familles tous vérifiés puis enregistrés (`register`, `register_family`), une extension en faute écartée entière au journal ; `active`, `listing`, `switch` : l'interrupteur de la page ; `module_url`, `script` : le `.js` servi |
| `prompts/` | Le catalogue des prompts ([Prompts](prompts.md)) : `tools.toml`, `page.toml`, `chat.toml`, `mcp.toml` (les textes par défaut, en anglais) ; `__init__.py` : `text(clé, **variables)`, `for_page` (les gabarits que la page remplit, `chat.prompts` de `/ui/session`), `ref`/`resolve` pour les descriptions d'un schéma, `template`, `CATEGORIES` (les catégories de la page, les essentielles montrées par défaut), le formatage restreint aux variables `{nom}`, la validation ; les modifications de l'admin dans `[prompts]` de `config.toml`, écrites par `core/config_file.py` |
| `tools/page/` | Les déclarations des outils natifs du navigateur (`BrowserTool`) et de leurs familles (`Family`) : `page.py`, `device.py`, `sandbox.py`, dans l'ordre du menu Outils ; leur exécution est dans `ui/web/static/chat/tools/` |
| `tools/mcp/` | Client MCP (Streamable HTTP) : outils des serveurs partagés enregistrés comme outils hébergés, ceux des serveurs personnels hors du registre. Paquet : `protocol` (`header_name`, `credential`), `link` (`Link` : une connexion, ses en-têtes et sa session), `tool` (`McpTool`), `server` (un serveur : la connexion commune, une par compte avec ses outils vus, ou celle d'un serveur personnel, `owner` posé ; `probe`, l'essai de l'assistant), `registry` (`SERVERS`, `reconcile` après un rechargement), `personal` (`PERSONAL` par compte, `sync` après une écriture, `watch` : la veille, `tools`/`kinds`/`find` pour `tools.enabled`, `lookup`, `kinds` et `declare`) |

### `exposure/` : les outils offerts tels quels

| Fichier | Rôle |
|---|---|
| `exposure/mcp_server.py` | Serveur MCP (`POST /mcp`), sans état, sur les outils hébergés actifs |
| `exposure/tool_routes.py` | `/v1/tools`, `/mcp`, fichiers rendus ; appels directs bornés par client (`[tools].direct_calls_per_minute`) |

### `storage/` : ce que le proxy garde dans `data/`

| Fichier | Rôle |
|---|---|
| `storage/stats/` | Compteurs SQLite (par requête, par exécution d'outil), lecture de l'`usage` dans le flux. Paquet : `collector` (`UsageCollector`), `db` (SQLite, file d'écriture ; `SOURCE`, la source de la requête, posée par `auth.require_proxy_key` et `webhook_turn._ask`), `usage` (Usage API, vitesse de génération par modèle : `decode_speeds`) |
| `storage/conversations.py` | Historique du chat de la page (`data/conversations.db`) : conversations et images par compte |
| `storage/shares.py` | Partages : la copie d'une conversation lisible par un lien (même base) — ce qu'elle montre, sa durée, ses images |
| `storage/memories.py` | Magasin de la mémoire persistante (`data/memory.db`), par client, sous `/memories` ; `contents` donne l'instantané du graphe, `contents_for_graph` les chemins et seuls les contenus susceptibles de citer pour `view` |
| `storage/solutions.py` | Les solutions gardées de chaque compte (table à part de `conversations.db`) : ajout (étapes vérifiées, sans cycle), recherche par mots (`search`), corrections en chaîne (`replaces`), lecture et compte des relectures, suppression par la page ; `graph_entries` ne rend que les métadonnées du graphe |
| `storage/profiles.py` | Les profils du chat, par compte (table à part de `conversations.db`) |
| `storage/voices.py` | Les voix clonées de la page, par compte (table à part de `conversations.db`) |
| `storage/music.py` | La bibliothèque de l'onglet Musique, par compte (table à part de `conversations.db`) : MP3 et entrée de chaque morceau, borne d'octets |
| `storage/owned.py` | Ce que partagent les magasins par compte de `conversations.db` (webhooks, sources, backends, jetons et serveurs MCP) : identifiants, noms (uniques sans casse), adresses, bornes, colonnes ajoutées |
| `storage/backends.py` | Les backends de chaque compte, à soi ou partagés avec sa clé (clé gardée, jamais rendue ; table à part de `conversations.db`) ; les plafonds appris des en-têtes, par backend et modèle (`learned`, `learn`), repris par `upstream/backends.watch_quotas` |
| `storage/mcp_servers.py` | Les serveurs MCP personnels (`[user_mcp]`) : nom, adresse, clé et en-têtes (gardés, jamais rendus ; règle d'origine à la modification), outils coupés, dernière erreur |
| `storage/mcp_tokens.py` | Les jetons des serveurs MCP à jeton par compte (gardé, jamais rendu ; table à part de `conversations.db`), les outils coupés et la dernière erreur |
| `storage/repos.py` | Les sources de dépôts de chaque compte (jeton gardé, jamais rendu ; table à part de `conversations.db`) et celles de `[repos.sources]` |
| `storage/webhooks.py` | Les webhooks entrants (jeton gardé, retrouvé par son condensé) et sortants (URL Apprise et son service, exposition à l'outil) de chaque compte (tables à part de `conversations.db`) |
| `storage/runs.py` | Les réponses du chat de la page finies sans lecteur (table `chat_runs` de `conversations.db`), relues à la réouverture de la conversation |
| `storage/tasks.py` | Les tâches longues de chaque compte (table à part de `conversations.db`) : bornes au lancement (`create` : une par conversation, `[tasks].max_running_per_account`), tours et relances (`advance`), issue (`finish`), interruption au démarrage (`interrupt_running`) |
| `storage/reminders.py` | Les rappels de chaque compte (table à part de `conversations.db`) : échéances (`schedule`), réclamation des échus (`due`), issue d'un passage (`done`), plafond par jour (`reserve`) |
| `storage/files.py` | Fichiers rendus par les outils : en mémoire, bornés, servis par `GET /v1/files/<jeton>/<nom>` sans clé |
| `storage/backup.py` | Sauvegarde et restauration de `data/` |

### `ui/` : le tableau de bord et le chat

| Fichier | Rôle |
|---|---|
| `ui/dashboard/` | Routes `/ui/*` : entrée, session, comptes et clés, chat, mémoire. Paquet : `page`, `accounts`, `chat`, `memory`, sur un routeur commun |
| `ui/static_files.py` | Les fichiers de la page : le build de Vite (`web/dist/`, ses `assets/` à empreinte gardés un an) et `vendor/` sous `/ui/static/` ; `/ui` sert `dist/index.html` (une page d'erreur sans build), `/share/<jeton>` `dist/share/share.html` et `/share/static/` le reste de `dist/share/` |
| `ui/share_routes.py` | `/ui/shares`, `/ui/conversations/{id}/share` et, sans compte, `/share/<jeton>` : une conversation partagée (`storage/shares.py`) |
| `ui/conversation_routes.py` | `/ui/conversations`, `/ui/assets` : l'historique du chat (`storage/conversations.py`) |
| `ui/config_view.py` | La configuration effective pour la page (secrets masqués), le formulaire, la vérification d'un TOML modifié, son enregistrement (`/ui/config/save`, par `core/config_file.py`) et le rechargement |
| `ui/activity_routes.py` | `/ui/activity` : l'activité en direct (`upstream/activity.py`), nommée compte par compte pour un admin, réduite au client et à des totaux sans nom sinon, et les tâches longues en cours |
| `ui/usage_api.py` | L'Usage API (`/v1/organization/usage/*`) et ce qu'une page connectée en voit |
| `ui/agent_usage.py` | `/v1/usage/agent` et `/ui/usage/agent` (les limites de la vue En direct) : l'usage et les limites d'un compte au format du panneau d'agents d'Omarchy (`stats.slots`, part équitable, forfaits, buckets de `backends.quota_view`) |
| `ui/health.py` | `/healthz` et `/ui/health` : état détaillé du déploiement |
| `ui/page_tools.py` | Les outils du navigateur pour la page : leurs déclarations (`tools.PAGE`, `tools.FAMILIES`) servies par `/ui/session`, moins celles que refuse `[ui].page_tools_disabled` ou d'une extension désactivée, retirées aussi de toute requête du chat de la page ; les familles `authored` (provenance) |
| `ui/linux_relay.py` | Le relais réseau (Wisp) de la VM Linux : jeton signé, adresses publiques seulement, plafond d'octets et délai d'inactivité |
| `ui/profile_routes.py` | Routes `/ui/profiles` (profils du chat) |
| `ui/voice_routes.py` | Routes `/ui/voices` (voix clonées) |
| `ui/music.py` | L'onglet Musique : disponibilité (`available` : `[music].model` listé par son backend), la requête au backend (`compose`, `Prefer: wait`), la conversion en MP3 (`to_mp3`), les générations (`Job` : tâche de fond, une par compte, file globale, l'une après l'autre) |
| `ui/music_score.py` | La partition, au format de YuE2 : celle écrite ailleurs contrôlée et mise au format (`check`), la mélodie chantée d'un instrumental passée à l'instrument (`instrumental`), ses parties en balises (`sections`) |
| `ui/music_routes.py` | `/ui/music` : l'onglet Musique — bornes, génération en cours, bibliothèque, lancement et annulation, contrôle d'une partition, MP3 servi au compte |
| `ui/decision_routes.py` | `/ui/decision` : l'onglet Décision — les modèles de décision du compte (`catalog.decides`), et `/v1/systemone` relayé pour la session |
| `ui/knowledge_routes.py` | `/ui/knowledge/graph` : le graphe des connaissances du compte (`tools/knowledge.py`) |
| `ui/repo_routes.py` | `/ui/repos` : les sources de dépôts du compte |
| `ui/mcp_routes.py` | `/ui/mcp` : l'onglet MCP — `probe` (l'essai de l'assistant), les serveurs personnels (`/ui/mcp/servers`), les partagés écrits dans `config.toml` (`/ui/mcp/shared/<nom>`, par `config_view.commit`) et le jeton du compte (`/ui/mcp/shared/<nom>/token`) |
| `ui/backend_routes.py` | `/ui/backends` : les backends du compte, et ceux que d'autres partagent ; `/ui/backends/{id}/models`, son catalogue entier pour cocher ses modèles exposés |
| `ui/runtime_routes.py` | `/ui/runtime` : les bacs de l'exécuteur (les siens ; tous pour un admin) et les caches du proxy, à détruire ou vider |
| `ui/extension_routes.py` | `/ui/extensions` : les extensions chargées et écartées, l'interrupteur à chaud (admin) ; `/ui/extensions/<nom>/<nom>.js`, le module de la page d'une extension dont un outil du navigateur est actif |
| `ui/prompt_routes.py` | `/ui/prompts` : le catalogue des prompts et les textes modifiés ; `PUT`/`DELETE /ui/prompts/{clé}` (admin) |
| `ui/webhook_routes.py` | `POST /hooks/<jeton>` (un message au format Slack, « ok » tout de suite) et `/ui/webhooks` (la gestion par la page) |
| `ui/webhook_turn.py` | Le tour d'un message reçu, sans navigateur : la conversation, le seul message reçu et le prompt système envoyés au modèle, `/ui/chat/completions` appelé en interne au nom du créateur, les envois sortants ; `scheduled` mène de même le passage d'un rappel : dans sa conversation d'origine (`into`), avec l'historique de `chat_history` et ses réglages, sous un verrou par conversation et après le flux en cours du navigateur (`_quiet`), sinon dans sa conversation dédiée (`Origin`, sans repli sur les outils et le prompt de la conversation) ; `converse` mène de même un tour d'une tâche longue (outils en plus : `Origin.tools` ; l'`Origin` construit après les attentes) et `retract` retire un tour en erreur avant qu'il soit redonné ; un tour annulé range sa réponse « arrêtée » ; dans une conversation existante (`Origin.history`), la réponse est lue en flux (`Live`, comme `chat/stream.js`) et son avancement rangé dans la réponse « en cours » toutes les `PROGRESS_SECONDS` (`_show`, jamais au-dessus d'une révision concurrente) ; pose `HEADLESS` |
| `ui/compaction.py` | Le résumé d'une conversation : la demande au modèle (`request`), l'échange allégé (`lighten`), l'erreur « contexte trop long » (`too_long`), le seuil automatique et l'estimation des jetons ; la page reçoit ces règles par `/ui/session` (`chat.compact`) et la demande par `POST /ui/chat/compact` |
| `ui/chat_history.py` | L'historique d'une conversation de la page tel que le modèle le reçoit, et ses réglages de requête (`options` : température, réflexion), seul constructeur des messages : pour la page (`from_page`, le corps `x_history` de `/ui/chat/completions`, `/ui/chat/system`, `/ui/chat/compact` ; tours aux outils de la page rejoués en appels) comme pour un tour du proxy (passage d'un rappel, tour d'une tâche longue, dans leur conversation ; tours aplatis en texte) ; cas dans `tests/chat_history_cases.json` |
| `ui/task_turn.py` | La boucle d'une tâche longue : un tour après l'autre par `webhook_turn.converse` (marque `task`, outils `finish_task` et `clock`), droits revérifiés comme un rappel, vérification avant `done`, échéance, réessais des erreurs passagères ; `stop`, `forget` (conversation supprimée), `stop_all` (arrêt du proxy) ; le bac de la conversation (`code_execution.session_of`) préparé avant le premier tour et archivé à l'issue (`_prepare`, `_keep`) |
| `ui/task_routes.py` | `/ui/tasks` : lancer, lire, arrêter les tâches du compte, avec les archives de leurs dossiers de travail (`workspaces`) ; `/ui/conversations/{id}/workspace` : télécharger une archive ; `…/workspace/live` : lire le bac en direct (`code_execution.peek`, `POST /v1/peek` de l'exécuteur) ; refusées sur un proxy ouvert |
| `ui/reminder_turn.py` | La boucle des rappels lancée au démarrage : revérifie les droits du créateur (`meet` : droits figés croisés avec ceux de la clé), un passage à la fois par rappel, mené par `webhook_turn.scheduled`, l'issue notée |
| `ui/run_routes.py` | Les courses du chat de la page : `/ui/chat/completions` avec `X-Run` mené dans une tâche détachée de la requête (`start`, `_pump`), événements numérotés et gardés en mémoire, rebranchement (`/ui/chat/runs/{id}`), arrêt, balayage (`sweep_loop`) des courses sans lecteur |
| `ui/reminder_routes.py` | `/ui/reminders` : les rappels du compte (liste, suspension, suppression) |
| `ui/solution_routes.py` | `/ui/solutions` : les solutions du compte (recherche, lecture, suppression) |
| `ui/dataurl.py` | Lecture des URL `data:` envoyées par la page (images, audio) |
| `ui/web/static/` | Les sources de la page, racine de Vite (`proxy/wasm/vite.config.mjs`) : `index.html` (l'entrée), `main.js` (monte l'application, enregistre le chat), `share.html` et `share/` (la page d'une conversation partagée, construite à part : `--mode share`), `App.vue` (session, vues, menu), composants `.vue` et modules ES par domaine — `stats/` (Activité : `LiveView.vue`, En direct ; `StatsView.vue`, Statistiques), `chat/`, `config/` (une partie par fichier), `knowledge/` (la vue Connaissances : `parts.js`, ses parties et leur composant ; `knowledgegraph.js`, la disposition pure du graphe des notes (forces refroidies jusqu'à l'arrêt, puis séparation des formes) ; `graphview.js`, les calculs purs de lisibilité à l'écran), `modules/` (voir [Les modules de la page](#les-modules-de-la-page)), `lib/` (appels, formats, fichiers, identifiants, chargement différé, Markdown, prompts, thème) —, `dashboard.css` (qui assemble `styles/*.css` par domaine et `modules/index.css`), `public/` (manifeste, icônes, copiés tels quels). Vue 3 (avec son compilateur de gabarits, pour les cartes des extensions) et VueUse 15 sont des imports (`vue`, `@vueuse/core`) |
| `ui/web/dist/` | Le build de la page (`npm run build`), non versionné |
| `ui/web/static/chat/` | `ChatPanel.vue` (avec `ChatHeader.vue`, `ChatSettings.vue`, `ChatThread.vue`, `ChatComposer.vue`, `ChatModals.vue`, `useChatModels.js`, `useChatVoice.js`, `useChatImages.js`, `useChatCards.js`, `useChatCompact.js`, `useChatTasks.js`, `useChatProfiles.js` et `ProfileSettings.vue`, `useChatRetry.js` et `RetryDialog.vue`, `ShareDialog.vue`), `api.js` (l'échange `x_history` et les outils d'une requête, règle « ajout seul »), `turn.js` (les étapes d'un tour et leur chronologie d'affichage), `store.js`, `replies.js` (les réponses en cours, une par conversation au plus : arrêt, ligne d'état, nouvelles non vues), `stream.js`, `ask.js` (une question au modèle hors du fil : résumé, partition), `attachments.js`, `images.js` ; `tools/`, les outils de la page (voir ci-dessous) ; `workspace.js` (le dossier ouvert), `artifacts.js` (le rendu isolé d'un artifact, et son pont de débogage ; pour un projet, l'aperçu d'un HTML avec le CSS et le JS du projet mis en ligne, la source colorée d'un fichier, l'archive `.zip`), `artifact-bridge.js` (la page ↔ l'artifact affiché), `diff.js`, `ArtifactPanel.vue`, `ToFolder.vue` (enregistrer dans le dossier ouvert), `LinuxPanel.vue` (le terminal de la VM Linux), `LinuxFiles.vue`, `LinuxPreview.vue` et `preview.js` (l'aperçu d'une appli web de la VM : son document isolé et son pont), `SidePanel.vue` (leur panneau commun : largeur, Large, Réseau), `voice/` (la voix : moteurs navigateur et proxy, voix clonées et leur studio, normalisation de la référence, transcription des modèles ASR), `notify.js` |
| `ui/web/static/chat/tools/` | L'exécution des outils du navigateur (leurs déclarations : `tools/page/` du proxy) : `contract.js` (les listes `TOOL` et `FAMILY`, l'interface `PageTool`), `index.js` (le registre, qui vérifie chaque outil au chargement et y installe les déclarations de `/ui/session`, et les modules des extensions), `page/` (questions, fichiers, artifacts, dossier), `device/` (l'appareil ; `vueuse.js`, les composables VueUse des outils ; `media.js`, les flux ; `guide.js`, le guidage à l'écran, et `screenshare.js`, son partage gardé ouvert et sa fenêtre flottante, Document Picture-in-Picture), `sandbox/` (`bac.js`, le bac commun ; `files.js` ; `javascript.js`, `typescript.js`, `php.js`, `sql.js`, `postgres.js`, `sqlbase.js`, `tables.js` ; `linux.js` et `linuxvm.js`, la VM Linux ; `programs.js`, le Code Mode, dont les `tools.x()` passent par la page et `/ui/tools`) ; `text.js`, lire, chercher et retoucher un texte (artifacts et fichiers de la VM). Voir [Écrire un outil de la page](navigateur.md#écrire-un-outil-de-la-page) |
| `ui/web/static/vendor/` | Construit par `proxy/wasm/`, non versionné : `php.js`/`php.wasm` (PHP 8.3, @php-wasm), `sql.js`/`sql.wasm` (SQLite, sql.js), `chart.js` (Chart.js), `html-to-image.js` (la capture d'un artifact), `highlight.js` (la coloration d'un artifact de code), `abcjs.js` (la partition d'un morceau, onglet Musique), `sucrase.js`, `typescript.js` (le compilateur TypeScript 6 et ses `lib.*.d.ts`), `pglite.*` et `initdb.wasm` (PostgreSQL, PGlite), `xterm.*` (le terminal) ; `linux/`, la VM Linux, construite par `proxy/linux/build.sh` |

### Les modules de la page

Un module est une fonction de la page que l'application ne connaît pas par
son nom : un dossier de `ui/web/static/modules/`, avec ses composants, son
JS et son CSS.

| Module | Ce qu'il inscrit | Fichiers |
|---|---|---|
| `music/` | l'onglet Musique | `MusicView.vue` (`useLibrary.js`, la bibliothèque et la génération en cours ; `usePlayer.js`, l'écoute), `ScoreDialog.vue` (`score.js`, la partition dessinée et modifiée ; `writer.js`, écrite par un modèle) ; `music.css`, `library.css`, `score.css` |
| `decision/` | l'onglet Décision | `DecisionView.vue`, `form.js` (la requête et ses réponses) ; `decision.css` |
| `memory/` | une partie de Connaissances et un panneau latéral du chat | `MemoryPanel.vue` ; `memory.css`, `side.css` (dans le chat) |
| `solutions/` | une partie de Connaissances | `SolutionsPart.vue`, `SolutionGraph.vue` (`solutiongraph.js`, la mise en page du graphe) ; `graph.css` |
| `webhooks/` | une partie de Configuration | `WebhooksPart.vue` (`useWebhooks.js`, l'état commun), `IncomingWebhooks.vue`, `OutgoingWebhooks.vue` |
| `reminders/` | une partie de Configuration | `RemindersPart.vue` |
| `repos/` | une partie de Configuration | `ReposPart.vue` |

Son `index.js` le déclare : un onglet du menu (`tab`), une partie de la vue
Connaissances (`part`), un panneau du chat (`panel`), une partie de
Configuration (`config`), un au moins. Les champs de chacun sont décrits en
tête de `modules/index.js`. `App.vue`, `knowledge/parts.js`,
`chat/ChatPanel.vue` et `config/ConfigPanel.vue` montrent ce qui est inscrit.

Pour en ajouter un :

1. son dossier `modules/<id>/`, avec un `index.js` ;
2. sa ligne dans `MODULES` (`modules/index.js`), qui donne aussi l'ordre des
   onglets et des parties ;
3. l'import de ses feuilles dans `modules/index.css`. Leurs classes sont
   préfixées par l'identifiant du module ; ce que plusieurs vues partagent
   est dans `styles/` (`tab.css`, un onglet en colonnes ; `split.css`, une
   liste et son détail ; `config.css`, les listes et formulaires de
   Configuration).

Un module n'importe pas un autre module : il se sert de `lib/`, de `chat/`
et de `config/shared.js`. Ses routes sont côté proxy, dans `ui/`, inscrites par `app.py`.
