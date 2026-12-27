#!/usr/bin/env python3
"""Start parsing the verified PDF with safe General/Laws settings and wait for completion."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ragflow_common import (  # noqa: E402
    ApiError,
    BlockerError,
    DATASET_NAME,
    PARSE_TIMEOUT,
    PDF_FILENAME,
    POLL_INTERVAL,
    RagflowClient,
    check_no_llm_parser_config,
    dataset_compatibility_issues,
    document_status_snapshot,
    emit,
    fetch_go_usage,
    find_dataset,
    find_document,
    load_config,
    redact_text,
    require_go_usage_ok,
    run_status,
    verify_local_pdf,
    wait_for_document,
)


def parse_document(
    client: RagflowClient,
    config,
    *,
    timeout: float = PARSE_TIMEOUT,
    poll_interval: float = POLL_INTERVAL,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    pdf_info = verify_local_pdf()
    dataset = find_dataset(client, DATASET_NAME)
    if dataset is None:
        raise BlockerError(f"dataset {DATASET_NAME!r} not found; run create_dataset.py first")
    dataset_issues = dataset_compatibility_issues(dataset)
    if dataset_issues:
        raise BlockerError(f"dataset {dataset.get('id')} is incompatible: " + "; ".join(dataset_issues))
    dataset_id = str(dataset["id"])

    doc = find_document(client, dataset_id, PDF_FILENAME)
    if doc is None:
        raise BlockerError(f"document {PDF_FILENAME!r} not found; run upload_document.py first")
    doc_id = str(doc["id"])
    if doc.get("size") is not None and int(doc["size"]) != int(pdf_info["size"]):
        raise BlockerError(
            f"document size {doc.get('size')} does not match local PDF size {pdf_info['size']}"
        )
    doc_config_issues = check_no_llm_parser_config(doc.get("parser_config"))
    if doc_config_issues:
        raise BlockerError("document parser_config enables automatic LLM work: " + "; ".join(doc_config_issues))
    embedding_ref = str(dataset.get("embedding_model") or dataset.get("embd_id") or "")
    if "qwen3-embedding-8b" not in embedding_ref.lower():
        raise BlockerError(f"unexpected embedding model reference: {embedding_ref!r}")

    status = run_status(doc)
    usage_before = fetch_go_usage(config) if config else None
    skipped_start = False

    if status == "DONE":
        skipped_start = True
    elif status in {"RUNNING", "SCHEDULE"}:
        skipped_start = True
    elif status in {"UNSTART"}:
        if config is None:
            raise BlockerError("config is required to check Go usage before parsing")
        require_go_usage_ok(config, "indexing")
        response = client.request(
            "POST",
            f"/api/v1/datasets/{dataset_id}/chunks",
            json_body={"document_ids": [doc_id]},
            timeout=120,
        )
        response_data = response.get("data")
        if isinstance(response_data, dict) and response_data.get("success_count") == 0:
            raise BlockerError("parse request accepted no documents")
    elif status in {"FAIL", "CANCEL"}:
        raise BlockerError(f"document is in terminal failure state {status}: {document_status_snapshot(doc)}")
    else:
        raise BlockerError(f"unsupported document status {status!r}: {document_status_snapshot(doc)}")

    kwargs: dict[str, Any] = {"timeout": timeout, "poll_interval": poll_interval}
    if sleep is not None:
        kwargs["sleep"] = sleep
    done_doc = wait_for_document(client, dataset_id, doc_id, **kwargs)
    chunk_count = done_doc.get("chunk_count")
    if isinstance(chunk_count, (int, float)) and chunk_count <= 0:
        raise BlockerError(f"parsing finished with zero chunks: {document_status_snapshot(done_doc)}")
    usage_after = fetch_go_usage(config) if config else None
    return {
        "skipped_start": skipped_start,
        "dataset_id": dataset_id,
        "document": document_status_snapshot(done_doc),
        "usage_before": usage_before,
        "usage_after": usage_after,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=PARSE_TIMEOUT)
    parser.add_argument("--poll-interval", type=float, default=POLL_INTERVAL)
    args = parser.parse_args()
    config = None
    try:
        config = load_config(require_ragflow=True, require_opencode=True)
        client = RagflowClient(config)
        result = parse_document(
            client,
            config,
            timeout=args.timeout,
            poll_interval=args.poll_interval,
        )
        emit({"ok": True, **result}, config.secrets)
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
