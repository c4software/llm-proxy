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
  part tel quel au modèle).
- **Chanson** ou **Instrumental**. Une chanson demande des **Paroles** ;
  les boutons au-dessus du champ y insèrent une balise de partie
  (`[Verse]`, `[Chorus]`…) à l'endroit du curseur. Voir
  [Instrumental](#instrumental).
- **Partition** (facultative) : sans elle, le modèle de musique écrit la
  sienne. Voir [Fournir une partition](#fournir-une-partition).
- **Options** : la graine (facultative ; vide, le proxy en tire une).
- **Générer** : le proxy mène la génération dans une tâche de fond. La page
  peut se fermer ; le morceau arrive dans la bibliothèque, qui se met à
  jour. Tant qu'elle court, fermer l'onglet, le recharger ou quitter
  l'application demande confirmation (celle du navigateur) ; changer de
  vue dans le tableau de bord, non. La page affiche l'état tant que la génération court (en file
  d'attente, écriture de la partition, composition, rendu du son avec son
  pourcentage, et le temps écoulé), puis seulement un échec et sa
  raison (le champ refusé par le modèle, son indisponibilité, le délai
  dépassé, la bibliothèque pleine). *Annuler* arrête la génération
  et son job chez le backend (s'il le permet, voir
  [Le backend](#le-backend)) : elle n'entre pas dans la bibliothèque, sauf
  si l'enregistrement avait déjà commencé.

Une seule génération à la fois par compte (`409`). Les générations de tous
les comptes passent au backend l'une après l'autre ; au plus
`[music].queue` sont en file ou en cours (`429` au-delà). L'état d'une
génération finie reste lisible une heure.

## Instrumental

Sans un mot dans les paroles, le morceau est instrumental. Des paroles
vides n'y suffisent pas : YuE2 écrit quand même une mélodie pour la voix.
Le proxy suit la méthode des auteurs de YuE2 : la mélodie du chant de la
[partition](#la-partition) passe à l'instrument, la voix ne gardant que
ses accords, avant que le modèle la joue. Dans une mesure chantée, elle
remplace ce que l'instrument y jouait. Par l'API, des balises seules
choisissent les parties ; à défaut : `[Intro]`, `[Verse]`, `[Chorus]`,
`[Outro]`.

Le proxy ajoute aussi « no vocals » au style, que la bibliothèque garde
tel qu'il a été saisi. Le modèle peut malgré tout chanter, surtout dans un
style qui appelle une voix (pop, rock) : *Régénérer* prend une autre
graine. Une partition que le proxy ne sait pas lire fait échouer la
génération ; une autre graine en donne une autre.

## La partition

Le modèle écrit d'abord la partition du morceau (deux voix, chant et
instrument, en ABC), puis la joue. La bibliothèque la garde : *Partition*,
dans le menu d'un morceau, l'affiche (abcjs) et la rend modifiable.

- Une note se glisse vers le haut ou le bas ; au clavier, `Tab` va d'une
  note à l'autre, les flèches la déplacent, `Entrée` valide. Elle prend la
  hauteur de la tonalité (son altération est retirée), et une note tenue
  bouge d'un bloc.
- Le tempo se règle en haut ; le reste (durées, accords, notes ajoutées) se
  change dans *Texte ABC*, au-dessus du dessin.
- *Générer* fait jouer la partition modifiée : même style, mêmes paroles,
  même graine, un nouveau morceau. *Rétablir* revient à celle du morceau.
  Fermer la fenêtre garde les modifications tant que la page reste ouverte.

Le modèle suit la partition sans la jouer à la note près. Un morceau
enregistré avant que la bibliothèque garde les partitions n'en a pas.

### Fournir une partition

*Partition*, dans le formulaire, ouvre la même fenêtre avant la création du
morceau : le texte ABC s'y colle, ou s'y fait écrire par un modèle.
*Terminé* la garde dans le formulaire ; *Générer* la fait alors jouer avec
le style et les paroles saisis. *Retirer* rend l'écriture au modèle de
musique.

Le proxy contrôle la partition à chaque changement et liste ce qui gêne.
*Mettre au format* la réécrit comme le modèle de musique l'écrit :

- deux voix, `Vocal` et `Ins`, en alternance par groupes de quatre mesures
  au plus ; la plus courte est complétée par des silences ;
- sans lignes vides, ornements, ni paroles (`w:`) ;
- les durées fractionnaires converties à une unité plus fine ;
- les accords de l'instrument sur la voix, au même temps (au début de la
  note chantée qui les couvre) ; ceux que la voix a déjà restent seuls ;
- les parties nommées `intro`, `verse`, `pre-chorus`, `chorus`, `bridge`,
  `interlude` ou `outro` ; un autre nom devient `verse` ;
- pour un instrumental, la mélodie à l'instrument.

Le reste est à corriger à la main, et le bouton n'apparaît qu'ensuite (la
ligne est donnée en rouge) : une mesure à la durée fausse, plusieurs notes
à la fois, un triolet, une reprise, une voix d'un autre nom, une métrique,
une tonalité ou un tempo absents. La liste n'empêche pas de générer.

### Faire écrire la partition

Si le chat de la page est ouvert (`[ui].chat`), un modèle de conversation du
catalogue peut écrire la partition : choisir le modèle, préciser au besoin
la demande, puis *Écrire*. Il reçoit le style, les paroles et les règles du
format. Avec une précision et une partition déjà là, le bouton devient
*Retoucher* : le modèle part de celle-ci. Ce que le contrôle refuse lui est
renvoyé, deux fois au plus ; au-delà, sa dernière partition est affichée
avec ses erreurs. Fermer la fenêtre arrête l'écriture.

La demande passe par le modèle comme un message du chat (mêmes quotas, même
usage compté), en incognito. Un modèle servi par le backend du modèle de
musique peut l'en décharger le temps d'écrire.

## La durée

La page ne demande pas de durée : le modèle choisit la longueur du morceau
d'après les paroles (pour YuE2, `duration` est un maximum). Le proxy
envoie toujours `[music].max_seconds` comme plafond : il borne le temps de
GPU et la taille du fichier, que le modèle laissé seul pourrait porter à
plusieurs minutes. Un modèle qui traiterait `duration` comme une durée
exacte produirait des morceaux de `max_seconds`.

## Bibliothèque

Chaque morceau garde son MP3, son style, ses paroles, sa partition, le
plafond de durée envoyé, sa durée réelle, sa graine et sa date. Sur sa
ligne : l'écoute (un morceau à la fois, la barre de lecture à la place du
style), et un menu : *Télécharger*, *Partition*, *Régénérer* (la même
entrée, une autre graine), *Reprendre* (l'entrée remise dans le
formulaire, graine et partition comprises) et *Supprimer*. Le titre déplie le style
entier, les paroles, la date et la graine.

La bibliothèque est propre au compte connecté (ou à la clé, sans comptes) :
un autre compte ne la voit pas. Elle est bornée par
`[music].library_max_bytes` ; pleine, aucune génération n'est lancée
(`413`). Elle est rangée dans la base de l'historique du chat
(`[ui].conversations_database`), sauvegardée avec lui.

## Le backend

Une génération fait deux requêtes `POST /v1/audio/music`, avec `model`,
`prompt`, `lyrics` et `seed` : la partition (`plan_only`), puis le morceau
(`score`, `score_format = "abc"`, `duration`, le plafond, voir
[La durée](#la-durée), et `response_format = "wav"`). Une partition
fournie ou modifiée saute la première. Le modèle doit donc accepter `plan_only` et
`score`. Les deux portent l'en-tête
`Prefer: wait=<s>` (`[music].timeout` moins 15 s) : le backend garde la
requête jusqu'à la fin du morceau et rend le WAV (`200`). Le délai écoulé,
il rend son job (`202`) ; le proxy demande alors son annulation
(`DELETE /v1/audio/music/<id>`, avec `{"model": …}` dans le corps, pour un
relais qui route sur ce champ) et signale l'échec. Si le backend refuse
cette annulation ou ne la reçoit pas, le proxy le note au journal, sans
plus.

Le `POST` reste ouvert jusqu'à la fin du morceau : un llama-swap attend la
fin d'une requête avant de changer de modèle, pas celle d'un job. Le proxy
choisit l'identifiant du job par l'en-tête `X-Gufo-Job-ID` (24 chiffres
hexadécimaux), ce qui lui permet, pendant ce temps, de lire son avancement
(`GET …/audio_<id>`, toutes les 2 s, jamais chez un backend à quotas) et
de l'annuler (`DELETE`).

`[music].path` remplace `/v1/audio/music` dans ces requêtes ; une
adresse complète (avec un hôte) empêche le démarrage. Il sert
derrière un llama-swap qui ne relaie pas cette route : seul
`/upstream/<modèle>/v1/audio/music` atteint alors le modèle. Ne pas mettre
`/upstream/<modèle>` dans l'`url` du backend : chaque lecture du catalogue
chargerait le modèle de musique, à la place de celui qui sert.

Un backend qui ignore cet en-tête répond `404` à ces deux demandes : la
génération va au bout sans pourcentage, et une annulation ferme seulement
la requête. Le job peut alors continuer sur le backend jusqu'à sa fin, et
la génération suivante attend dans sa file. Il en va de même quand le
proxy abandonne à son propre `[music].timeout`, le backend n'ayant pas
rendu son `202` à temps.

Un backend à quotas compte deux requêtes par génération (une avec une
partition fournie ou modifiée), chacune avec son `[music].timeout`. Chaque génération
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
| `POST /ui/music/jobs` | `{prompt, title?, lyrics?, score?, seed?}` → `202` et la génération ; `title` (à défaut `prompt`) est coupé au mot à 80 caractères. `score`, une partition à jouer, de 60 000 caractères au plus (`400` au-delà). Corps de 1 Mo au plus (`413` au-delà) |
| `POST /ui/music/score` | `{score, sung}` → `{score, problems}` : la partition contrôlée (voir [Fournir une partition](#fournir-une-partition)) ; `score` au format, ou `null` si un problème ne se corrige pas ; chaque problème `{line, text, fixable}`. `400` au-delà de 60 000 caractères |
| `GET /ui/music/jobs/current` | La génération du compte, ou `null` |
| `DELETE /ui/music/jobs/current` | L'annule ; `404` sans génération active |
| `GET /ui/music/tracks/{id}/audio` | Le MP3, lu en ligne, en entier ou par partie (`Range`) ; `?download=1` en pièce jointe |
| `DELETE /ui/music/tracks/{id}` | Supprime le morceau |
