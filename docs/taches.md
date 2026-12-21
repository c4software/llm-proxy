# Tâches longues

Une tâche longue est une consigne que le proxy mène seul, tour après tour,
dans une conversation du chat, sans navigateur : il relance le modèle
jusqu'à ce que celui-ci dise la tâche finie, ou jusqu'à l'échéance donnée
au lancement. La page peut être fermée ; la conversation montre chaque
tour, et la tâche s'arrête depuis le chat.

Pour une tâche à une heure donnée, ou récurrente, voir les
[Rappels](rappels.md).

## Activer

Les tâches longues exigent `[tasks].enabled = true`, `[ui].chat` et
`[chat].hosted_tools` (leurs outils `clock` et `finish_task` sont
hébergés), ainsi que des comptes OIDC ou des clés `[proxy].api_keys` : sur
un proxy ouvert, elles sont refusées (`403`). Les réglages sont décrits dans
[Configuration](configuration.md#tasks).

Chaque tour renvoie toute la conversation au modèle : une tâche de 40
tours coûte bien plus qu'une question. Activer
[`[fair_share].tokens_per_hour`](configuration.md#fair_share) borne ce
qu'un compte dépense.

## Lancer une tâche

Dans le chat, la commande `/task <durée> <consigne>` lance une tâche dans
la conversation affichée, avec son modèle et ses outils hébergés. La durée
s'écrit en minutes (`90`) ou en heures (`3h`, `2h30`) ; elle va de
1 minute à `[tasks].max_minutes` (240 par défaut, soit 4 h). Le temps
restant s'affiche en heures au-delà d'une heure (`3 h 12`). La tâche est
refusée :

- dans une conversation incognito ;
- si une tâche court déjà dans la conversation (`409`) ;
- au-delà de `[tasks].max_running_per_account` tâches en cours pour le
  compte (1 par défaut, `429`).

Le modèle, les outils et les droits d'outils de la clé sont figés au
lancement. À chaque tour, le compte ou la clé est revérifié, et les droits
sont croisés avec ceux d'aujourd'hui, comme pour un
[rappel](rappels.md#ce-quun-rappel-emporte).

## Un tour

Chaque tour est un message de la conversation, marqué comme venant du
proxy : la consigne au premier tour, puis « continue » ; le modèle y lit le
numéro du tour et le temps restant. Il reçoit tout l'historique de la
conversation (après son dernier résumé), ses outils hébergés, et deux
outils de plus :

- `clock` : l'heure, l'échéance de la tâche et le temps restant ;
- `finish_task` : la tâche est finie (`done`) ou bloquée sans
  l'utilisateur (`blocked`), avec un résumé.

Les plafonds d'appels d'outils (`[tools].max_calls` et celui de chaque
outil) valent par tour. Atteints, le modèle est prié de clore le tour par
un point d'étape, pas de conclure la tâche : le tour suivant repart avec
un budget plein.

Avec [`[tools.code_execution].tasks_only`](configuration.md#toolscode_execution),
`code_execution` s'y ajoute d'office : l'outil n'est offert qu'aux tâches,
jamais aux clients d'API ni au chat de la page.

La réponse est rangée entière dans la conversation : le tour suivant
retrouve les appels d'outils et le bac de `code_execution` du précédent.
Seuls les `[tasks].full_rounds` derniers échanges d'outils (2 par
défaut) sont renvoyés entiers au modèle ; un tour qui n'appelle aucun
outil du proxy n'en produit pas. Les échanges plus anciens le sont
condensés : d'un résultat d'outil, ou d'un argument texte de premier
niveau, de plus de 1000 caractères, il ne reçoit que les 500 premiers et
la taille du reste. Les fichiers du bac, eux, restent entiers.

La première fois que le modèle dit la tâche finie, le proxy lui demande de
la vérifier (relire, tester, chercher ce qui manque) avant de l'accepter :
`[tasks].verify_nudges` relances (1 par défaut).

Un tour commencé avant l'échéance va au bout, 5 minutes au plus au-delà.
`[tasks].parallel` tours sont menés en même temps, tous comptes confondus
(2 par défaut).

## Dossier de travail

Le bac de `code_execution` d'une tâche est celui de sa conversation : une
tâche relancée dans la même conversation retrouve `/work`, même après un
redémarrage du proxy, tant que le bac vit (voir
[Un bac par conversation](execution-de-code.md#un-bac-par-conversation)).

- Avant le premier tour, un bac qui ne vivrait pas jusqu'à l'échéance
  (plus 5 minutes) est archivé, puis remplacé par un bac neuf où
  l'archive est dépliée ; s'il ne peut pas être archivé, il est gardé tel
  quel. Un bac absent (expiré, exécuteur redémarré) reçoit la dernière
  archive de la conversation.
- À l'issue de la tâche, arrêtée comprise, `/work` est archivé (tar.gz,
  sans `__pycache__`, `node_modules` ni `.cache` ; `workspace.tar.gz` dans
  `/work`). Une archive au-delà de la borne d'un
  [fichier produit](execution-de-code.md#fichiers-produits) (5 Mo côté
  exécuteur) n'est pas gardée. Le proxy la refait avant de la ranger :
  seuls les fichiers réguliers et les dossiers, sous des chemins relatifs
  sans `..`, 256 Mo et 20 000 entrées au plus une fois dépliée.
- La dernière archive d'une conversation est rangée avec l'historique
  (`conversations.db`, sauvegardé avec lui) et se télécharge depuis le
  chat ; elle disparaît avec la conversation, qui détruit aussi son bac.

Un bac vit au plus `SANDBOX_LIFETIME` (6 h par défaut, côté exécuteur) :
le garder au-delà de `[tasks].max_minutes` plus 5 minutes. Sinon, le
journal du proxy le signale au lancement d'une tâche.

## Issue

| Statut | Quand |
|---|---|
| `running` | En cours |
| `done` | Le modèle a dit la tâche finie, après la vérification |
| `incomplete` | Échéance atteinte, `[tasks].max_rounds` tours atteints (120 par défaut), contexte du modèle plein, tâche bloquée (`blocked`), ou proxy redémarré pendant elle |
| `stopped` | Arrêtée depuis le chat, ou conversation supprimée |
| `failed` | Erreur du backend, compte bloqué ou clé retirée |

Une erreur passagère du backend (429, 5xx, panne) est réessayée
`[tasks].retries` fois (3 par défaut), après 10, 30 puis 90 secondes, sauf
si l'attente dépasse l'échéance : le tour en erreur est retiré de la
conversation, puis redonné tel quel (une relance de vérification reste une
vérification). Un tour qui attend son créneau au-delà de l'échéance n'est
pas mené.

Une tâche ne reprend pas après un redémarrage du proxy : elle passe
`incomplete`. Les 50 dernières tâches finies d'un compte sont gardées.

## Dans le chat

Pendant une tâche, la conversation affiche un bandeau : temps restant,
bouton *Arrêter*. La réponse du tour en cours se remplit au fil de l'eau :
le proxy y range toutes les 4 secondes au plus le texte déjà écrit, le
raisonnement et les appels d'outils (en cours, puis finis avec un aperçu du
résultat) ; la page la relit toutes les 3 secondes. Tant qu'elle est
vide, elle indique « relecture du contexte (≈ N tokens) » : le modèle relit
l'historique avant d'écrire. La saisie y est
bloquée : le proxy refuse aussi d'y enregistrer un message ou une
modification (`409`, type `task_running`), sauf le titre, qui se change
à part (`PATCH /ui/conversations/{id}`). Arrêter la tâche range sa
réponse en cours comme interrompue. Une conversation neuve lancée par
`/task` prend pour titre le début de la consigne.

Le bouton *Fichiers* du bandeau ouvre, dans le panneau des artifacts, la
**vue en direct** du dossier de travail : l'arborescence de `/work` dans le
bac de la conversation et la source colorée du fichier choisi (l'aperçu pour
un HTML), relues toutes les 10 secondes tant que la vue est ouverte. Elle
lit le bac sans attendre le programme en cours et sans rien y écrire ; le
modèle n'en sait rien. N'y figurent que les fichiers texte : ni les fichiers
ou dossiers cachés, ni `__pycache__`, `node_modules` ou `target`, ni un
fichier de plus de 256 ko ; 300 fichiers et 8 Mo au plus. *Télécharger* du
panneau en fait un `.zip`.

Hors tâche, une conversation qui a une archive de son
[dossier de travail](#dossier-de-travail) affiche un lien pour la
télécharger. Le chat ne travaille pas dans le bac de la tâche : l'outil
`run_shell` de la page a sa propre VM, dont `/work` est un autre dossier.

## Routes

Sous le cookie de `/ui`, pour le compte connecté seulement ; `403` sur un
proxy ouvert.

| Route | Rôle |
|---|---|
| `GET /ui/tasks` | `{tasks, max_minutes, max_running, workspaces}` : les tâches du compte, la plus récente d'abord ; `workspaces` : par conversation, l'archive gardée (`size` en octets, `created` en secondes) |
| `POST /ui/tasks` | `{conversation, prompt, minutes, model?}` → `201` la tâche, lancée ; `404` conversation inconnue |
| `GET /ui/tasks/{id}` | Une tâche |
| `POST /ui/tasks/{id}/stop` | L'arrête ; `409` si elle ne courait plus |
| `GET /ui/conversations/{id}/workspace` | L'archive du [dossier de travail](#dossier-de-travail) de la conversation (`application/gzip`, téléchargée) ; `404` sans archive |
| `GET /ui/conversations/{id}/workspace/live` | `{open, files, skipped, refresh}` : les fichiers texte du bac de la conversation (`files` : `path`, `size`, `content`), les fichiers écartés (`skipped` : `name`, `reason`), l'intervalle de relecture (`refresh`, en secondes) ; `open` faux sans bac ; `404` conversation inconnue, `503` exécuteur injoignable ou trop ancien |

Une tâche rendue porte `id`, `conversation`, `prompt`, `model`, `tools`,
`deadline`, `status`, `rounds`, `nudges`, `created`, `updated` (dates en
secondes), `error` et `summary` ; ni la clé ni les droits.
