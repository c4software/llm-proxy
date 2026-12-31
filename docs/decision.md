# Décision

Un modèle de décision (Clef-2, par exemple) ne rédige pas : il lit un état et
rend, pour chaque question posée, la probabilité de chaque réponse possible.
Le proxy le sert par son API et par l'onglet *Décision* du tableau de bord.

## Reconnaître un modèle de décision

Le catalogue du backend (`/v1/models`) l'annonce par
`architecture.output_modalities: ["decisions"]`. Derrière llama-swap :
`capabilities.out: [decisions]` dans le bloc du modèle. Le proxy ne le propose
alors ni au chat ni aux clients qui listent les modèles de conversation.

## L'API

`POST /v1/systemone` est relayée telle quelle, au préfixe du modèle près. Elle
doit figurer dans [`[proxy].forward_post_paths`](configuration.md#proxy) (elle y
est par défaut).

```sh
curl -sS http://localhost:8000/v1/systemone \
  -H "Authorization: Bearer $CLE" -H 'Content-Type: application/json' -d '{
  "model": "backend/clef-2",
  "state": "Le paiement échoue depuis ce matin, les commandes sont bloquées.",
  "questions": {
    "panne": {"type": "noul", "instructions": "Un service est-il en panne ?"},
    "equipe": {"type": "choice", "instructions": "Quelle équipe doit répondre ?",
               "criteria": {"facturation": "Paiements, factures", "technique": "Panne, bug"}}
  }
}'
```

Le corps et la réponse appartiennent au modèle. Pour Clef-2 : `state` (texte ou
JSON), `images` (data URL PNG, JPEG ou WebP) et `questions`, de type `noul`
(vrai ou faux), `choice` (une option parmi `criteria`, un objet) ou `score` (un
niveau de `criteria`, une liste).

## L'onglet

Il apparaît (icône liste cochée, en bas du menu latéral) quand un backend que le
compte peut employer sert un modèle de décision. Le catalogue est lu à
l'ouverture de la page.

- **État** : du texte, ou un objet ou une liste JSON, envoyés comme tels. Des
  images PNG, JPEG ou WebP (8 Mo au plus chacune) peuvent s'y joindre.
- **Questions** : *Oui / non* ; *Choix*, une option par ligne, écrite
  `nom : description` (la description est facultative) ; *Échelle*, un niveau
  par ligne, du plus bas au plus haut.
- **Décider** pose toutes les questions en une requête. Chaque réponse montre la
  plus probable et la probabilité des autres ; une échelle, aussi sa moyenne, de
  0 (premier niveau) au nombre de niveaux moins un. *Annuler* abandonne la
  requête.

Rien n'est gardé : le formulaire et les réponses vivent tant que la page est
ouverte. La requête est comptée au compte connecté, sous `/v1/systemone`
([Statistiques](statistiques.md)).
