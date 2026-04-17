# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
from datetime import date, datetime
from typing import Any

from config import PROCESS_SEARCH_LIMIT, SAP_LIST_DEFAULT_LIMIT
from sap_service_layer import (
    _escape_odata_literal,
    _raise_for_error,
    service_layer_session,
)


DOCUMENT_SPECS: list[dict[str, Any]] = [
    {"kind": "draft", "resource": "Drafts", "label": "草稿 / Draft", "base_type": 112},
    {"kind": "order", "resource": "Orders", "label": "销售订单 / Sales Order", "base_type": 17},
    {"kind": "delivery", "resource": "DeliveryNotes", "label": "发货单 / Delivery", "base_type": 15},
    {"kind": "invoice", "resource": "Invoices", "label": "应收发票 / A/R Invoice", "base_type": 13},
]

SPEC_BY_KIND = {item["kind"]: item for item in DOCUMENT_SPECS}
KIND_BY_BASE_TYPE = {int(item["base_type"]): item["kind"] for item in DOCUMENT_SPECS}

_DOC_OBJECT_LABELS = {
    "oOrders": "销售订单草稿 / Sales Order Draft",
    "oDeliveryNotes": "发货草稿 / Delivery Draft",
    "oInvoices": "发票草稿 / Invoice Draft",
}

_DOCUMENT_SELECT = ",".join(
    [
        "DocEntry",
        "DocNum",
        "CardCode",
        "CardName",
        "NumAtCard",
        "Comments",
        "DocDate",
        "DocDueDate",
        "CreationDate",
        "UpdateDate",
        "DocumentStatus",
        "Cancelled",
        "DocTotal",
        "DocCurrency",
        "DocObjectCode",
    ]
)

_DETAIL_EXPAND = "DocumentLines($select=LineNum,BaseType,BaseEntry,BaseLine,TargetType,TrgetEntry,ItemCode,Quantity)"
_BP_SELECT = "CardCode,CardName,Phone1,Cellular,EmailAddress,CardType,CreateDate,UpdateDate"


def _as_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _date_text(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    text = _as_text(value)
    if "T" in text:
        return text.replace("T", " ")
    return text


def _status_fields(item: dict[str, Any]) -> tuple[str, str]:
    canceled = _as_text(item.get("Cancelled")).upper()
    status = _as_text(item.get("DocumentStatus")).upper()
    if canceled in {"Y", "CANCELED"}:
        return "Canceled", "warn"
    if status in {"BOST_OPEN", "OPEN", "O"}:
        return "Open", "info"
    if status in {"BOST_CLOSE", "CLOSED", "C"}:
        return "Closed", "ok"
    return "Unknown", "warn"


def _document_label(spec: dict[str, Any], item: dict[str, Any]) -> str:
    if spec["kind"] != "draft":
        return spec["label"]
    doc_object_code = _as_text(item.get("DocObjectCode"))
    return _DOC_OBJECT_LABELS.get(doc_object_code, "Draft")


def _is_open_document(item: dict[str, Any]) -> bool:
    status = _as_text(item.get("DocumentStatus")).upper()
    canceled = _as_text(item.get("Cancelled")).upper()
    return status in {"BOST_OPEN", "OPEN", "O"} and canceled not in {"Y", "CANCELED", "TYES"}


def _build_search_filter(spec: dict[str, Any], query: str) -> str:
    cleaned = query.strip()
    if not cleaned:
        return ""

    escaped = _escape_odata_literal(cleaned)
    parts: list[str] = [
        f"CardCode eq '{escaped}'",
        f"NumAtCard eq '{escaped}'",
        f"contains(CardName,'{escaped}')",
        f"contains(Comments,'{escaped}')",
        f"contains(NumAtCard,'{escaped}')",
    ]

    if cleaned.isdigit():
        parts.extend(
            [
                f"DocEntry eq {int(cleaned)}",
                f"DocNum eq {int(cleaned)}",
            ]
        )

    if spec["kind"] == "draft":
        parts.append("(DocObjectCode eq 'oOrders' or DocObjectCode eq 'oDeliveryNotes' or DocObjectCode eq 'oInvoices')")

    if spec["kind"] == "draft":
        draft_scope = "(DocObjectCode eq 'oOrders' or DocObjectCode eq 'oDeliveryNotes' or DocObjectCode eq 'oInvoices')"
        search_scope = " or ".join(parts[:-1])
        return f"{draft_scope} and ({search_scope})"
    return " or ".join(parts)


def _normalize_document(spec: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    status_label, status_kind = _status_fields(item)
    doc_total = item.get("DocTotal")
    return {
        "kind": spec["kind"],
        "resource": spec["resource"],
        "label": _document_label(spec, item),
        "doc_entry": _as_int(item.get("DocEntry")),
        "doc_num": _as_int(item.get("DocNum")),
        "card_code": _as_text(item.get("CardCode")),
        "card_name": _as_text(item.get("CardName")),
        "external_ref": _as_text(item.get("NumAtCard")),
        "comments": _as_text(item.get("Comments")),
        "doc_date": _date_text(item.get("DocDate")),
        "due_date": _date_text(item.get("DocDueDate")),
        "create_date": _date_text(item.get("CreationDate")),
        "update_date": _date_text(item.get("UpdateDate")),
        "status_label": status_label,
        "status_kind": status_kind,
        "doc_currency": _as_text(item.get("DocCurrency")),
        "doc_total": float(doc_total) if doc_total is not None else 0.0,
        "doc_object_code": _as_text(item.get("DocObjectCode")),
        "document_lines": [
            {
                "line_num": _as_int(line.get("LineNum")),
                "base_type": _as_int(line.get("BaseType")),
                "base_entry": _as_int(line.get("BaseEntry")),
                "base_line": _as_int(line.get("BaseLine")),
                "target_type": _as_int(line.get("TargetType")),
                "target_entry": _as_int(line.get("TrgetEntry")),
                "item_code": _as_text(line.get("ItemCode")),
                "quantity": line.get("Quantity"),
            }
            for line in list(item.get("DocumentLines") or [])
        ],
    }


async def _query_documents(
    client,
    spec: dict[str, Any],
    query: str,
    limit: int,
) -> list[dict[str, Any]]:
    filter_text = _build_search_filter(spec, query)
    if not filter_text:
        return []
    params = {
        "$select": _DOCUMENT_SELECT,
        "$filter": filter_text,
        "$orderby": "UpdateDate desc,DocDate desc,DocNum desc",
        "$top": str(limit),
    }
    response = await client.get(f"/{spec['resource']}", params=params)
    await _raise_for_error(response)
    payload = response.json()
    return [_normalize_document(spec, item) for item in list(payload.get("value") or [])]


async def _query_open_documents(
    client,
    spec: dict[str, Any],
    limit: int,
) -> list[dict[str, Any]]:
    filters = [
        "(DocumentStatus eq 'bost_Open' or DocumentStatus eq 'O')",
        "(Cancelled eq 'tNO' or Cancelled eq 'N')",
    ]
    if spec["kind"] == "draft":
        filters.append("(DocObjectCode eq 'oOrders' or DocObjectCode eq 'oDeliveryNotes' or DocObjectCode eq 'oInvoices')")
    params = {
        "$select": _DOCUMENT_SELECT,
        "$filter": " and ".join(filters),
        "$orderby": "UpdateDate desc,DocDate desc,DocNum desc",
        "$top": str(limit),
    }
    response = await client.get(f"/{spec['resource']}", params=params)
    await _raise_for_error(response)
    payload = response.json()
    return [_normalize_document(spec, item) for item in list(payload.get("value") or []) if _is_open_document(item)]


def _dedupe_documents(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, int]] = set()
    output: list[dict[str, Any]] = []
    for item in items:
        key = (item["kind"], int(item.get("doc_entry") or 0))
        if key in seen or key[1] <= 0:
            continue
        seen.add(key)
        output.append(item)
    return output


def _search_rank(item: dict[str, Any], query: str) -> tuple[int, str, int]:
    cleaned = query.strip()
    exacts = [
        str(item.get("doc_entry") or ""),
        str(item.get("doc_num") or ""),
        _as_text(item.get("card_code")),
        _as_text(item.get("external_ref")),
    ]
    score = 5
    if cleaned and cleaned in exacts:
        score = 0
    elif cleaned and cleaned.lower() == _as_text(item.get("card_name")).lower():
        score = 1
    elif cleaned and cleaned.lower() in _as_text(item.get("external_ref")).lower():
        score = 2
    elif cleaned and cleaned.lower() in _as_text(item.get("comments")).lower():
        score = 3
    return (score, _as_text(item.get("update_date")), -int(item.get("doc_num") or 0))


async def search_sap_documents(query: str, limit: int = PROCESS_SEARCH_LIMIT) -> dict[str, Any]:
    cleaned = (query or "").strip()
    if not cleaned:
        return {"documents": [], "warnings": []}

    per_entity_limit = max(2, min(limit, 6))
    warnings: list[str] = []
    items: list[dict[str, Any]] = []

    async with service_layer_session() as client:
        results = await asyncio.gather(
            *[_query_documents(client, spec, cleaned, per_entity_limit) for spec in DOCUMENT_SPECS],
            return_exceptions=True,
        )

    for spec, result in zip(DOCUMENT_SPECS, results):
        if isinstance(result, Exception):
            warnings.append(f"SAP search failed for {spec['label']}: {result}")
            continue
        items.extend(result)

    deduped = _dedupe_documents(items)
    deduped.sort(key=lambda item: _search_rank(item, cleaned))
    return {"documents": deduped[:limit], "warnings": warnings}


async def _get_document_detail(client, kind: str, doc_entry: int) -> dict[str, Any] | None:
    spec = SPEC_BY_KIND[kind]
    response = await client.get(f"/{spec['resource']}({doc_entry})")
    if response.status_code == 404:
        return None
    await _raise_for_error(response)
    return _normalize_document(spec, response.json())


async def _get_business_partner(client, card_code: str) -> dict[str, Any] | None:
    cleaned = card_code.strip()
    if not cleaned:
        return None
    escaped = _escape_odata_literal(cleaned)
    response = await client.get(f"/BusinessPartners('{escaped}')", params={"$select": _BP_SELECT})
    if response.status_code == 404:
        return None
    await _raise_for_error(response)
    payload = response.json()
    return {
        "card_code": _as_text(payload.get("CardCode")),
        "card_name": _as_text(payload.get("CardName")),
        "phone": _as_text(payload.get("Phone1")) or _as_text(payload.get("Cellular")),
        "email": _as_text(payload.get("EmailAddress")),
        "card_type": _as_text(payload.get("CardType")),
        "create_date": _date_text(payload.get("CreateDate")),
        "update_date": _date_text(payload.get("UpdateDate")),
    }


async def _fetch_base_documents(client, root_document: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    tasks: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()

    for line in list(root_document.get("document_lines") or []):
        base_type = int(line.get("base_type") or 0)
        base_entry = int(line.get("base_entry") or 0)
        kind = KIND_BY_BASE_TYPE.get(base_type)
        if not kind or base_entry <= 0:
            continue
        key = (kind, base_entry)
        if key in seen:
            continue
        seen.add(key)
        tasks.append(key)

    if not tasks:
        return [], warnings

    results = await asyncio.gather(
        *[_get_document_detail(client, kind, doc_entry) for kind, doc_entry in tasks],
        return_exceptions=True,
    )
    items: list[dict[str, Any]] = []
    for (kind, doc_entry), result in zip(tasks, results):
        if isinstance(result, Exception):
            warnings.append(f"Failed to load base document {kind}:{doc_entry}: {result}")
            continue
        if result:
            items.append(result)
    return items, warnings


async def _fetch_related_candidates(client, root_document: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    filters: list[str] = []
    if _as_text(root_document.get("card_code")):
        filters.append(_as_text(root_document.get("card_code")))
    if _as_text(root_document.get("external_ref")):
        filters.append(_as_text(root_document.get("external_ref")))

    warnings: list[str] = []
    if not filters:
        return [], warnings

    results = await asyncio.gather(
        *[search_sap_documents(filter_value, limit=8) for filter_value in filters],
        return_exceptions=True,
    )
    items: list[dict[str, Any]] = []
    for result in results:
        if isinstance(result, Exception):
            warnings.append(f"Related SAP search failed: {result}")
            continue
        warnings.extend(result.get("warnings") or [])
        items.extend(result.get("documents") or [])

    candidates = [
        item
        for item in _dedupe_documents(items)
        if not (
            item["kind"] == root_document["kind"]
            and int(item.get("doc_entry") or 0) == int(root_document.get("doc_entry") or 0)
        )
    ][:10]

    detail_results = await asyncio.gather(
        *[_get_document_detail(client, item["kind"], int(item["doc_entry"])) for item in candidates],
        return_exceptions=True,
    )

    detailed_items: list[dict[str, Any]] = []
    for item, result in zip(candidates, detail_results):
        if isinstance(result, Exception):
            warnings.append(f"Failed to load related detail {item['kind']}:{item['doc_entry']}: {result}")
            continue
        if result:
            detailed_items.append(result)
    return detailed_items, warnings


async def load_sap_process_context(doc_kind: str, doc_entry: int) -> dict[str, Any]:
    kind = (doc_kind or "").strip().lower()
    if kind not in SPEC_BY_KIND:
        raise LookupError(f"Unsupported doc_kind: {doc_kind}")
    if int(doc_entry or 0) <= 0:
        raise LookupError("doc_entry is required")

    async with service_layer_session() as client:
        root_document = await _get_document_detail(client, kind, int(doc_entry))
        if not root_document:
            raise LookupError(f"SAP document not found: {kind}:{doc_entry}")

        business_partner_task = _get_business_partner(client, _as_text(root_document.get("card_code")))
        base_documents_task = _fetch_base_documents(client, root_document)
        related_documents_task = _fetch_related_candidates(client, root_document)

        business_partner, (base_documents, base_warnings), (related_documents, related_warnings) = await asyncio.gather(
            business_partner_task,
            base_documents_task,
            related_documents_task,
        )

    warnings = []
    warnings.extend(base_warnings)
    warnings.extend(related_warnings)

    all_related = _dedupe_documents(base_documents + related_documents)
    return {
        "root_document": root_document,
        "business_partner": business_partner,
        "related_documents": all_related,
        "warnings": warnings,
    }


def _document_sort_key(item: dict[str, Any]) -> tuple[str, str, int]:
    return (
        _as_text(item.get("update_date")) or _as_text(item.get("create_date")) or _as_text(item.get("doc_date")),
        _as_text(item.get("doc_date")),
        int(item.get("doc_num") or 0),
    )


def _summarize_related_documents(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for item in items[:6]:
        output.append(
            {
                "kind": item["kind"],
                "label": item["label"],
                "doc_entry": int(item.get("doc_entry") or 0),
                "doc_num": int(item.get("doc_num") or 0),
                "status_label": _as_text(item.get("status_label")) or "Unknown",
                "status_kind": _as_text(item.get("status_kind")) or "warn",
                "doc_date": _as_text(item.get("doc_date")),
                "card_code": _as_text(item.get("card_code")),
                "external_ref": _as_text(item.get("external_ref")),
            }
        )
    return output


async def _build_open_flow_item(client, root_document: dict[str, Any]) -> dict[str, Any]:
    detail = await _get_document_detail(client, root_document["kind"], int(root_document["doc_entry"]))
    if not detail:
        raise LookupError(f"SAP document not found: {root_document['kind']}:{root_document['doc_entry']}")

    base_documents, base_warnings = await _fetch_base_documents(client, detail)
    related_documents, related_warnings = await _fetch_related_candidates(client, detail)
    all_related = _dedupe_documents(base_documents + related_documents)
    related_summary = _summarize_related_documents(all_related)

    open_related = [item for item in all_related if str(item.get("status_label") or "").lower() == "open"]
    warning_messages: list[str] = []
    warning_messages.extend(base_warnings)
    warning_messages.extend(related_warnings)
    if detail["kind"] == "draft" and not open_related:
        warning_messages.append("Open draft has no open downstream related form.")

    return {
        "root": {
            "kind": detail["kind"],
            "label": detail["label"],
            "doc_entry": int(detail.get("doc_entry") or 0),
            "doc_num": int(detail.get("doc_num") or 0),
            "card_code": _as_text(detail.get("card_code")),
            "card_name": _as_text(detail.get("card_name")),
            "external_ref": _as_text(detail.get("external_ref")),
            "doc_date": _as_text(detail.get("doc_date")),
            "update_date": _as_text(detail.get("update_date")) or _as_text(detail.get("create_date")),
            "status_label": _as_text(detail.get("status_label")) or "Unknown",
            "status_kind": _as_text(detail.get("status_kind")) or "warn",
            "amount_text": f"{detail.get('doc_total', 0.0):.2f} {_as_text(detail.get('doc_currency'))}".strip(),
            "detail_url": f"/process?doc_kind={detail['kind']}&doc_entry={int(detail.get('doc_entry') or 0)}",
        },
        "related_forms": related_summary,
        "related_open_count": len(open_related),
        "related_total_count": len(all_related),
        "warnings": warning_messages[:4],
    }


async def list_open_sap_flows(doc_kind: str = "", limit: int = SAP_LIST_DEFAULT_LIMIT) -> dict[str, Any]:
    normalized_kind = (doc_kind or "").strip().lower()
    specs = DOCUMENT_SPECS
    if normalized_kind:
        if normalized_kind not in SPEC_BY_KIND:
            raise LookupError(f"Unsupported doc_kind: {doc_kind}")
        specs = [SPEC_BY_KIND[normalized_kind]]

    requested_limit = max(1, min(int(limit or SAP_LIST_DEFAULT_LIMIT), 100))
    per_type_limit = requested_limit if normalized_kind else max(6, requested_limit)

    warnings: list[str] = []
    async with service_layer_session() as client:
        result_sets = await asyncio.gather(
            *[_query_open_documents(client, spec, per_type_limit) for spec in specs],
            return_exceptions=True,
        )

        roots: list[dict[str, Any]] = []
        for spec, result in zip(specs, result_sets):
            if isinstance(result, Exception):
                warnings.append(f"Failed to list open {spec['label']}: {result}")
                continue
            roots.extend(result)

        roots = _dedupe_documents(roots)
        roots.sort(key=_document_sort_key, reverse=True)
        selected_roots = roots[:requested_limit]

        detailed_results = await asyncio.gather(
            *[_build_open_flow_item(client, item) for item in selected_roots],
            return_exceptions=True,
        )

    flow_items: list[dict[str, Any]] = []
    for item, result in zip(selected_roots, detailed_results):
        if isinstance(result, Exception):
            warnings.append(f"Failed to build flow summary for {item['kind']}:{item['doc_entry']}: {result}")
            continue
        flow_items.append(result)

    counts_by_kind = {spec["kind"]: 0 for spec in DOCUMENT_SPECS}
    for item in flow_items:
        counts_by_kind[item["root"]["kind"]] = counts_by_kind.get(item["root"]["kind"], 0) + 1

    return {
        "phase": "distributed-collaboration",
        "doc_kind": normalized_kind,
        "limit": requested_limit,
        "total": len(flow_items),
        "counts_by_kind": counts_by_kind,
        "items": flow_items,
        "warnings": warnings,
    }


def process_capabilities() -> dict[str, Any]:
    return {
        "phase": "distributed-collaboration",
        "sap": {
            "available": True,
            "query_inputs": [
                "SAP DocEntry / 单据内部编号",
                "SAP DocNum / 单据编号",
                "Customer Code / 客户编码",
                "External Reference Number / 外部参考号",
                "Card Name / Comments keyword / 客户名或备注关键字",
            ],
            "document_types": [item["kind"] for item in DOCUMENT_SPECS],
            "display_endpoints": [
                "/process/search",
                "/process/detail",
                "/sap_list/data",
            ],
            "control_endpoints": [
                "/process/reset-plan",
                "/process/reset-execute",
            ],
        },
        "bpm": {
            "available": True,
            "mode": "service-layer-http-gateway / SAP HTTP gateway",
            "reason": "sap_auto exposes a generic SAP Service Layer HTTP gateway for BPM and other callers, while higher-level process endpoints remain available.",
            "gateway_endpoints": [
                "/sap/command",
                "/sap/command/meta",
                "/sap/command/{service_path}",
            ],
            "legacy_process_endpoints": [
                "/process/bpm-link",
                "/process/bpm-link/reset-plan",
                "/process/bpm-link/reset-execute",
            ],
            "coordination_notes": [
                "bpm_auto may use /process/search, /process/detail, /sap_list/data, /process/reset-plan, /process/reset-execute and /sap/command* as stable collaboration endpoints.",
                "Blacklist allowlist must keep /sap, /process and /sap_list reachable, otherwise bpm_auto remote calls will be blocked.",
            ],
        },
    }
