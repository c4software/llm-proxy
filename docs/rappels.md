# Rappels

Un rappel est une tâche que le modèle programme à la demande de
l'utilisateur et que le proxy mène lui-même plus tard, sans navigateur :
une fois, ou de façon récurrente selon un cron. Chaque passage est un tour
à part, dans une conversation dédiée de l'historique du compte ; la
réponse peut aussi partir vers un webhook sortant.

Pour qu'un modèle reprenne une tâche dans la conversation ouverte, tant
que la page reste ouverte, voir l'outil du navigateur
[`wakeup`](navigateur.md#réveil-du-modèle--wakeup).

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
| `create` | `name`, `prompt`, une échéance, `timezone`, `tools`, `webhook` | Programme un rappel |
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

L'outil refuse toute commande (créer, lister, supprimer) dans une
conversation incognito et dans tout tour mené par le proxy sans
navigateur : le passage d'un rappel (un rappel n'en programme pas d'autre)
ou un message reçu par un [webhook entrant](webhooks.md#webhook-entrant)
(un tiers ne touche pas aux rappels du compte). Il refuse aussi d'en créer
un sans modèle désigné.

## Ce qu'un rappel emporte

À sa création, le rappel fige :

- le modèle de la conversation qui l'a créé ;
- les types d'outils hébergés de `tools`, parmi ceux que le chat de la
  page peut déclarer et que la clé peut utiliser (ni `reminder`, ni les
  outils du navigateur) ; aucun par défaut, et jamais ceux de la
  conversation du rappel ;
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

Le modèle reçoit la seule consigne du rappel, sans prompt système,
précédée d'une ligne qui dit
qu'elle vient du proxy et non de l'utilisateur (prompt `reminder.run`,
modifiable : voir [Prompts](prompts.md)). Il ne reçoit ni l'historique de
la conversation qui l'a créé, ni celui de la conversation du rappel : la
consigne doit se suffire. La question et la réponse s'ajoutent à la
conversation du rappel, créée au premier passage ; la réponse part aussi
au webhook sortant choisi. Quatre rappels au plus sont menés en même temps,
et un rappel n'a qu'un passage à la fois : une occurrence qui arrive
pendant le précédent est notée en échec.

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
rappel s'y supprime ; *Ouvrir* affiche sa conversation. Les rappels se
créent par le modèle seulement. Un compte ne voit ni ne modifie les
rappels d'un autre.

## Sécurité

Un rappel dépense les tokens de son créateur sans qu'il soit là. Ses
garde-fous :

- les bornes ci-dessus ;
- les droits figés à la création, recoupés à chaque passage ;
- le refus de l'outil dans un tour mené sans navigateur.

Une page lue par un outil web peut, comme pour la mémoire, pousser le
modèle à programmer un rappel : la partie *Rappels* montre ceux qui
existent.
