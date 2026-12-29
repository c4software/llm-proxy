"""
Le catalogue des modèles à la forme que Codex lit (GET /v1/codex/models,
l'adresse de son `model_catalog_url`) : sans lui, Codex ne connaît d'un
modèle du proxy ni le contexte, ni les niveaux de raisonnement, et /model
ne le propose pas.
"""

from pathlib import Path

# Codex refuse un modèle sans instructions de base : celles de Codex CLI
# 0.167.2 (Apache-2.0, extraites de son catalogue intégré).
INSTRUCTIONS = Path(__file__).with_name("codex_instructions.txt").read_text(encoding="utf-8")

# Les niveaux d'un modèle dont le backend n'en dit aucun.
DEFAULT_EFFORTS = ("low", "medium", "high")


def models_list(entries: list[dict]) -> dict:
    """Les entrées de conversation du catalogue fusionné → un catalogue de
    Codex. Aucun niveau par défaut : rien n'est envoyé tant qu'on n'en
    choisit pas un (/model), le backend garde le sien."""
    return {"models": [_model(e, i) for i, e in enumerate(
        sorted(entries, key=lambda e: e["id"]), 1)]}


def _model(entry: dict, priority: int) -> dict:
    context = entry.get("max_context_length")
    return {
        "slug": entry["id"], "display_name": entry["id"],
        "description": "Via llm-proxy",
        "supported_reasoning_levels": [
            {"effort": e, "description": e}
            for e in entry.get("reasoning_efforts") or DEFAULT_EFFORTS],
        "shell_type": "unified_exec", "visibility": "list",
        "supported_in_api": True, "priority": priority,
        "support_verbosity": False,
        "truncation_policy": {"mode": "bytes", "limit": 10000},
        "experimental_supported_tools": [],
        "base_instructions": INSTRUCTIONS,
        **({"context_window": context, "max_context_window": context} if context else {}),
        "input_modalities": ["text", "image"]
        if entry.get("type") == "image-text-to-text" else ["text"],
    }
