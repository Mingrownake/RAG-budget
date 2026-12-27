#!/usr/bin/env python3
"""Check RAGFlow health, configured models/defaults, and OpenCode Go usage.

Read-only: sends only GET requests, never prints secrets.
"""
from __future__ import annotations

import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ragflow_common import (  # noqa: E402
    ApiError,
    BlockerError,
    EMBEDDING_MODEL,
    JEV_NEEDLE,
    RagflowClient,
    default_model_list,
    default_model_reference,
    emit,
    fetch_go_usage,
    load_config,
    model_list,
    model_matches,
    summarize_default_model,
    summarize_model,
)


def _safe_error(exc: Exception, config) -> str:
    from ragflow_common import redact_text

    return redact_text(str(exc), config.secrets)


def _provider_endpoints(client: RagflowClient, config) -> dict:
    """Report provider instance base URLs without exposing credentials."""
    summary: dict[str, list] = {}
    try:
        providers_payload = client.request("GET", "/api/v1/providers")
        providers = providers_payload.get("data") if isinstance(providers_payload.get("data"), list) else []
        for provider in providers:
            if not isinstance(provider, dict):
                continue
            name = str(provider.get("name") or "")
            if name not in {"OpenAI-API-Compatible", "SystemOne"}:
                continue
            quoted_name = urllib.parse.quote(name, safe="")
            try:
                instances_payload = client.request("GET", f"/api/v1/providers/{quoted_name}/instances")
                instances = instances_payload.get("data") if isinstance(instances_payload.get("data"), list) else []
                rows = []
                for instance in instances:
                    if not isinstance(instance, dict) or not instance.get("id"):
                        continue
                    detail = client.request(
                        "GET",
                        f"/api/v1/providers/{quoted_name}/instances/{urllib.parse.quote(str(instance['id']), safe='')}",
                    )
                    data = detail.get("data") if isinstance(detail.get("data"), dict) else {}
                    rows.append(
                        {
                            "instance_name": data.get("instance_name") or instance.get("instance_name"),
                            "status": data.get("status") or instance.get("status"),
                            "base_url": data.get("base_url"),
                        }
                    )
                summary[name] = rows
            except (ApiError, BlockerError) as exc:
                summary[name] = {"error": _safe_error(exc, config)}
    except (ApiError, BlockerError) as exc:
        summary["error"] = _safe_error(exc, config)
    return summary


def main() -> int:
    payload = {"ok": False}
    config = None
    try:
        config = load_config(require_ragflow=True, require_opencode=True)
        client = RagflowClient(config)
        result: dict = {"ok": False}

        health = client.request("GET", "/api/v1/system/healthz")
        result["health"] = {
            "ok": health.get("status") == "ok",
            "status": health.get("status"),
            "checks": {k: health.get(k) for k in ("db", "redis", "doc_engine", "storage", "message_queue")},
        }

        default_models: list = []
        default_error = None
        try:
            payload_default = client.request("GET", "/api/v1/models/default")
            default_models = default_model_list(payload_default)
            result["default_models"] = {
                "ok": True,
                "models": [summarize_default_model(m, config.secrets) for m in default_models],
            }
        except (ApiError, BlockerError) as exc:
            default_error = _safe_error(exc, config)
            result["default_models"] = {"ok": False, "error": default_error, "models": []}

        available_models: list = []
        available_error = None
        try:
            payload_models = client.request("GET", "/api/v1/models")
            available_models = model_list(payload_models)
            qwen_models = [m for m in available_models if model_matches(m, EMBEDDING_MODEL, {"embedding"})]
            jev_models = [m for m in available_models if model_matches(m, JEV_NEEDLE, {"decision"})]
            result["available_models"] = {
                "ok": True,
                "total": len(available_models),
                "qwen3_embedding": [summarize_model(m, config.secrets) for m in qwen_models],
                "jev": [summarize_model(m, config.secrets) for m in jev_models],
            }
        except (ApiError, BlockerError) as exc:
            available_error = _safe_error(exc, config)
            qwen_models, jev_models = [], []
            result["available_models"] = {"ok": False, "error": available_error}

        user_models_error = None
        user_models: dict = {}
        try:
            payload_user = client.request("GET", "/api/v1/users/me/models")
            data = payload_user.get("data") if isinstance(payload_user.get("data"), dict) else {}
            user_models = {
                k: data.get(k)
                for k in ("llm_id", "embd_id", "rerank_id", "asr_id", "img2txt_id", "tts_id", "role")
                if k in data
            }
            result["user_models"] = {"ok": True, **user_models}
        except (ApiError, BlockerError) as exc:
            user_models_error = _safe_error(exc, config)
            result["user_models"] = {"ok": False, "error": user_models_error}

        default_qwen = [
            m
            for m in default_models
            if str(m.get("model_type", "")).lower() == "embedding"
            and EMBEDDING_MODEL.lower() in str(m.get("model_name", "")).lower()
            and m.get("enable", True) is not False
        ]
        default_jev = [
            m
            for m in default_models
            if str(m.get("model_type", "")).lower() == "decision"
            and JEV_NEEDLE in (str(m.get("model_name", "")) + " " + str(m.get("model_id", ""))).lower()
            and m.get("enable", True) is not False
        ]
        embd_ref = str(user_models.get("embd_id") or "")
        embedding_available = bool(qwen_models or default_qwen) or EMBEDDING_MODEL.lower() in embd_ref.lower()
        embedding_default = bool(default_qwen) or EMBEDDING_MODEL.lower() in embd_ref.lower()
        jev_available = bool(jev_models or default_jev)
        jev_default = bool(default_jev)
        result["assignment"] = {
            "qwen3_embedding_available": embedding_available,
            "qwen3_embedding_default": embedding_default,
            "qwen3_embedding_reference": (
                default_model_reference(default_qwen[0]) if default_qwen else (embd_ref or None)
            ),
            "jev_available": jev_available,
            "jev_default": jev_default,
            "jev_default_endpoint_verified": result["default_models"]["ok"],
        }
        result["model_check_ok"] = embedding_available
        result["provider_endpoints"] = _provider_endpoints(client, config)
        result["warnings"] = []
        if not result["default_models"]["ok"]:
            result["warnings"].append("GET /api/v1/models/default failed; used /models and /users/me/models fallback")
        if not embedding_default:
            result["warnings"].append("qwen3-embedding-8b is not confirmed as the current user's default embedding")
        if not jev_available:
            result["warnings"].append("Jev decision model is not visible in the inspected model lists")
        elif not jev_default and result["default_models"]["ok"]:
            result["warnings"].append("Jev is visible but not selected as default decision model")

        try:
            usage = fetch_go_usage(config)
            result["opencode_go_usage"] = usage
            if not usage["ok"]:
                result["warnings"].append("OpenCode Go usage limits are not ok; indexing must not start")
        except (ApiError, BlockerError) as exc:
            result["opencode_go_usage"] = {"ok": False, "error": _safe_error(exc, config)}

        result["ok"] = bool(
            result["health"]["ok"]
            and result["model_check_ok"]
            and result.get("opencode_go_usage", {}).get("ok")
        )
        emit(result, config.secrets)
        return 0 if result["ok"] else 1
    except (ApiError, BlockerError) as exc:
        payload = {"ok": False, "error": _safe_error(exc, config) if config else str(exc)}
        if config:
            emit(payload, config.secrets)
        else:
            emit(payload)
        return 1
    except Exception as exc:  # noqa: BLE001 - final sanitized blocker
        payload = {"ok": False, "error": _safe_error(exc, config) if config else type(exc).__name__}
        if config:
            emit(payload, config.secrets)
        else:
            emit(payload)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
