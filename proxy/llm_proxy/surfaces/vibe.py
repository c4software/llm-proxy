"""
Le catalogue des modèles à la forme que Mistral Vibe lit
(GET /v1/model-catalog, sous l'adresse de son fournisseur `mistral`) : sans
lui, Vibe ne propose que les modèles intégrés de Mistral.
"""


def models_list(entries: list[dict]) -> dict:
    """Les entrées de conversation du catalogue fusionné → un catalogue de
    Vibe. Aucun modèle recommandé : `active_model`, dans la configuration du
    poste, dit celui de départ."""
    return {"models": [_model(e) for e in sorted(entries, key=lambda e: e["id"])]}


def _model(entry: dict) -> dict:
    return {
        "id": entry["id"], "label": entry["id"],
        "max_context_length": entry.get("max_context_length"),
        # Sans niveaux connus, null : Vibe garde les siens et n'en envoie
        # aucun de lui-même.
        "parameters": {"reasoning": entry.get("reasoning_efforts") or None},
        # Vibe écarte un modèle sans outils ; le catalogue du proxy ne dit pas
        # lesquels n'en ont pas.
        "capabilities": {"completion_chat": True, "function_calling": True,
                         "vision": entry.get("type") == "image-text-to-text"},
    }
