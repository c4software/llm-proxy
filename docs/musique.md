# Musique

L'onglet *Musique* du tableau de bord compose un morceau, chanté ou
instrumental, à partir d'un style et de paroles, par le modèle de musique
d'un backend. Les morceaux sont gardés en MP3 dans la bibliothèque du
compte connecté.

## Mise en route

1. Un backend qui sert `POST /v1/audio/music` : la capacité
   `audio_generation` de gufo (expérimentale), par exemple derrière
   llama-swap. Le modèle doit figurer dans le `/v1/models` du backend.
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

## Composer

- **Idée** : une phrase libre. Sa première ligne donne le titre du morceau,
  coupée au mot à 80 caractères ; à défaut d'idée, le style sert de titre.
- **Écrire les paroles** et **Proposer un style** : le modèle de chat
  `[music].assist_model` (à défaut `[ui].chat_model`) propose des paroles
  balisées (`[Verse]`, `[Chorus]`, `[Bridge]`…) ou une ligne de style
  (genre, ambiance, instruments, voix, tempo, langue), placées dans les
  champs, modifiables. Les consignes envoyées sont les prompts
  `music.lyrics` et `music.style` ([Prompts](prompts.md)). Sans modèle
  d'aide, les deux boutons n'apparaissent pas.
- **Style** (requis), **Paroles** (vides : instrumental), **Durée** (1 à
  `[music].max_seconds`, `[music].seconds` par défaut), **Graine**
  (facultative ; vide, le proxy en tire une).
- **Générer** : le proxy mène la génération dans une tâche de fond. La page
  peut se fermer ; le morceau arrive dans la bibliothèque. La page affiche
  l'état : en file d'attente, en cours depuis N secondes, terminé, ou échec
  avec sa raison (le champ refusé par le modèle, son indisponibilité, le
  délai dépassé, la bibliothèque pleine). *Annuler* arrête la génération
  côté proxy : elle n'entre pas dans la bibliothèque (sauf si
  l'enregistrement avait déjà commencé : le morceau est alors gardé et la
  génération dite terminée). Le backend, lui, n'en est pas prévenu : voir
  [Le backend](#le-backend).

Une seule génération à la fois par compte (`409`). Les générations de tous
les comptes passent au backend l'une après l'autre ; au plus
`[music].queue` sont en file ou en cours (`429` au-delà). L'état d'une
génération finie reste lisible une heure.

## Bibliothèque

Chaque morceau garde son MP3, son style, ses paroles, la durée demandée, la
durée réelle, sa graine et sa date. Pour chacun : un lecteur,
*Télécharger*, *Régénérer* (la même entrée, une autre graine), *Reprendre*
(l'entrée remise dans le formulaire, graine comprise) et *Supprimer*.

La bibliothèque est propre au compte connecté (ou à la clé, sans comptes) :
un autre compte ne la voit pas. Elle est bornée par
`[music].library_max_bytes` ; pleine, aucune génération n'est lancée
(`413`). Elle est rangée dans la base de l'historique du chat
(`[ui].conversations_database`), sauvegardée avec lui.

## Le backend

Le proxy envoie à `POST /v1/audio/music` : `model`, `prompt`, `lyrics` (si
non vides), `duration`, `seed` et `response_format = "wav"`, avec l'en-tête
`Prefer: wait=<s>` (`[music].timeout` moins 15 s) : le backend garde la
requête jusqu'à la fin du morceau et rend le WAV (`200`). Le délai écoulé,
il rend son job (`202`) ; le proxy demande alors son annulation
(`DELETE /v1/audio/music/<id>`, avec `{"model": …}` dans le corps, sur
lequel llama-swap route) et signale l'échec. Si le backend refuse cette
annulation ou ne la reçoit pas, le proxy le note au journal, sans plus. Le
proxy ne sonde pas le job : derrière llama-swap, une requête sans `model`
dans le corps n'atteint pas son serveur.

Limite : le proxy ne connaît l'identifiant du job que par ce `202`. Une
génération annulée depuis la page, ou abandonnée au `[music].timeout` du
proxy lui-même (un backend qui ne rend pas son `202` à temps), ferme
seulement la requête : le job peut continuer sur le backend jusqu'à sa
fin. Le proxy tient alors le GPU pour libre et envoie la génération
suivante, qui attend dans la file du backend.

Un backend à quotas compte une requête par génération. Chaque génération
et chaque aide écrit une ligne de statistiques (endpoints `/ui/music/jobs`
et `/ui/music/assist`), y compris quand le quota la refuse (`429`).

## Routes

Sous la session de la page, pour le compte connecté. Sans
`[music].model`, toutes répondent `404`. Les aides et le lancement d'une
génération exigent en plus que le backend liste le modèle (`404` sinon) ;
la bibliothèque reste lisible quand il ne répond pas. Les écritures qui
dépensent exigent un corps JSON.

| Route | Rôle |
|---|---|
| `GET /ui/music` | Bornes, génération en cours, bibliothèque et octets occupés |
| `POST /ui/music/assist/{lyrics,style}` | `{idea, prompt?, lyrics?, duration?}` → `{text}` |
| `POST /ui/music/jobs` | `{prompt, idea?, lyrics?, duration?, seed?}` → `202` et la génération ; le titre est tiré de `idea` (à défaut de `prompt`), coupé au mot |
| `GET /ui/music/jobs/current` | La génération du compte, ou `null` |
| `DELETE /ui/music/jobs/current` | L'annule ; `404` sans génération active |
| `GET /ui/music/tracks/{id}/audio` | Le MP3, lu en ligne ; `?download=1` en pièce jointe |
| `DELETE /ui/music/tracks/{id}` | Supprime le morceau |
