# Musique

L'onglet *Musique* du tableau de bord compose un morceau, chanté ou
instrumental, à partir d'un style et de paroles, par le modèle de musique
d'un backend. Les morceaux sont gardés en MP3 dans la bibliothèque du
compte connecté.

## Mise en route

1. Un backend qui sert `POST /v1/audio/music` : la capacité
   `audio_generation` de gufo (expérimentale), par exemple derrière
   llama-swap (régler alors `[music].path`, voir
   [Le backend](#le-backend)). Le modèle doit figurer dans le `/v1/models`
   du backend.
2. `[music].model = "<backend>/<modèle>"` dans `data/config.toml`
   (réglages : [`[music]`](configuration.md#music)), puis redémarrer.
3. ffmpeg, qui convertit le WAV du backend en MP3. L'image Docker du proxy
   l'embarque ; hors conteneur, l'installer ou régler `[music].ffmpeg`.
   Sans lui, aucune génération n'est lancée et le démarrage le signale.

L'onglet n'apparaît (icône note de musique en bas du menu latéral) que si
`[music].model` est rempli **et** que son backend le liste dans son
catalogue. Le catalogue est relu au plus toutes les
[`[proxy].catalog_ttl`](configuration.md#proxy) secondes : un modèle
configuré avant d'être servi fait apparaître l'onglet dès que le backend
le publie, sans redémarrage.

Quand le backend ne liste plus le modèle (éteint, modèle retiré), l'onglet
reste visible pour un compte qui a déjà des morceaux : sa bibliothèque se
lit, se télécharge et se supprime, mais *Générer* et *Régénérer* sont
désactivés (« Modèle de musique indisponible. »). Un compte sans morceau
ne voit pas l'onglet.

## Composer

- **Titre** (facultatif) : coupé au mot à 80 caractères ; vide, le style
  sert de titre.
- **Style** (requis, sur plusieurs lignes, sans longueur maximale : il
  part tel quel au modèle), **Paroles** (balisées `[Verse]`, `[Chorus]`,
  `[Bridge]`… ; vides, ou des balises seules : un
  [instrumental](#instrumental)), **Graine** (facultative ; vide, le
  proxy en tire une).
- **Générer** : le proxy mène la génération dans une tâche de fond. La page
  peut se fermer ; le morceau arrive dans la bibliothèque, qui se met à
  jour. Tant qu'elle court, fermer l'onglet, le recharger ou quitter
  l'application demande confirmation (celle du navigateur) ; changer de
  vue dans le tableau de bord, non. La page affiche l'état tant que la génération court (en file
  d'attente, en cours depuis N secondes), puis seulement un échec et sa
  raison (le champ refusé par le modèle, son indisponibilité, le délai
  dépassé, la bibliothèque pleine). *Annuler* arrête la génération
  côté proxy : elle n'entre pas dans la bibliothèque (sauf si
  l'enregistrement avait déjà commencé : le morceau est alors gardé). Le
  backend, lui, n'en est pas prévenu : voir [Le backend](#le-backend).

Une seule génération à la fois par compte (`409`). Les générations de tous
les comptes passent au backend l'une après l'autre ; au plus
`[music].queue` sont en file ou en cours (`429` au-delà). L'état d'une
génération finie reste lisible une heure.

## Instrumental

Sans un mot dans les paroles, le morceau est instrumental. Des paroles
vides n'y suffisent pas : YuE2 écrit quand même une mélodie pour la voix.
Le proxy procède en deux requêtes, selon la méthode des auteurs de YuE2 :

1. le modèle écrit la partition (`plan_only`), d'après le style et les
   balises données, à défaut `[Intro]`, `[Verse]`, `[Chorus]`, `[Outro]` ;
2. la mélodie du chant passe à l'instrument, la voix ne gardant que ses
   accords, et le modèle joue cette partition (`score`). Dans une mesure
   chantée, elle remplace ce que l'instrument y jouait.

Les deux demandent aussi « no vocals » dans le style, que la bibliothèque
garde tel qu'il a été saisi. Le modèle peut malgré tout chanter, surtout
dans un style qui appelle une voix (pop, rock) : *Régénérer* prend une
autre graine. Une partition que le proxy ne sait pas lire
fait échouer la génération ; une autre graine en donne une autre.

## La durée

La page ne demande pas de durée : le modèle choisit la longueur du morceau
d'après les paroles (pour YuE2, `duration` est un maximum). Le proxy
envoie toujours `[music].max_seconds` comme plafond : il borne le temps de
GPU et la taille du fichier, que le modèle laissé seul pourrait porter à
plusieurs minutes. Un modèle qui traiterait `duration` comme une durée
exacte produirait des morceaux de `max_seconds`.

## Bibliothèque

Chaque morceau garde son MP3, son style, ses paroles, le plafond de durée
envoyé, sa durée réelle, sa graine et sa date. Pour chacun : un lecteur,
*Télécharger*, *Régénérer* (la même entrée, une autre graine), *Reprendre*
(l'entrée remise dans le formulaire, graine comprise) et *Supprimer*.

La bibliothèque est propre au compte connecté (ou à la clé, sans comptes) :
un autre compte ne la voit pas. Elle est bornée par
`[music].library_max_bytes` ; pleine, aucune génération n'est lancée
(`413`). Elle est rangée dans la base de l'historique du chat
(`[ui].conversations_database`), sauvegardée avec lui.

## Le backend

Le proxy envoie à `POST /v1/audio/music` : `model`, `prompt`, `lyrics`,
`score` et `score_format` (un [instrumental](#instrumental), dont la
partition est d'abord demandée avec `plan_only`), `duration` (le plafond, voir [La durée](#la-durée)), `seed` et
`response_format = "wav"`, avec l'en-tête
`Prefer: wait=<s>` (`[music].timeout` moins 15 s) : le backend garde la
requête jusqu'à la fin du morceau et rend le WAV (`200`). Le délai écoulé,
il rend son job (`202`) ; le proxy demande alors son annulation
(`DELETE /v1/audio/music/<id>`, avec `{"model": …}` dans le corps, pour un
relais qui route sur ce champ) et signale l'échec. Si le backend refuse
cette annulation ou ne la reçoit pas, le proxy le note au journal, sans
plus. Le proxy ne sonde pas le job.

`[music].path` remplace `/v1/audio/music` dans ces deux requêtes ; une
adresse complète (avec un hôte) empêche le démarrage. Il sert
derrière un llama-swap qui ne relaie pas cette route : seul
`/upstream/<modèle>/v1/audio/music` atteint alors le modèle. Ne pas mettre
`/upstream/<modèle>` dans l'`url` du backend : chaque lecture du catalogue
chargerait le modèle de musique, à la place de celui qui sert.

Limite : le proxy ne connaît l'identifiant du job que par ce `202`. Une
génération annulée depuis la page, ou abandonnée au `[music].timeout` du
proxy lui-même (un backend qui ne rend pas son `202` à temps), ferme
seulement la requête : le job peut continuer sur le backend jusqu'à sa
fin. Le proxy tient alors le GPU pour libre et envoie la génération
suivante, qui attend dans la file du backend.

Un backend à quotas compte une requête par génération, deux pour un
instrumental, chacune avec son `[music].timeout`. Chaque génération
écrit une ligne de statistiques (endpoint `/ui/music/jobs`), y compris
quand le quota la refuse (`429`).

## Routes

Sous la session de la page, pour le compte connecté. Sans
`[music].model`, toutes répondent `404`. Le lancement d'une génération
exige en plus que le backend liste le modèle (`404` sinon) ;
la bibliothèque reste lisible quand il ne répond pas. Les écritures qui
dépensent exigent un corps JSON.

| Route | Rôle |
|---|---|
| `GET /ui/music` | Bornes, génération en cours, bibliothèque et octets occupés |
| `POST /ui/music/jobs` | `{prompt, title?, lyrics?, seed?}` → `202` et la génération ; `title` (à défaut `prompt`) est coupé au mot à 80 caractères. Corps de 1 Mo au plus (`413` au-delà) |
| `GET /ui/music/jobs/current` | La génération du compte, ou `null` |
| `DELETE /ui/music/jobs/current` | L'annule ; `404` sans génération active |
| `GET /ui/music/tracks/{id}/audio` | Le MP3, lu en ligne ; `?download=1` en pièce jointe |
| `DELETE /ui/music/tracks/{id}` | Supprime le morceau |
