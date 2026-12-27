#!/usr/bin/env python3
"""Upload the verified local KSP PDF to the private dataset, idempotently."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ragflow_common import (  # noqa: E402
    ROOT,
    ApiError,
    BlockerError,
    DATASET_NAME,
    PDF_FILENAME,
    PDF_REL_PATH,
    RagflowClient,
    dataset_compatibility_issues,
    document_status_snapshot,
    emit,
    find_dataset,
    find_document,
    load_config,
    multipart_file_body,
    redact_text,
    verify_local_pdf,
)


def upload_if_missing(client: RagflowClient, *, root: Path = ROOT) -> dict[str, Any]:
    pdf_info = verify_local_pdf(root)
    dataset = find_dataset(client, DATASET_NAME)
    if dataset is None:
        raise BlockerError(f"dataset {DATASET_NAME!r} not found; run create_dataset.py first")
    issues = dataset_compatibility_issues(dataset)
    if issues:
        raise BlockerError(f"dataset {dataset.get('id')} is incompatible: " + "; ".join(issues))
    dataset_id = str(dataset["id"])

    existing = find_document(client, dataset_id, PDF_FILENAME)
    if existing is not None:
        existing_size = existing.get("size")
        if existing_size is not None and int(existing_size) != int(pdf_info["size"]):
            raise BlockerError(
                f"existing document {PDF_FILENAME!r} has size {existing_size}, "
                f"expected {pdf_info['size']}; refusing to overwrite"
            )
        return {"uploaded": False, "document": existing, "pdf": pdf_info}

    pdf_bytes = (root / PDF_REL_PATH).read_bytes()
    body, content_type = multipart_file_body("file", PDF_FILENAME, pdf_bytes, "application/pdf")
    response = client.request(
        "POST",
        f"/api/v1/datasets/{dataset_id}/documents",
        params={"type": "local"},
        raw_body=body,
        content_type=content_type,
        timeout=120,
    )
    uploaded_items = response.get("data")
    if not isinstance(uploaded_items, list) or not uploaded_items:
        raise ApiError("RAGFlow returned no uploaded document")
    persisted = find_document(client, dataset_id, PDF_FILENAME)
    if persisted is None:
        raise BlockerError("uploaded document was not found in the dataset document list")
    if persisted.get("size") is not None and int(persisted["size"]) != int(pdf_info["size"]):
        raise BlockerError(
            f"uploaded document size {persisted.get('size')} does not match local PDF size {pdf_info['size']}"
        )
    return {"uploaded": True, "document": persisted, "pdf": pdf_info}


def main() -> int:
    config = None
    try:
        config = load_config(require_ragflow=True, require_opencode=False)
        client = RagflowClient(config)
        result = upload_if_missing(client)
        output = {
            "ok": True,
            "uploaded": result["uploaded"],
            "pdf": result["pdf"],
            "document": document_status_snapshot(result["document"]),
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
