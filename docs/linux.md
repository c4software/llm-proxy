# La VM Linux du navigateur

Dans le [chat](chat.md) de la page, la famille **Linux** fournit au modèle
une machine Linux émulée dans le navigateur. L'outil `run_shell` y exécute
des scripts bash ; l'utilisateur accède à la même machine dans le panneau
**Terminal**.

L'exécution a lieu côté client. Le proxy sert uniquement les fichiers de la
VM, comme ceux des autres bacs du navigateur ([Les outils du
navigateur](navigateur.md)). Le code, les fichiers et `/work` ne transitent
pas par lui.

À la différence de `code_execution` ([Exécution de code](execution-de-code.md)),
outil hébergé exécuté dans un conteneur sur le serveur avec Python, Node,
Go et des paquets installables lorsque le réseau est ouvert, la VM Linux
tourne dans l'onglet. Elle ne sollicite le serveur que pour le service de
fichiers statiques, et pour le relais réseau lorsqu'il est ouvert ; elle
est plus lente qu'un conteneur.

## Ce qu'elle est

| | |
|---|---|
| Noyau | [unkernel](https://github.com/pithings/unkernel) 0.3.0 : Linux 7.3 compilé en WebAssembly ; les programmes de l'invité (aarch64) sont émulés, avec un JIT (noyau GPL-2.0, SDK MIT) |
| Système | Alpine Linux 3.24 aarch64, en lecture seule, sous la racine overlay d'unkernel |
| Paquets | outils GNU (coreutils, findutils, grep, sed, gawk, diffutils, patch, tar), bash, busybox, ripgrep, git, jq, sqlite, xmlstarlet, make, bc, `tcc` (C), curl, openssl, file, nano, htop, less, tree, zip, unzip, 7zip, xz, zstd ; poppler-utils (`pdftotext`, `pdftoppm`) ; python3 avec pandas, numpy, openpyxl, matplotlib, Pillow, reportlab, pypdf, lxml, BeautifulSoup, PyYAML, Jinja2 |
| Persistance | une machine par navigateur : ses écritures vont au disque de données d'unkernel, dans IndexedDB (4 Go au plus) |
| Heure | le fuseau horaire du navigateur |
| Réseau | coupé ; l'utilisateur peut l'ouvrir pour une conversation, si son compte a le relais du proxy |
| Téléchargé | le noyau (13 Mo) et le SDK (2 Mo) au premier usage, puis revalidés par le navigateur (`304`) ; l'image (≈ 84 Mo) est lue à la demande, par plages : ≈ 15 Mo au démarrage, puis ce qui sert (≈ 40 Mo de plus à la première utilisation de pandas) |
| Démarrage | ≈ 0,4 s à froid (mesuré sous Node, au build) |
| Navigateurs | Chrome et Edge 137+, Firefox 153+, Safari 27+ : ceux qui ont JSPI (WebAssembly) |

Les programmes sont émulés, le noyau non : appels système, `fork` et accès
aux fichiers sont proches de la vitesse native, le calcul pur est plus lent
(`sum(i*i for i in range(10**6))` prend environ 1,4 s dans Chrome, et
`import pandas` environ 4 s).

## Côté utilisateur

![Panneau Terminal ouvert : le modèle tape dans le terminal le décompte par adresse des erreurs 404 d'un journal nginx joint (awk, sort, uniq) et en résume le résultat dans un tableau ; l'utilisateur lance ensuite, dans le même terminal, la commande qu'il suggère](navigateur-linux.png)

Le bouton **Terminal** de l'en-tête du chat ouvre le panneau. Celui-ci
s'ouvre automatiquement dès que le modèle utilise la VM (`run_shell`,
`shell_read`, `shell_grep`, `shell_edit`, `shell_write`), dans la
conversation affichée. Pour permettre au **modèle** d'utiliser la VM,
cocher **Linux** dans le menu **Outils**, section *Navigateur* : le modèle
reçoit alors `run_shell`.

**Le panneau Terminal** affiche la VM ou la démarre. Il donne accès à un
bash exécuté en root dans `/work`, sur la même machine que celle du modèle.

| Bouton | Effet |
|---|---|
| Aperçu | une appli web qui tourne dans la VM, à la place du terminal ([ci-dessous](#aperçu-dune-appli-web)) |
| Fichiers | ceux de `/work`, à la place du terminal ([ci-dessous](#fichiers-de-work)) |
| Télécharger | `/work` en `work.tar.gz` |
| Réseau | ouvrir ou couper le réseau de la VM pour cette conversation (ci-dessous) ; la VM redémarre ; absent sans relais pour le compte |
| Redémarrer | la VM redémarre ; la machine est gardée |
| Arrêter | la VM s'arrête et rend sa mémoire ; la machine est gardée |
| Repartir de zéro | vide le `/work` de la conversation et redémarre la VM, après confirmation |
| Large | élargit le panneau ; sa largeur se tire aussi par son bord gauche (gardée dans ce navigateur), comme celle des artifacts |
| Fermer | le panneau seulement : la VM continue |

### La machine

Le navigateur garde **une machine par compte** (ou par clé), d'une session
à l'autre ; un autre compte connecté dans le même navigateur a la sienne. Ce qui
y est écrit (fichiers, paquets ajoutés par `apk add`, historique du shell)
va au disque de données d'unkernel, stocké dans IndexedDB ; l'image du
système reste en lecture seule dessous. Les écritures sont poussées vers le
disque après chaque appel du modèle, au redémarrage et quand l'onglet
passe en arrière-plan.

**Chaque conversation a son dossier**, `/conversations/<id>`, et `/work` y
mène : le dossier courant du modèle et du terminal. Celui d'une
conversation incognito est sous `/tmp/conversations/<id>`, en mémoire :
il disparaît au redémarrage, et son terminal ne garde pas d'historique.
Les dossiers des conversations sont sur la même machine : le code d'une
conversation peut lire ceux des autres. La suppression d'une conversation
efface son dossier (au démarrage suivant si la VM est arrêtée).

Une mise à jour du proxy peut apporter une nouvelle image. La machine
garde ses écritures ; unkernel note le changement d'image (identifiant
`llm-proxy-alpine-<empreinte>`). Une copie de la base des paquets faite par
un `apk add` antérieur masque celle de la nouvelle image jusqu'au prochain
`apk upgrade`.

**Un seul onglet garde la machine** à la fois. Un deuxième onglet la
démarre en mémoire, depuis une copie si elle fait au plus 64 Mo, sinon
depuis une machine neuve, et le panneau l'indique : ce qu'il y écrit est
perdu à sa fermeture. Cet onglet ne migre ni n'efface rien sur la machine
gardée : une conversation supprimée attend le prochain démarrage de la
machine gardée. La machine part aussi en mémoire quand le navigateur refuse
IndexedDB (navigation privée, quota atteint).

**La VM sert une conversation à la fois** : celle qui l'utilise. Passer à
une autre conversation déplace `/work` et ouvre un terminal neuf, sans
redémarrer. Le panneau affiche uniquement la VM de sa conversation. Si le
modèle d'une autre conversation utilise la VM (sa réponse continue en
arrière-plan), le panneau le signale, masque le terminal et propose *La
reprendre pour celle-ci*. Les commandes saisies pendant le démarrage sont
conservées et envoyées lorsque la VM est prête.

Une conversation dont le [réseau](#le-réseau) est réglé autrement redémarre
la VM : les programmes en cours des autres s'arrêtent, leurs fichiers
restent. Si une autre conversation n'a les siens qu'en mémoire (incognito,
machine non conservée), tout redémarrage demandé ailleurs est refusé avec un
message : arrêter d'abord la VM depuis le panneau de cette autre
conversation.

## Le modèle tape dans le terminal

Lorsque le panneau Terminal est **ouvert** sur la conversation (le modèle
l'ouvre en utilisant la VM), `run_shell` **tape la commande dans le
terminal** de l'utilisateur, qui en voit l'exécution : une commande d'une
ligne telle quelle, ou un script multiligne dans un bloc `( … )`. Bash
affiche le bloc ligne à ligne (invite `>`) et l'exécute d'un coup. Il s'agit
d'un sous-shell : un `exit` ou un `cd` du script ne modifie pas le shell de
l'utilisateur. La consigne indique au modèle que le terminal est ouvert ;
les demandes « lance le script » ou « montre-moi les fichiers » suffisent.
Le modèle reçoit la sortie et le code de sortie ; si la commande échoue et
que l'outil [`solution`](outils-heberges.md#solutions-gardées-solution) est
coché, un rappel l'invite à y chercher l'erreur.

- **Une commande qui dépasse le délai** (un serveur, une boucle, `top`)
  reste dans le terminal à la disposition de l'utilisateur, qui l'arrête
  avec Ctrl-C. Le modèle en est informé ; la consigne lui demande de définir
  un `timeout` court pour ce type de commande.
- **Un terminal occupé** — commande en cours ou ligne en saisie — n'est
  **jamais** modifié : la commande passe par le canal invisible et le
  résultat le signale.
- **Un script de plus de 6 000 caractères** ou contenant des tabulations
  (qui déclencheraient la complétion de bash lors de la saisie) passe par le
  canal invisible ; le résultat le signale.
- `terminal: false` exécute sans afficher la commande, même lorsque le
  panneau est ouvert.

La page détecte la fin d'une commande grâce aux séquences **OSC 633** émises
par bash dans le terminal. xterm.js ne les affiche pas ; le mécanisme est
analogue à l'intégration shell de VS Code (`guest/bashrc`). `PS0` émet `C`
au démarrage d'une commande et `PROMPT_COMMAND` émet `D;<code>` au retour de
l'invite. La sortie correspond au texte affiché entre ces marqueurs, après
retrait des séquences d'échappement.

## Le dossier ouvert

Le [dossier ouvert](chat.md#dossier-ouvert) dans la conversation se lit dans
la VM sous `/folder`, sans copie : le modèle y lance `rg`, un script ou des
tests, et l'utilisateur le parcourt dans le terminal. Il contient les mêmes
fichiers que pour les outils `folder_*` (ni `.git`, ni `node_modules`…).

- **En lecture seule** : une écriture dans `/folder` échoue. Le modèle copie
  dans `/work` ce qu'il veut modifier, et propose ses écritures par
  `folder_edit` ou `folder_write`, avec leur diff.
- **À jour** : dans Chrome et Edge, un fichier modifié sur le disque se lit
  dans sa nouvelle version, au plus une seconde après. Dans les autres
  navigateurs, la VM lit les fichiers tels qu'à l'ouverture du dossier. Un
  fichier créé hors de la page n'apparaît qu'en rouvrant le dossier.
- **Pas avec le réseau** : tant que le réseau de la VM est ouvert pour la
  conversation, `/folder` est absent. Le modèle nomme alors dans `files` les
  fichiers dont il a besoin.
- **Pour une conversation** : `/folder` montre le dossier de celle qui
  utilise la machine, et change avec elle. La machine étant commune, un
  programme qu'une autre conversation a laissé en arrière-plan peut le lire.

## Pièces jointes

Les fichiers que l'utilisateur joint à ses messages, de tout type, sont dans
`/work` sous leur nom, sans que le modèle les demande. La page les y copie
avant l'opération qui suit leur envoi : une commande, une lecture, l'ouverture
du terminal.

- **Une fois chacune** : un fichier que le modèle ou l'utilisateur a modifié
  ou effacé reste tel quel. Pour retrouver l'original, le modèle le nomme dans
  `files`.
- **Un fichier joint de nouveau** sous le même nom, ou un message modifié et
  renvoyé, remplace celui de `/work`.
- **`/work` vidé** (*Repartir de zéro*, `reset`) : elles y reviennent.
- **Une copie qui échoue** est signalée dans le panneau, et refaite à
  l'opération suivante.

Celles déjà copiées sont notées à côté du dossier de la conversation, dans
`/conversations/<id>.attachments`. Si ce relevé est illisible, rien n'est
copié, pour ne pas écraser un fichier modifié : le panneau le signale, et
*Repartir de zéro* les remet toutes.

## Fichiers de `/work`

Le bouton **Fichiers** du panneau montre l'arborescence de `/work`, avec la
taille et la date de chaque fichier, même pendant qu'une commande tourne. Un
clic ouvre un fichier texte jusqu'à 5 Mo (aperçu, copie, téléchargement) et
télécharge les autres ; ↓ télécharge le fichier. La liste est relue à
l'ouverture, à la fin d'un script du modèle et par ↻. Elle s'arrête à 1 000
fichiers et ne montre pas les fichiers cachés ; un fichier de plus de 100 Mo
ne se lit pas ainsi (*Télécharger* donne tout `/work`).

## Aperçu d'une appli web

Un serveur lancé dans la VM, par le modèle ou dans le terminal
(`python3 -m http.server 8000`, `python3 app.py`…), se consulte par le bouton
**Aperçu** du panneau, même **réseau coupé** ; ouvert avant le serveur, il
l'attend. Une barre d'adresse choisit le port, parmi ceux où un serveur
écoute, et la page ; son bouton recharge les deux.

- **Isolée comme un artifact** : la page de l'appli est dans un cadre sans
  accès à celle du proxy ni à la session, sous la même
  [politique de contenu](chat.md#artifacts). Elle ne joint que des serveurs de
  la VM ; scripts et styles des CDN autorisés aux artifacts se chargent aussi.
- **Fonctionnent** : liens, formulaires (envoi de fichiers compris),
  redirections, cookies, `fetch` et `XMLHttpRequest`, images, une API sur un
  autre port de `localhost`. Les cookies vivent jusqu'au redémarrage de la VM,
  `localStorage` jusqu'à la fermeture de l'aperçu.
- **Ne fonctionnent pas** : WebSocket et flux d'événements, `XMLHttpRequest`
  synchrone, modules qui en importent d'autres par fichier (le serveur de
  développement de Vite), navigation par `location` ou `history`,
  `document.cookie`, vidéo et son.
- **Bornes** : une réponse fait au plus 20 Mo et arrive en 30 s.

## Le réseau

Le réseau est coupé par défaut : la VM n'a pas de carte réseau. Le bouton
**Réseau** du panneau l'active pour **cette conversation**
(`conv.linuxNetwork`, conservé avec elle), après un avertissement comme
pour un artifact. Le code exécuté dans la VM, qu'il ait été écrit par le
modèle ou par l'utilisateur, peut alors transmettre à un site qui
l'accepte tout ce que contient la machine, dossiers des autres
conversations compris ; du code déposé plus tôt, sans réseau, peut
s'exécuter à ce moment.

Le bouton n'existe que pour les comptes autorisés par `[ui].linux_relay`
(ci-dessous) ; les autres comptes n'ont pas de réseau dans la VM.

### Le relais (Wisp)

`[ui].linux_relay` définit les comptes autorisés (`"*"` pour tous les
comptes actifs, ou des adresses de compte ; valeur vide par défaut). La page
lit cette configuration dans `/ui/session` (`chat.linux_relay`).

Au démarrage d'une VM avec réseau, la page demande un jeton
(`POST /ui/linux/relay`, avec sa session ; valable 24 h). La VM ouvre alors
un WebSocket vers `/ui/linux/wisp/<jeton>` : le protocole
[Wisp](https://github.com/MercuryWorkshop/wisp-protocol) v1, celui du
réseau d'unkernel dans le navigateur. La pile TCP/IP est celle du noyau de
l'invité ; chaque connexion TCP de l'invité devient un flux Wisp, que le
proxy ouvre vers la cible (`ui/linux_relay.py`) : https, `apk add` et
`git clone` marchent (ssh après `apk add openssh-client`).

Le trafic **sort du serveur**. Le relais se connecte uniquement aux
adresses publiques (`tools/net.py`, `is_public`) : il ne peut pas atteindre
le réseau local, Tailscale, le loopback ou les conteneurs voisins, quelle
que soit la valeur de `[tools.net].allow_private`. Dans l'invité, chaque
nom reçoit une adresse de remplacement (198.18.0.0/15) ; le relais reçoit
le nom, le résout lui-même et juge l'adresse obtenue, pas le domaine. Les
listes de domaines de `[tools.net]` ne s'appliquent pas. Les ports
configurés dans `[ui].linux_relay_blocked_ports` sont refusés (25 par
défaut), ainsi que UDP. Limites : 64 flux par VM, 4 relais ouverts par
compte et `[ui].linux_relay_max_bytes` octets par compte sur 24 h, dans
les deux sens (2 Go par défaut). Une fois cette limite atteinte, les
connexions du compte sont fermées jusqu'à la fenêtre suivante. Une
connexion sans trafic pendant `[ui].linux_relay_idle_seconds` (900 s) est
fermée. La valeur 0 désactive l'une ou l'autre limite. Chaque connexion
est consignée (compte, cible).

Le droit est vérifié à chaque connexion WebSocket : un compte bloqué perd
l'accès au relais à la reconnexion suivante.

## Éditer les fichiers de la VM

Pour modifier un fichier, le modèle utilise les mêmes outils que pour un
artifact plutôt que `sed` ou un heredoc dans `run_shell` : il recherche le
fichier et le passage concerné, lit le texte exact, puis remplace ce
passage. La logique est partagée avec `grep_artifact`, `read_artifact` et
`edit_artifact` (`tools/text.js`).

| Outil | Rôle |
|---|---|
| `shell_grep` | `pattern` (texte, ou expression régulière JavaScript avec `regex`) dans un fichier ou un dossier (`path`, défaut `/work` ; récursif, fichiers et dossiers cachés exclus, 500 fichiers d'1 Mo au plus) : les lignes trouvées, numérotées, avec `context` lignes autour, fichier par fichier, 60 au plus |
| `shell_read` | un fichier texte, entier, ou une tranche de lignes numérotées (`start_line`, `end_line`, 400 lignes au plus) ; au-delà de 60 000 caractères, la première tranche, avec où reprendre |
| `shell_edit` | des retouches (`old_string` exact et unique → `new_string`, ou `regex` avec groupes `$1`, `replace_all`, `ignore_case`) : toutes ou aucune, le fichier garde ses droits |
| `shell_write` | un fichier entier, créé (dossiers compris) ou remplacé |

Les chemins peuvent être absolus ou relatifs à `/work`. Un fichier binaire,
un dossier passé à `shell_read` ou un fichier absent provoque une erreur
explicite. Comme les scripts, les fichiers passent par l'entrée et la sortie
d'un programme de l'invité. Dans l'historique, les lectures, recherches et
écritures précédentes ne sont pas rejouées au modèle, car le fichier a pu
changer depuis.

## Côté modèle : `run_shell`

| Paramètre | Rôle |
|---|---|
| `script` | le script bash, exécuté dans `/work`, sans entrée standard |
| `files` | des fichiers du **dossier ouvert**, copiés sous `/work` à leur chemin (`..` refusé) ; ou une pièce jointe, dont l'original est recopié ; ils ne partent pas au modèle |
| `timeout` | en secondes : 60 par défaut, 600 au plus ; le script est tué au-delà (code 137) |
| `reset` | vider le `/work` de la conversation et redémarrer la VM |
| `terminal` | `false` : ne pas taper la commande dans le terminal ouvert (défaut : la taper) |

Le résultat contient le code de sortie, puis la sortie combinée (stdout et
stderr). Au-delà de 20 000 caractères, il conserve le début et principalement
la fin, où les erreurs sont souvent indiquées.

Les fichiers créés ou modifiés sous **`/out`** pendant l'appel sont joints
sous la réponse, comme avec `run_php`. Un fichier texte s'ouvre en aperçu ;
une image s'affiche et est transmise au modèle s'il lit les images ; tout
autre fichier (une archive, un PDF…) se télécharge. Les
fichiers **restent dans la VM** : `/out` est un lien vers `/work/out`, qui
est conservé avec `/work`. Le terminal affiche donc les mêmes fichiers que
la réponse.

## Comment elle tourne dans la page

```
page (chat)                                 Worker (vendor/linux/worker.js)
───────────                                 ───────────────────────────────
run_shell ──► linuxvm.js ──postMessage──►  SDK unkernel + vm.js (le pilote)
LinuxPanel ─┘   │                            │  exec() : les scripts du modèle
                ▼                            │  pty    : le bash du terminal
           xterm.js (le terminal)            │  http() : les serveurs (aperçu)
           preview.js (l'aperçu)             ▼
                                        noyau Linux (unkernel.wasm)
                                          ├─ linux.erofs   lu par plages (HTTP)
                                          └─ disque de données (IndexedDB)
```

- **Le noyau s'exécute dans un Worker** de la page, qui charge le SDK
  d'unkernel tel que publié (`vendor/linux/unkernel-<version>/`), le
  pilote (`vm.js`), l'image par requêtes de plages et le disque de données.
  La page reste fluide pendant les calculs.
- **Le cloisonnement est celui de la VM** : le code de l'invité tourne dans
  l'émulateur et n'exécute pas de JavaScript. Il ne parle à la page que par
  les périphériques du SDK (terminal, vsock, réseau par le relais).
- **Le terminal** (xterm.js) est un élément de la page, posé dans le corps
  du panneau quand celui-ci est ouvert, rangé hors de l'écran sinon.
- **Deux accès**, tous deux par vsock entre le SDK et l'invité :
  - le terminal de l'utilisateur est un bash interactif sur un pty
    (`spawn` du SDK), root, dans `/work` ; relancé s'il se termine ;
  - le modèle passe par des programmes sur des tubes (`exec` du SDK) :
    l'entrée, la sortie et le code de sortie, invisibles dans le terminal.

- **L'aperçu** passe par un pont : le cadre demande à la page, par message,
  ce que l'appli demande à son serveur ; le pilote l'obtient par le `curl` de
  l'invité, qui suit les redirections et garde les cookies
  (`/run/preview-cookies`), pendant qu'une commande tourne au besoin.

Un appel `run_shell` suit les étapes suivantes (`vm.mjs`) :

1. `/work` et `/out` sont reposés vers le dossier de la conversation, puis
   les fichiers fournis écrits sous `/work` par l'entrée standard d'un
   programme de l'invité, et le script du modèle sous `/tmp`.
2. Une enveloppe bash relève `/out`, lance le script avec `timeout` (sortie
   et erreurs mêlées), puis archive dans `/tmp` les fichiers de `/out`
   nouveaux ou modifiés.
3. La page lit la sortie, le code de sortie, puis l'archive de `/out`, et
   pousse les écritures vers le disque.

## Construire la VM

Avec Docker (BuildKit activé par défaut) et un accès au réseau (paquets
Alpine), exécuter :

```bash
proxy/linux/build.sh       # → proxy/llm_proxy/ui/web/static/vendor/linux/
```

Le script exécute les étapes `linux-tree`, `linux-erofs` et `linux` de
`proxy/Dockerfile`, puis exporte leur résultat. Le premier build télécharge
environ 110 Mo de paquets, puis compresse l'image sur tous les cœurs (2 à
5 min) ; les builds suivants sont plus rapides grâce au cache. L'image du
proxy (`docker compose up -d --build`) construit la même VM avec les mêmes
étapes ; aucune opération manuelle supplémentaire n'est nécessaire en
production.

Hors Docker, la page sert la VM lorsque `vendor/linux/` existe. Sinon,
`run_shell` et le panneau indiquent que la VM est absente et qu'elle doit
être construite avec `proxy/linux/build.sh`.

### Les étapes

| Étape (`proxy/Dockerfile`) | Ce qu'elle fait |
|---|---|
| `linux-tree` (depuis l'étape `wasm`, où unkernel est installé) | `node /linux/tree.mjs` démarre sous Node l'Alpine publiée avec unkernel, avec le réseau de l'hôte. Dans l'invité, elle copie sa racine, y installe `LINUX_PACKAGES` avec les dépôts `main` et `community` d'Alpine (`apk --root` : les scripts des paquets s'exécutent, l'architecture est la même ; c'est ainsi que le build d'unkernel ajoute ses propres paquets), retire pages de manuel, documentation, cache apk et tests Python, ajoute la configuration de `proxy/linux/guest/` et l'identifiant de l'image, puis exporte l'arborescence (`tree.tar`) et la liste des paquets. |
| `linux-erofs` (`alpine:3.24.2`) | Compile erofs-utils 1.9.4 (la version de l'outillage d'unkernel) avec zstd, dont celui d'Alpine est dépourvu, et crée `linux.erofs` (zstd niveau 19, jusqu'à 256 Ko compressés d'un tenant), étiquetée `kwroot` comme l'attend l'initramfs d'unkernel. |
| `linux` (depuis l'étape `wasm`) | `node /linux/image.mjs` démarre l'image avec le pilote, sur un disque de données neuf tiré du modèle du noyau, puis **la vérifie** : un script exécute `python3`, lit un fichier fourni et écrit dans `/out` ; une commande tapée dans le terminal rend son code de sortie ; `/folder` se lit et ne s'écrit pas ; les outils annoncés au modèle (`tcc`, pandas, Excel, graphique, PDF…) tournent, pour ceux que l'image contient ; un serveur de l'invité répond (redirection, cookie) pendant qu'une commande tourne ; après un redémarrage, le fichier de `/out` est toujours là. En cas d'échec, le build échoue. Il produit `vendor/linux/`. |
| `linux-vendor` | Exporte uniquement les fichiers de la VM pour `build.sh` (`--output`). |

### Les fichiers produits (`vendor/linux/`)

| Fichier | Rôle | Taille |
|---|---|---|
| `linux.erofs` | le système, en lecture seule | ≈ 84 Mo |
| `unkernel-<version>/` | le SDK pour le navigateur tel que publié (`web.mjs`, `_chunks/`) et le noyau (`unkernel.wasm`, avec son initramfs et le modèle du disque de données) ; la version dans le nom, car ses modules s'importent entre eux sans empreinte | 15 Mo |
| `vm.js`, `worker.js` | le pilote (`proxy/linux/vm.mjs`) et le Worker de la page (`proxy/linux/worker.mjs`) | 20 Ko |
| `manifest.json` | version d'unkernel, chemin du SDK, temps de démarrage, tailles, paquets | — |
| `packages.txt`, `LICENSE-*`, `THIRD-PARTY.md` | les paquets de l'invité, les licences | — |

Le terminal, xterm.js, est servi avec les autres runtimes
(`vendor/xterm.js`, `vendor/xterm.css`), par `npm run build` dans
`proxy/wasm`.

### Les sources (`proxy/linux/`)

| Fichier | Rôle |
|---|---|
| `build.sh` | le build local (ci-dessus) |
| `tree.mjs` | l'arborescence : les paquets installés, nettoyés, exportés |
| `image.mjs` | la vérification de l'image, et `vendor/linux/` |
| `vm.mjs` | le **pilote**, le même au build (Node) et dans la page (Worker) : démarrage, dossier de la conversation, dossier ouvert, `exec`, le terminal |
| `worker.mjs` | le Worker de la page : le SDK, le disque de données (un onglet à la fois), le relais, les messages de la page |
| `guest/bashrc` | le bash du terminal (`/etc/vm-bashrc`) : invite `\w# `, repères OSC 633 |

### Ajouter des paquets

Les paquets inclus au build sont disponibles sans réseau. Avec le réseau
ouvert, `apk add` installe un paquet des dépôts `main` et `community` sur la
machine, qui le garde ; le premier appel télécharge leurs index (3 Mo). Python
n'a pas pip : ses bibliothèques s'installent en paquets Alpine (`py3-*`).
Définir les paquets du build avec `LINUX_PACKAGES`, une liste de paquets
Alpine **aarch64** :

```bash
LINUX_PACKAGES="bash python3 jq sqlite git coreutils" proxy/linux/build.sh
```

Pour configurer l'image du proxy, transmettre la même variable comme
argument de build dans `docker-compose.override.yml` :

```yaml
services:
  albert-proxy:
    build:
      args:
        LINUX_PACKAGES: "bash python3 jq sqlite git coreutils"
```

Un paquet supplémentaire alourdit l'image du proxy ; le navigateur, lui, ne
télécharge que ce qui sert. La description de `run_shell` (`[run_shell]` de
`prompts/page.toml`) doit rester cohérente avec les outils disponibles dans
la VM : l'adapter dans *Configuration → Prompts* si la liste en retire. Sans
`tzdata`, la VM est à l'heure UTC. La
configuration par défaut (`LINUX_PACKAGES` dans `proxy/Dockerfile`) produit
une image d'environ 84 Mo ; `build.sh` affiche la taille obtenue.

### Mettre à jour unkernel

La version d'unkernel est fixée dans `proxy/wasm/package.json` (`npm i
--save-exact unkernel@<version>`). L'étape `linux-tree` part de l'Alpine
publiée avec cette version (`fetchDistro`), et le pilote utilise son SDK :
après une mise à jour, reconstruire la VM. Le build Docker le fait
automatiquement ; `build.sh` effectue cette opération sur une machine de
développement. Le projet évolue vite : la vérification du build attrape
une API qui a changé.

Le pilote (`vm.js`), le Worker (`worker.js`) et le SDK doivent
**correspondre**. Un proxy placé devant la page peut mettre les fichiers
`.js` en cache indépendamment des demandes du navigateur. Par exemple, Nginx
Proxy Manager avec *Cache Assets* les conserve 30 min. La page demande donc
chaque fichier de `vendor/` **avec son empreinte** (`vm.js?v=db5a66eba01e`),
lue dans le `versions.json` du dossier. Ce fichier est généré au build et
n'est jamais mis en cache. Une modification change l'adresse du fichier ;
une version inchangée conserve la même adresse et n'est pas retéléchargée
(`chat/tools/sandbox/vendor.js`).

L'image `linux.erofs` porte son empreinte dans le chemin
(`vendor/@db5a66eba01e/linux/linux.erofs`) : le SDK la lit par blocs et ne
les laisse au cache du navigateur que si l'adresse n'a pas de requête. Ils y
restent après une mise à jour du proxy qui ne change pas l'image. L'`ETag`
de tous ces fichiers est l'empreinte de leur contenu, pas leur date.

## Licences

- **unkernel** : le noyau (`unkernel.wasm`) GPL-2.0, le SDK MIT ;
  `THIRD-PARTY.md` liste le reste.
- **xterm.js** : MIT.
- **L'invité**, dans `linux.erofs` : busybox (GPL-2.0), bash (GPL-3.0+),
  Python (PSF), musl (MIT), et les licences des autres paquets.

La distribution de l'image implique la distribution de ces binaires. Leurs
sources correspondent aux versions exactes des paquets Alpine Linux
(aports) répertoriées dans `vendor/linux/packages.txt` ; celles du noyau,
au dépôt d'unkernel à la version fixée.

## Limites

- **Réseau coupé par défaut** ; lorsqu'il est activé, les comptes autorisés
  par `[ui].linux_relay` accèdent à Internet via le relais du proxy. Les
  autres comptes n'ont pas de réseau dans la VM. Ni UDP, ni IPv6.
- **Navigateurs récents** : sans JSPI (WebAssembly), la VM ne démarre pas
  et le panneau affiche la raison.
- **aarch64** : les binaires sont ceux d'Alpine aarch64.
- **Calcul émulé** : le code des programmes est émulé (avec un JIT), donc
  plus lent que la machine hôte ; le noyau, lui, est compilé.
- **Pas de document Word ni PowerPoint** : Alpine n'a pas de paquet pour
  python-docx ni python-pptx, et pip n'est pas installé.
- **Un seul utilisateur, root** : le modèle et l'utilisateur sont root sur
  la même machine et accèdent aux mêmes fichiers.
- **Une machine par navigateur**, gardée par un seul onglet à la fois ;
  vider les données du site dans le navigateur l'efface. Le disque de
  données fait 4 Go au plus.
- **Le terminal** affiche les commandes exécutées par le modèle, sauf les
  scripts très longs ou contenant des tabulations, qui passent par le canal
  invisible (la puce de l'appel dans le fil l'indique). Les outils
  `shell_*` ne sont pas affichés dans le terminal.
