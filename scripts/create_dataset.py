#!/usr/bin/env python3
"""Create (or reuse) the private KSP Kirov dataset with parser_id=laws and Russian."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ragflow_common import (  # noqa: E402
    ApiError,
    BlockerError,
    DATASET_NAME,
    EMBEDDING_MODEL,
    LANGUAGE,
    PARSER_ID,
    RagflowClient,
    dataset_compatibility_issues,
    default_model_list,
    default_model_reference,
    emit,
    find_dataset,
    load_config,
    model_list,
    model_matches,
    model_reference,
    redact_text,
)


def resolve_embedding_reference(client: RagflowClient) -> str:
    try:
        defaults = default_model_list(client.request("GET", "/api/v1/models/default"))
    except (ApiError, BlockerError):
        defaults = []
    for model in defaults:
        if (
            str(model.get("model_type", "")).lower() == "embedding"
            and EMBEDDING_MODEL.lower() in str(model.get("model_name", "")).lower()
            and model.get("enable", True) is not False
        ):
            ref = default_model_reference(model)
            if ref:
                return ref
    try:
        models = model_list(client.request("GET", "/api/v1/models"))
    except (ApiError, BlockerError):
        models = []
    for model in models:
        if model_matches(model, EMBEDDING_MODEL, {"embedding"}):
            ref = model_reference(model)
            if ref:
                return ref
    raise BlockerError(f"{EMBEDDING_MODEL} embedding model is not available or not assigned")


def ensure_dataset(client: RagflowClient, *, create: bool = True) -> dict[str, Any]:
    existing = find_dataset(client, DATASET_NAME)
    if existing is not None:
        issues = dataset_compatibility_issues(existing)
        if issues:
            raise BlockerError(
                f"existing dataset {DATASET_NAME!r} ({existing.get('id')}) is incompatible: "
                + "; ".join(issues)
            )
        return {"created": False, "dataset": existing}

    embedding_ref = resolve_embedding_reference(client)
    payload = {
        "name": DATASET_NAME,
        "language": LANGUAGE,
        "parse_type": 1,
        "parser_id": PARSER_ID,
        "permission": "me",
        "embedding_model": embedding_ref,
    }
    if not create:  # pragma: no cover - defensive guard for callers
        raise BlockerError("dataset is missing and create=False")
    response = client.request("POST", "/api/v1/datasets", json_body=payload)
    dataset = response.get("data")
    if not isinstance(dataset, dict) or not dataset.get("id"):
        raise ApiError("RAGFlow did not return the created dataset")
    # Re-read the dataset through the list endpoint to verify persisted state.
    persisted = find_dataset(client, DATASET_NAME)
    if persisted is None or persisted.get("id") != dataset.get("id"):
        raise BlockerError("created dataset was not found in the dataset list")
    issues = dataset_compatibility_issues(persisted)
    if issues:
        raise BlockerError(
            f"created dataset {DATASET_NAME!r} ({dataset.get('id')}) is incompatible: " + "; ".join(issues)
        )
    return {"created": True, "dataset": persisted}


def summarize_dataset(dataset: dict[str, Any], secret_values=()) -> dict[str, Any]:
    keys = (
        "id",
        "name",
        "language",
        "parser_id",
        "permission",
        "embedding_model",
        "embd_id",
        "document_count",
        "chunk_count",
        "chunk_method",
        "status",
    )
    summary = {key: dataset.get(key) for key in keys if key in dataset}
    parser_config = dataset.get("parser_config")
    if isinstance(parser_config, dict):
        summary["parser_config_components"] = sorted(parser_config.keys())
    return summary


def main() -> int:
    config = None
    try:
        config = load_config(require_ragflow=True, require_opencode=False)
        client = RagflowClient(config)
        result = ensure_dataset(client)
        dataset = result["dataset"]
        output = {
            "ok": True,
            "created": result["created"],
            "dataset": summarize_dataset(dataset, config.secrets),
            "embedding_reference_resolved": (
                dataset.get("embedding_model") or dataset.get("embd_id") or ""
            ),
        }
        emit(output, config.secrets)
        return 0
    except (ApiError, BlockerError) as exc:
        error = redact_text(str(exc), config.secrets) if config else str(exc)
        emit({"ok": False, "error": error}, config.secrets if config else ())
        return 1
    except Exception as exc:  # noqa: BLE001
        error = redact_text(str(exc), config.secrets) if config else type(exc).__name__
        emit({"ok": False, "error": error}, config.secrets if config else ())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
