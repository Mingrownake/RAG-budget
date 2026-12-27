#!/usr/bin/env python3
"""Run control-question retrieval against the KSP dataset and check target clauses."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ragflow_common import (  # noqa: E402
    ApiError,
    BlockerError,
    DATASET_NAME,
    PDF_FILENAME,
    RagflowClient,
    dataset_compatibility_issues,
    emit,
    fetch_go_usage,
    find_dataset,
    find_document,
    load_config,
    redact_text,
    require_go_usage_ok,
    run_status,
)

QUESTIONS: list[dict[str, Any]] = [
    {
        "id": "Q01",
        "question": "Какие этапы включает контрольное мероприятие и в чём состоит каждый из них?",
        "target": "п. 4.1–4.2",
        "patterns": [r"(?<!\d)4\.[12](?!\d)"],
    },
    {
        "id": "Q02",
        "question": "Что должна содержать программа проведения контрольного мероприятия, кто её составляет и кто утверждает?",
        "target": "п. 5.3.1",
        "patterns": [r"(?<!\d)5\.3\.1(?!\d)"],
    },
    {
        "id": "Q03",
        "question": "За какой срок до начала контрольного мероприятия на объекте направляется уведомление и что в нём указывается?",
        "target": "п. 5.4.1",
        "patterns": [r"(?<!\d)5\.4\.1(?!\d)"],
    },
    {
        "id": "Q04",
        "question": "Каким требованиям должны соответствовать доказательства, полученные в ходе контрольного мероприятия?",
        "target": "п. 6.2.2",
        "patterns": [r"(?<!\d)6\.2\.2(?!\d)"],
    },
    {
        "id": "Q05",
        "question": "В какой срок руководители объекта могут направить замечания на акт по результатам контрольного мероприятия и как рассматриваются замечания, поступившие позже?",
        "target": "п. 6.7.2 / 7.1.x",
        "patterns": [r"(?<!\d)6\.7\.2(?!\d)", r"(?<!\d)7\.1(?:\.\d)?(?!\d)"],
    },
    {
        "id": "Q06",
        "question": "Какую структуру имеет акт по результатам контрольного мероприятия?",
        "target": "п. 6.6.1",
        "patterns": [r"(?<!\d)6\.6\.1(?!\d)"],
    },
    {
        "id": "Q07",
        "question": "Какова минимальная продолжительность заключительного этапа контрольного мероприятия?",
        "target": "раздел 7: не менее 30 рабочих дней",
        "patterns": [r"30\s+рабочих\s+дней"],
    },
    {
        "id": "Q08",
        "question": "Каков предельный объём отчёта о результатах контрольного мероприятия и в каких случаях он увеличивается?",
        "target": "п. 7.2.6",
        "patterns": [r"(?<!\d)7\.2\.6(?!\d)"],
    },
    {
        "id": "Q09",
        "question": "Кто подписывает представление КСП по результатам контрольного мероприятия и каков предельный объём его текстовой части?",
        "target": "п. 7.3.1",
        "patterns": [r"(?<!\d)7\.3\.1(?!\d)"],
    },
    {
        "id": "Q10",
        "question": "Какая заработная плата (должностной оклад) установлена для инспектора Контрольно-счётной палаты Кировской области?",
        "target": "негативный: целевого пункта нет",
        "patterns": [],
        "negative": True,
    },
]


def normalize_text(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def evaluate_chunks(spec: dict[str, Any], chunks: list[dict[str, Any]]) -> dict[str, Any]:
    patterns = [re.compile(pattern, re.IGNORECASE) for pattern in spec.get("patterns", [])]
    first_hit_rank = None
    top_chunks: list[dict[str, Any]] = []
    for index, chunk in enumerate(chunks, start=1):
        content = normalize_text(chunk.get("content") or chunk.get("content_with_weight") or "")
        matched = None
        for pattern in patterns:
            match = pattern.search(content)
            if match:
                matched = match.group(0)
                break
        if matched and first_hit_rank is None:
            first_hit_rank = index
        if index <= 5:
            top_chunks.append(
                {
                    "rank": index,
                    "chunk_id": chunk.get("id") or chunk.get("chunk_id"),
                    "document": chunk.get("document_keyword") or chunk.get("document_name") or chunk.get("document_id"),
                    "similarity": chunk.get("similarity"),
                    "term_similarity": chunk.get("term_similarity"),
                    "vector_similarity": chunk.get("vector_similarity"),
                    "matched_clause": matched,
                    "excerpt": content[:240],
                }
            )
    return {
        "id": spec["id"],
        "question": spec["question"],
        "target": spec["target"],
        "negative": bool(spec.get("negative")),
        "first_hit_rank": first_hit_rank,
        "hit_in_top_k": first_hit_rank is not None,
        "returned_chunks": len(chunks),
        "top_chunks": top_chunks,
    }


def retrieval_payload(dataset_id: str, question: str, top_k: int = 10) -> dict[str, Any]:
    return {
        "question": question,
        "dataset_ids": [dataset_id],
        "page": 1,
        "page_size": top_k,
        "similarity_threshold": 0.2,
        "keywords_similarity_weight": 0.7,
        "knn_top_k": 1024,
        "knn_num_candidates": 2048,
        "rerank_candidates_count": max(64, top_k),
        "rerank_id": "",
        "keyword": False,
        "cross_languages": [],
        "use_kg": False,
        "include_knowledge_compilation": False,
    }


def run_retrieval(
    client: RagflowClient,
    config,
    *,
    top_k: int = 10,
    selected_ids: set[str] | None = None,
) -> dict[str, Any]:
    dataset = find_dataset(client, DATASET_NAME)
    if dataset is None:
        raise BlockerError(f"dataset {DATASET_NAME!r} not found; run create_dataset.py first")
    issues = dataset_compatibility_issues(dataset)
    if issues:
        raise BlockerError(f"dataset {dataset.get('id')} is incompatible: " + "; ".join(issues))
    dataset_id = str(dataset["id"])
    doc = find_document(client, dataset_id, PDF_FILENAME)
    if doc is None:
        raise BlockerError(f"document {PDF_FILENAME!r} not found in dataset")
    if run_status(doc) != "DONE":
        raise BlockerError(f"document is not DONE (status={run_status(doc)!r}); run parse_document.py first")

    usage_before = require_go_usage_ok(config, "retrieval")
    results = []
    for spec in QUESTIONS:
        if selected_ids and spec["id"] not in selected_ids:
            continue
        payload = client.request(
            "POST",
            "/api/v1/retrieval",
            json_body=retrieval_payload(dataset_id, spec["question"], top_k=top_k),
            timeout=120,
        )
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        chunks = data.get("chunks") if isinstance(data.get("chunks"), list) else []
        results.append(evaluate_chunks(spec, [c for c in chunks if isinstance(c, dict)]))
    usage_after: dict[str, Any] | None = None
    usage_after_error = None
    try:
        usage_after = fetch_go_usage(config)
    except (ApiError, BlockerError) as exc:
        usage_after_error = redact_text(str(exc), config.secrets)
    return {
        "dataset_id": dataset_id,
        "document_id": doc.get("id"),
        "usage_before": usage_before,
        "usage_after": usage_after,
        **({"usage_after_error": usage_after_error} if usage_after_error else {}),
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--ids", default="", help="comma-separated question IDs, default all")
    args = parser.parse_args()
    config = None
    try:
        config = load_config(require_ragflow=True, require_opencode=True)
        client = RagflowClient(config)
        selected = {item.strip() for item in args.ids.split(",") if item.strip()} or None
        result = run_retrieval(client, config, top_k=args.top_k, selected_ids=selected)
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
