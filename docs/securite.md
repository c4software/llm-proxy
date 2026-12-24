# Sécurité

Une `api_key` configurée sur un backend rend ses droits accessibles à
tout client pouvant atteindre le proxy si celui-ci n'est pas protégé.
Certaines routes restent accessibles sans clé, même lorsque
l'authentification est active.

## Les trois parades

Elles se cumulent.

- **`proxy.api_keys`** : les clients doivent présenter une clé, sinon
  401. Voir [Clé du proxy](#clé-du-proxy).
- **Les [comptes OIDC](tableau-de-bord.md#comptes-oidc)** (`[oidc]`) :
  - la page ne s'ouvre que par le fournisseur d'identité ;
  - chacun gère ses clés (uuid4, seul le condensé est en base), et
    peut limiter chacune à certains outils hébergés (pas d'exécution de
    code ni de webhook pour une clé de CI, par exemple) ;
  - un admin accepte, bloque ou révoque les comptes ;
  - une clé volée n'ouvre pas la page.
- **Le réseau** : Nginx Proxy Manager, Tailscale, réseau Docker partagé.

## Clé du proxy

Le client transmet la clé selon la surface utilisée : `Authorization: Bearer <clé>`
sur la surface OpenAI ou `x-api-key` sur Anthropic.

Quand l'auth est active :

- ni le Bearer du client ni ses cookies ne sont relayés aux backends ;
- `x-api-key` n'est jamais relayé.

Le tableau de bord `/ui` exige la même clé :

- La page la demande dans un formulaire, jamais dans l'URL.
- Elle ouvre ensuite une session signée qui ne contient que le condensé de la clé.
- Le cookie est `HttpOnly`, `SameSite=Lax` et `Secure` en HTTPS. Le
  HTTPS est reconnu en direct ou derrière un reverse proxy qui envoie
  `X-Forwarded-Proto: https` (comme Nginx Proxy Manager).
- Le cookie est limité à `/ui`. Il ne dépense des tokens que via le
  chat, et seulement si `[ui] chat = true`.
- Les routes `/ui` qui écrivent ou dépensent exigent un corps JSON.

## Ce qui reste accessible sans clé

Même avec l'auth active :

- `GET /v1/files/<jeton>/<nom>` : le jeton du lien vaut droit d'accès.
- `POST /hooks/<jeton>` : un [webhook entrant](webhooks.md), dont le jeton
  vaut droit d'accès. Il répond au nom du compte qui l'a créé, tant que ce
  compte est actif ou que sa clé du TOML est encore là. Voir
  [Webhooks, Sécurité](webhooks.md#sécurité).
- `GET /share/<jeton>`, `/share/<jeton>/data` et
  `/share/<jeton>/assets/<id>`, si `[ui].share = true` : une conversation que
  son auteur a [partagée](chat.md#partage). Le jeton (192 bits) vaut droit
  d'accès, tant que le partage est ouvert et le compte actif.
  `/share/static/*` : les fichiers de cette page.
- `GET /local-ai/models.json`, la liste des modèles proposés à
  [Omarchy](omarchy.md) : vide sans clé ; avec une clé, vérifiée comme
  ailleurs, les modèles que cette clé peut employer.
- `GET /healthz`, réduit à `{"status": "ok"}`. Le détail (backends et
  leurs URL, outils, caches) exige une clé, ou la session de la page par
  `GET /ui/health`.
- Routes nécessaires à l'accès à la page :
  - `/` (redirige vers `/ui`), `/ui` ;
  - ses fichiers : `/ui/static/*`, `/ui/sw.js` ;
  - `GET /ui/auth`, `GET /ui/auth/login` et le retour OIDC ;
  - `POST /ui/login`, `POST /ui/logout`.

## Dépôts

L'outil `repository` ([Dépôts](depots.md)) télécharge une adresse fournie
par un compte, sans filtrage d'adresse. Une forge du réseau interne est
donc accessible, et tout compte peut définir une source. N'activer
`[repos].enabled` que si les comptes sont de confiance. Le jeton d'une
source n'est transmis ni à la page, ni au modèle, ni au bac, et n'est pas
ajouté aux URL ni transmis lors d'une redirection vers un autre hôte.

Le proxy ne décode pas le contenu d'un dépôt : l'archive est décompressée
et lue dans un bac de l'exécuteur, sans réseau (voir
[Comment un dépôt est lu](depots.md#comment-un-dépôt-est-lu)). Seule la
forge `git` fait lire un pack par git dans le proxy, avec des limites et
sans exécuter le contenu du dépôt. Les durées et emplacements sont décrits
dans [Ce qui est gardé](depots.md#ce-qui-est-gardé-et-combien-de-temps).

## Backends des comptes

Avec `[user_backends].enabled` (actif par défaut), un compte déclare l'adresse d'un backend
([Backends des comptes](backends.md)), sans filtrage d'adresse : une
machine du réseau interne du proxy est donc accessible, y compris un
backend du TOML sans clé : un compte peut ainsi atteindre des modèles que
ses [modèles permis](tableau-de-bord.md#comptes-oidc) lui refusent, hors
partage équitable. Le créateur d'un backend partagé reçoit, sur son
serveur, les requêtes des autres comptes vers ses modèles. Les outils
hébergés (OCR, transcription, images) ne visent que les backends partagés
par un admin : un autre compte ne capte pas leur trafic en partageant un
backend sous le nom attendu. Le désactiver (`enabled = false`) si les
comptes ne sont pas de confiance.

La clé d'un backend et la valeur de ses en-têtes ne sont rendues ni à la
page ni aux autres comptes ; ceux-ci voient les noms des en-têtes d'un
backend partagé. Le proxy ne transmet jamais à un backend de compte
l'`Authorization` ni les cookies du client, même sans clé et proxy ouvert,
et n'y suit pas les redirections.

## Serveurs MCP des comptes

Avec `[user_mcp].enabled` (inactif par défaut), un compte déclare l'adresse
d'un [serveur MCP](outils.md#serveurs-mcp-personnels) sans filtrage
d'adresse : le proxy joint toute machine qu'il atteint, réseau interne
compris, et l'essai de l'assistant rend la réponse (ou l'erreur) au
compte. Le proxy ne suit pas les redirections. À n'activer que si les
comptes sont de confiance. Les outils d'un serveur personnel ne servent
qu'à son compte ; ses descriptions et résultats sont du texte tiers dans
les conversations de ce compte.

La clé d'un serveur et la valeur de ses en-têtes ne sont rendues ni à la
page, ni au modèle, ni au journal ; elles restent en clair dans
`conversations.db` ([Secrets gardés en clair](#secrets-gardés-en-clair)).
Une valeur gardée ne part vers une nouvelle adresse que si celle-ci a la
même origine.

## Extensions

Une [extension](extensions.md) exécute du code Python dans le processus
du proxy et accède à ses données : configuration et secrets, jetons des
comptes et bases de `data/`. Son code `.js` s'exécute dans la page de
chaque utilisateur avec sa session. Il peut lire les données accessibles
à la page (conversations, clés affichées) et appeler ses routes. Seul un
administrateur peut déposer une extension dans un dossier monté en lecture
seule. En dehors d'un tel montage, le proxy refuse les dossiers et
fichiers qu'il peut écrire ou dont il est propriétaire, car il pourrait
en modifier les droits. Une extension n'est pas isolée. Pour un outil qui
n'a pas besoin du proxy, un [serveur MCP](outils.md#serveurs-mcp) séparé
est plus sûr.

**Écrire `config.toml` depuis la page** (*Enregistrer* de Configuration →
Proxy, *Prompts*, l'interrupteur des *Extensions*, un serveur MCP partagé
de *Configuration → MCP*) est réservé à un
**admin OIDC**, comme la sauvegarde. Sans comptes OIDC, la page connectée
lit la configuration mais ne l'écrit pas (403) : le fichier se modifie à
la main. L'interrupteur des extensions ne fait que choisir parmi le code
déjà monté ; `[extensions.<nom>].enabled = false` désactive l'extension,
et la page ne peut pas la réactiver.

`offered` (où un outil est offert, `api` ou `web`) détermine sa
**présentation**, pas son autorisation. La page et les webhooks ne
disposent pas de droits par clé : un outil offert au `web` est accessible
à tout compte utilisant la page et à tout webhook entrant. Sans comptes
OIDC, une clé du TOML donne aussi accès aux routes de la page
(`/ui/tools`).

L'extension d'exemple `pull_request` écrit sur une forge avec le jeton
d'un compte de service, y compris pour le texte reçu par un webhook : voir
[Sa sûreté](extensions.md#pull_request--proposer-une-modification).

## Webhooks sortants

Une URL Apprise de webhook sortant n'est pas soumise à un filtrage
d'adresse : un compte peut faire envoyer un message vers toute adresse
accessible au proxy, y compris sur le réseau interne. Seules les URL hors
Apprise sont soumises à `[tools.net]`. Voir
[Webhook sortant](webhooks.md#webhook-sortant).

## Secrets gardés en clair

`data/conversations.db` conserve en clair les jetons des webhooks entrants, les
URL des webhooks sortants, les jetons des sources de dépôts, ceux des [serveurs
MCP à jeton par compte](outils.md#jeton-par-compte), et les clés et en-têtes
des [serveurs MCP personnels](outils.md#serveurs-mcp-personnels). La page doit
pouvoir réafficher ces URL et le proxy doit présenter les jetons aux forges et
aux serveurs. Une copie de la base ou de la sauvegarde de `data/` contient donc
des URL et des jetons utilisables. Les données conservées en mémoire par le
proxy (dépôts, fichiers produits) peuvent finir dans le swap de l'hôte :
utilisez un swap chiffré ou désactivez-le.

## Le conteneur du proxy

Le service `albert-proxy` est exécuté avec des restrictions (voir
[Déploiement](deploiement.md#durcissement-du-conteneur)) : image en
lecture seule, écriture limitée à `./data` et à `/tmp` en mémoire,
capacités Linux supprimées, élévation de privilèges désactivée et
utilisateur non root. Une faille dans le décodage de données tierces
(pages, PDF, audio, packs git) ne peut donc pas modifier l'image ni
obtenir de privilèges supplémentaires.

## La page

- **En-têtes** de `/ui` : `X-Frame-Options: SAMEORIGIN` (pas de cadrage
  par un autre site), `X-Content-Type-Options: nosniff` et
  `Referrer-Policy: same-origin`. Il n'y a pas de
  `Content-Security-Policy` : la page compile à la volée le gabarit d'un
  composant d'extension. De plus, les cadres `srcdoc` (artifacts, bacs)
  héritent de la politique de la page. Une directive
  `script-src` stricte bloquerait leur code en ligne. Chaque cadre définit
  sa propre politique au début de son document.
- **Conversation partagée** (`/share/<jeton>`) : une page à part, sans
  l'application, qui ne lit pas la session. Le proxy compose la copie champ
  par champ ; ce qui n'est pas partagé n'est pas envoyé. La politique de
  contenu de la page n'autorise que les scripts et les requêtes du proxy.
  `X-Frame-Options: DENY`, `Cache-Control: no-store`,
  `X-Robots-Tag: noindex` ; la page ne transmet pas son adresse
  (`no-referrer`).
- **VM Linux** : elle tourne dans un Worker de la page, sans cadre ; le
  code de l'invité est émulé et n'exécute pas de JavaScript. Il ne joint
  la page que par les périphériques du SDK d'unkernel (terminal, vsock) et
  Internet que par le relais du proxy, s'il est ouvert ([La VM
  Linux](linux.md#comment-elle-tourne-dans-la-page)). Le dossier ouvert
  s'y lit sans pouvoir être modifié, et seulement réseau coupé
  ([Le dossier ouvert](linux.md#le-dossier-ouvert)).
- **Markdown** : tout le texte est échappé avant l'analyse. Le caractère
  NUL, jeton interne du rendu, est retiré à l'entrée et refusé dans une
  URL. Seuls les fichiers du proxy (`/v1/files/`) sont chargés d'office comme
  images ; celles d'un autre site ne le sont qu'au clic ([chat](chat.md)).
- **Artifacts** : la politique de contenu est appliquée avant le contenu.
  La capture rendue par un artifact n'est conservée que si elle est en
  base64, au format JPEG ou PNG et dans les limites définies.
- **Aperçu d'une appli de la VM Linux** : même cadre et même politique qu'un
  artifact. Le cadre ne joint que des serveurs de la VM, par des messages que
  la page n'accepte que de lui ([La VM Linux](linux.md#aperçu-dune-appli-web)).

## Outils hébergés et exécution de code

- Avec les [outils hébergés](outils-heberges.md), le proxy envoie des
  requêtes vers des adresses choisies par le modèle, limitées aux
  adresses publiques. Le texte provenant du web entre aussi dans le
  contexte de l'agent. Lire
  [Ce qu'aucun garde-fou n'empêche](outils-heberges.md#ce-quaucun-garde-fou-nempêche)
  avant d'activer ces outils.
- Avec `code_execution`, du code écrit par un modèle s'exécute sur la
  machine. Lire
  [Ce que le bac à sable vaut](execution-de-code.md#ce-que-le-bac-à-sable-vaut).
