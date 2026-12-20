# Rappels

Un rappel est une tâche que le modèle programme à la demande de
l'utilisateur et que le proxy mène lui-même plus tard, sans navigateur :
une fois, ou de façon récurrente selon un cron. Chaque passage est un
nouveau tour dans la conversation du chat où le rappel a été demandé, avec
tout son historique, ou, sur demande, dans une conversation à lui ; la
réponse peut aussi partir vers un webhook sortant.

Pour qu'un modèle reprenne une tâche avec les outils du navigateur, tant
que la page reste ouverte, voir l'outil
[`wakeup`](navigateur.md#réveil-du-modèle--wakeup) ; pour une consigne que
le proxy mène tout de suite, tour après tour jusqu'à une échéance, les
[Tâches longues](taches.md).

## Activer

Les rappels exigent `[tools.reminder].enabled = true` et `[ui].chat`
(leurs conversations sont dans l'historique du chat), ainsi que des
comptes OIDC ou des clés `[proxy].api_keys` : sur un proxy ouvert, l'outil
refuse d'en créer et ceux qui existent ne partent pas. Les réglages sont
décrits dans [Configuration](configuration.md#toolsreminder).

Activés, ils ajoutent :

- l'outil hébergé `reminder`, offert à la page comme aux clients de l'API
  ([Outils hébergés](outils-heberges.md#autres-outils)) ;
- la partie *Rappels* de la configuration de `/ui` ;
- la boucle de déclenchement du proxy, qui relit les échéances au plus
  tard toutes les minutes.

## L'outil `reminder`

| Commande | Arguments | Effet |
|---|---|---|
| `create` | `name`, `prompt`, une échéance, `timezone`, `conversation`, `tools`, `webhook` | Programme un rappel |
| `list` | | Les rappels du compte, avec leur prochain passage et leur dernière erreur |
| `delete` | `name` | Supprime le rappel de ce nom |

L'échéance est une et une seule de :

- `delay_minutes` : une fois, dans ce nombre de minutes ;
- `at` : une fois, à cette date et heure locales (`2026-12-05T09:00`) ;
- `cron` : à chaque occurrence d'un cron à cinq champs (minute, heure,
  jour du mois, mois, jour de la semaine ; `*`, `n`, `a-b`, `*/n`, `a-b/n`
  et listes). Comme cron, quand le jour du mois et le jour de la semaine
  sont tous deux restreints, l'un ou l'autre suffit ; un champ qui commence
  par `*` (`*/2` compris) n'est pas restreint.

`timezone` est un fuseau IANA (`Europe/Paris`) ; par défaut
`[tools.reminder].timezone`. Une heure qui n'existe pas au passage à l'heure
d'été est sautée ; une heure qui existe deux fois au passage à l'heure
d'hiver ne part qu'une fois.

Bornes, toutes réglables dans `[tools.reminder]` :

- un rappel ponctuel part entre 1 min et `expire_days` (30 jours) ;
- un rappel récurrent expire après `expire_days` ; son premier passage
  tombe avant, et deux de ses passages jusque-là sont séparés d'au moins
  `min_interval_minutes` (15 min) ;
- `max_per_user` (20) rappels par compte ; les noms sont uniques par compte,
  sans tenir compte de la casse.

`conversation` dit où chaque passage a lieu :

- `current` (par défaut) : dans la conversation du chat de la page d'où
  vient la demande. La page la désigne au proxy par l'en-tête
  `X-Conversation`, jamais en incognito ; elle n'est lue qu'au nom du
  compte de la requête ;
- `new` : dans une conversation à lui, créée au premier passage. C'est
  aussi le cas d'un rappel créé hors du chat de la page (l'API, MCP).

L'outil refuse toute commande (créer, lister, supprimer) dans une
conversation incognito et dans tout tour mené par le proxy sans
navigateur : le passage d'un rappel (un rappel n'en programme pas d'autre)
ou un message reçu par un [webhook entrant](webhooks.md#webhook-entrant)
(un tiers ne touche pas aux rappels du compte). Il refuse aussi d'en créer
un sans modèle désigné.

## Ce qu'un rappel emporte

À sa création, le rappel fige :

- le modèle de la conversation qui l'a créé ;
- les types d'outils hébergés de `tools` s'il est donné, parmi ceux que le
  chat de la page peut déclarer et que la clé peut utiliser (ni
  `reminder`, ni les outils du navigateur). Sans `tools` : dans la
  conversation d'origine, ceux qui y sont cochés au moment du passage
  (moins `reminder`) ; dans une conversation à lui, aucun ;
- les droits d'outils de la clé qui l'a créé ;
- le webhook sortant de `webhook`, parmi ceux du compte exposés à l'outil
  `webhook` ([Webhook sortant](webhooks.md#webhook-sortant)) ; il faut
  que l'outil `webhook` soit actif et permis à la clé. Si, au passage, le
  sortant est supprimé ou retiré de l'outil, ou l'outil `webhook` n'est
  plus actif ou permis, la réponse ne lui est pas envoyée et le passage est
  noté en échec.

## Le passage

À chaque occurrence, le proxy revérifie, au nom du créateur :

- que le proxy exige toujours des comptes ou des clés ;
- que le compte est actif, ou que la clé du TOML est toujours dans
  `[proxy].api_keys` ; une clé du TOML rattachée à un compte suit son
  compte ;
- pour une clé gérée d'un compte, qu'elle n'est pas révoquée ; les droits
  d'outils du passage sont ceux figés à la création, croisés avec ceux de
  la clé (`mcp` couvre `mcp:<serveur>`) ;
- que le compte n'a pas dépassé `max_runs_per_day` (48) passages sur
  24 h glissantes.

Si une vérification échoue, le modèle n'est pas appelé et le passage est
noté en échec.

La consigne du rappel part au modèle précédée d'une ligne qui dit qu'elle
vient du proxy et non de l'utilisateur (prompt `messages.reminder`,
modifiable : voir [Prompts](prompts.md)). La page la rejoue de même aux
tours suivants.

Dans la conversation d'origine, le modèle reçoit tout son historique, tel
que la page l'enverrait (prompt système, résumé de compaction, pièces
jointes, état joint), avec sa température et son effort de raisonnement.
Il y a deux différences, faute de navigateur :

- les consignes des outils de la page ne sont pas au prompt système ;
- un tour qui a appelé des outils de la page part en texte : ses appels et
  leurs résultats, coupés à 2 000 caractères (prompts
  `reminder.page_step`, `reminder.page_call`).

Les images de l'historique sont lues dans la base du compte ; elles ne
partent pas à un modèle sans vision. Un historique plus long que le
contexte du modèle est refusé par le backend : l'erreur est la réponse du
passage.

Si la page est en train d'écrire une réponse dans cette conversation, le
passage attend qu'elle finisse, 10 minutes au plus. Un seul tour du proxy
à la fois par conversation. Si la conversation d'origine a été supprimée,
le passage a lieu dans une conversation à lui, avec la seule consigne et
sans outils (sauf `tools`).

Dans une conversation à lui, le modèle ne reçoit que la consigne, sans
prompt système ni historique : elle doit se suffire.

Dans les deux cas, la question et la réponse s'ajoutent à la conversation,
et la réponse part aussi au webhook sortant choisi. Dans la conversation
d'origine, la réponse se remplit au fil de l'eau, comme celle d'une
[tâche longue](taches.md#dans-le-chat). Quatre rappels au plus
sont menés en même temps (l'attente d'une réponse de la page n'en occupe
pas la place), et un rappel n'a qu'un passage à la fois : une
occurrence qui arrive pendant le précédent est notée en échec.

Un rappel ponctuel réussi, ou un récurrent dont la dernière occurrence
avant expiration réussit, est supprimé. En échec, il reste affiché avec son
erreur, sans prochain passage, jusqu'à sa suppression. Un rappel récurrent
qui échoue `max_failures` (3) fois d'affilée est suspendu ; il se reprend
dans la partie *Rappels* tant qu'il n'a pas expiré. Comptent comme échecs :
une vérification refusée, le plafond par jour atteint, une occurrence
manquée, une erreur du modèle ou de l'envoi.

## Arrêt du proxy

Un passage interrompu par un arrêt du proxy n'est pas relancé. Au
redémarrage, une occurrence passée pendant l'arrêt part si son retard est
inférieur à `grace_minutes` (60 min, 1 au moins), sinon elle est notée
manquée ; les occurrences manquées d'un cron n'en font qu'une. Un rappel
récurrent dont le fuseau a disparu du système est suspendu avec son erreur
et ne peut plus être repris ; ses heures s'affichent en UTC.

## La partie *Rappels* de `/ui`

Configuration → *Rappels* liste les rappels du compte connecté : consigne,
cron et fuseau, prochain passage, modèle et outils, dernier passage et
dernière erreur. Un rappel récurrent s'y suspend et s'y reprend ; tout
rappel s'y supprime ; *Ouvrir* affiche la conversation où il répond. Les
rappels se créent par le modèle seulement. Un compte ne voit ni ne modifie les
rappels d'un autre.

## Sécurité

Un rappel dépense les tokens de son créateur sans qu'il soit là. Ses
garde-fous :

- les bornes ci-dessus ;
- les droits figés à la création, recoupés à chaque passage ;
- le refus de l'outil dans un tour mené sans navigateur ;
- l'en-tête `X-Conversation` ne désigne qu'une conversation du compte de
  la requête ; la conversation d'un autre compte n'est ni lue ni écrite.

Sans `tools`, un rappel suit les outils cochés dans sa conversation
d'origine : cocher plus tard un outil dans cette conversation le lui
donne, dans la limite des droits de la clé.

Une page lue par un outil web peut, comme pour la mémoire, pousser le
modèle à programmer un rappel : la partie *Rappels* montre ceux qui
existent.
