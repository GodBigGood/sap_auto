# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
from datetime import date, datetime
from typing import Any

from config import RESET_EXECUTION_CONFIRM_PHRASE, RESET_PLAN_CANDIDATE_LIMIT
from sap_service_layer import ServiceLayerError, _escape_odata_literal, _raise_for_error, service_layer_session


SALES_DOC_SPECS: dict[str, dict[str, Any]] = {
    "order": {"resource": "Orders", "label": "Sales Order", "base_type": 17},
    "delivery": {"resource": "DeliveryNotes", "label": "Delivery", "base_type": 15},
    "invoice": {"resource": "Invoices", "label": "A/R Invoice", "base_type": 13},
    "return": {"resource": "Returns", "label": "Return", "base_type": 16},
    "credit_note": {"resource": "CreditNotes", "label": "A/R Credit Memo", "base_type": 14},
}

KIND_BY_BASE_TYPE = {int(spec["base_type"]): kind for kind, spec in SALES_DOC_SPECS.items()}
RESET_TARGETS = {
    "sales_order": {
        "label": "重启销售订单 / Restart Sales Order",
        "cancel_doc_kinds": {"credit_note", "return", "invoice", "delivery", "order"},
        "cancel_payments": True,
        "required_kind": "order",
    },
    "delivery": {
        "label": "重启发货单 / Restart Delivery",
        "cancel_doc_kinds": {"credit_note", "return", "invoice", "delivery"},
        "cancel_payments": True,
        "required_kind": "delivery",
    },
    "invoice": {
        "label": "重启应收发票 / Restart A/R Invoice",
        "cancel_doc_kinds": {"credit_note", "return", "invoice"},
        "cancel_payments": True,
        "required_kind": "invoice",
    },
    "incoming_payment": {
        "label": "重启收款 / Restart Incoming Payment",
        "cancel_doc_kinds": set(),
        "cancel_payments": True,
        "required_kind": "invoice",
    },
}

DOCUMENT_SELECT = ",".join(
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

PAYMENT_SELECT = ",".join(
    [
        "DocEntry",
        "DocNum",
        "DocDate",
        "CardCode",
        "CardName",
        "Cancelled",
        "TransferSum",
        "CashSum",
        "CounterReference",
        "Remarks",
        "JournalRemarks",
        "PaymentChecks",
        "PaymentInvoices",
    ]
)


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
    if canceled in {"Y", "CANCELED", "TYES"}:
        return "Canceled", "warn"
    if status in {"BOST_OPEN", "OPEN", "O"}:
        return "Open", "info"
    if status in {"BOST_CLOSE", "CLOSED", "C"}:
        return "Closed", "ok"
    return "Unknown", "warn"


def _normalize_document(kind: str, item: dict[str, Any]) -> dict[str, Any]:
    spec = SALES_DOC_SPECS[kind]
    status_label, status_kind = _status_fields(item)
    return {
        "kind": kind,
        "resource": spec["resource"],
        "label": spec["label"],
        "base_type": int(spec["base_type"]),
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
        "doc_total": float(item.get("DocTotal") or 0.0),
        "document_lines": [
            {
                "line_num": _as_int(line.get("LineNum")),
                "base_type": _as_int(line.get("BaseType")),
                "base_entry": _as_int(line.get("BaseEntry")),
                "target_type": _as_int(line.get("TargetType")),
                "target_entry": _as_int(line.get("TrgetEntry")),
            }
            for line in list(item.get("DocumentLines") or [])
        ],
    }


def _normalize_payment(item: dict[str, Any]) -> dict[str, Any]:
    canceled = _as_text(item.get("Cancelled")).upper()
    payment_checks = list(item.get("PaymentChecks") or [])
    payment_invoices = list(item.get("PaymentInvoices") or [])
    return {
        "kind": "incoming_payment",
        "label": "收款单 / Incoming Payment",
        "doc_entry": _as_int(item.get("DocEntry")),
        "doc_num": _as_int(item.get("DocNum")),
        "card_code": _as_text(item.get("CardCode")),
        "card_name": _as_text(item.get("CardName")),
        "doc_date": _date_text(item.get("DocDate")),
        "cancelled": canceled in {"Y", "CANCELED", "TYES"},
        "status_label": "Canceled" if canceled in {"Y", "CANCELED", "TYES"} else "Open",
        "status_kind": "warn" if canceled in {"Y", "CANCELED", "TYES"} else "info",
        "transfer_sum": float(item.get("TransferSum") or 0.0),
        "cash_sum": float(item.get("CashSum") or 0.0),
        "counter_reference": _as_text(item.get("CounterReference")),
        "remarks": _as_text(item.get("Remarks")) or _as_text(item.get("JournalRemarks")),
        "has_checks": bool(payment_checks),
        "payment_checks": payment_checks,
        "payment_invoices": [
            {
                "doc_entry": _as_int(line.get("DocEntry")),
                "invoice_type": _as_text(line.get("InvoiceType")),
                "sum_applied": float(line.get("SumApplied") or 0.0),
            }
            for line in payment_invoices
        ],
    }


async def _fetch_document(client, kind: str, doc_entry: int) -> dict[str, Any] | None:
    response = await client.get(f"/{SALES_DOC_SPECS[kind]['resource']}({doc_entry})")
    if response.status_code == 404:
        return None
    await _raise_for_error(response)
    return _normalize_document(kind, response.json())


async def _search_documents_by_card_code(client, kind: str, card_code: str, top: int = RESET_PLAN_CANDIDATE_LIMIT) -> list[dict[str, Any]]:
    if not card_code:
        return []
    response = await client.get(
        f"/{SALES_DOC_SPECS[kind]['resource']}",
        params={
            "$select": DOCUMENT_SELECT,
            "$filter": f"CardCode eq '{_escape_odata_literal(card_code)}'",
            "$orderby": "UpdateDate desc,DocDate desc,DocNum desc",
            "$top": str(top),
        },
    )
    await _raise_for_error(response)
    return [_normalize_document(kind, item) for item in list(response.json().get("value") or [])]


def _matches_parent(candidate: dict[str, Any], parent_kind: str, parent_doc_entry: int) -> bool:
    parent_base_type = int(SALES_DOC_SPECS[parent_kind]["base_type"])
    for line in list(candidate.get("document_lines") or []):
        if int(line.get("base_type") or 0) == parent_base_type and int(line.get("base_entry") or 0) == parent_doc_entry:
            return True
    return False


async def _find_child_documents(client, parent_document: dict[str, Any]) -> list[tuple[str, int]]:
    child_refs: list[tuple[str, int]] = []
    card_code = _as_text(parent_document.get("card_code"))
    if not card_code:
        return child_refs

    for child_kind in ["delivery", "invoice", "return", "credit_note"]:
        candidates = await _search_documents_by_card_code(client, child_kind, card_code)
        for candidate in candidates:
            if _matches_parent(candidate, parent_document["kind"], int(parent_document["doc_entry"])):
                ref = (child_kind, int(candidate["doc_entry"]))
                if ref not in child_refs:
                    child_refs.append(ref)
    return child_refs


async def _collect_sales_chain(client, root_kind: str, root_doc_entry: int) -> dict[str, dict[str, Any]]:
    queue: list[tuple[str, int]] = [(root_kind, int(root_doc_entry))]
    visited: dict[str, dict[str, Any]] = {}

    while queue:
        kind, doc_entry = queue.pop(0)
        key = f"{kind}:{doc_entry}"
        if key in visited:
            continue
        document = await _fetch_document(client, kind, doc_entry)
        if not document:
            continue
        visited[key] = document

        for line in list(document.get("document_lines") or []):
            base_type = int(line.get("base_type") or 0)
            base_entry = int(line.get("base_entry") or 0)
            base_kind = KIND_BY_BASE_TYPE.get(base_type)
            if base_kind and base_entry > 0:
                queue.append((base_kind, base_entry))

        child_refs = await _find_child_documents(client, document)
        queue.extend(child_refs)

    return visited


async def _find_incoming_payments(client, documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    invoice_entries = {
        int(item["doc_entry"])
        for item in documents
        if item["kind"] in {"invoice", "credit_note"} and int(item.get("doc_entry") or 0) > 0
    }
    if not invoice_entries:
        return []

    payments: list[dict[str, Any]] = []
    seen: set[int] = set()
    card_codes = {item["card_code"] for item in documents if _as_text(item.get("card_code"))}

    for card_code in card_codes:
        response = await client.get(
            "/IncomingPayments",
            params={
                "$select": PAYMENT_SELECT,
                "$filter": f"CardCode eq '{_escape_odata_literal(card_code)}'",
                "$orderby": "DocDate desc,DocEntry desc",
                "$top": "80",
            },
        )
        await _raise_for_error(response)
        for item in list(response.json().get("value") or []):
            normalized = _normalize_payment(item)
            matched = [line for line in normalized["payment_invoices"] if int(line["doc_entry"]) in invoice_entries]
            if not matched:
                continue
            if normalized["doc_entry"] in seen:
                continue
            seen.add(normalized["doc_entry"])
            normalized["matched_documents"] = sorted({int(line["doc_entry"]) for line in matched})
            payments.append(normalized)

    payments.sort(key=lambda item: (item.get("doc_date") or "", int(item.get("doc_num") or 0)), reverse=True)
    return payments


def _doc_sort_order(item: dict[str, Any]) -> tuple[int, int]:
    priority = {
        "credit_note": 10,
        "return": 20,
        "invoice": 30,
        "delivery": 40,
        "order": 50,
    }.get(item["kind"], 99)
    return (priority, -int(item.get("doc_entry") or 0))


def _available_targets(documents: list[dict[str, Any]], payments: list[dict[str, Any]]) -> list[str]:
    kinds = {item["kind"] for item in documents}
    targets = []
    if "order" in kinds:
        targets.append("sales_order")
    if "delivery" in kinds:
        targets.append("delivery")
    if "invoice" in kinds:
        targets.append("invoice")
    if payments:
        targets.append("incoming_payment")
    return targets


def _manual_blockers(payments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    blockers: list[dict[str, Any]] = []
    for payment in payments:
        if payment["cancelled"]:
            continue
        blockers.append(
            {
                "code": "manual_reconciliation_check",
                "severity": "warn",
                "title": "需要人工核对对账状态 / Manual reconciliation check required",
                "detail": f"Incoming Payment {payment['doc_num']} may already be internally reconciled. Verify reconciliation status before auto-cancel. / 该收款可能已内部对账，自动取消前请先人工核实。",
            }
        )
        if payment["has_checks"]:
            blockers.append(
                {
                    "code": "payment_checks_present",
                    "severity": "block",
                    "title": "存在支票/存款对象，需人工处理 / Payment checks/deposit handling required",
                    "detail": f"Incoming Payment {payment['doc_num']} contains checks. Cancel deposit/check objects manually before resetting. / 该收款含支票或存款关联，请先人工处理。",
                }
            )
    return blockers


def _build_actions(target: str, documents: list[dict[str, Any]], payments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    target_rule = RESET_TARGETS[target]
    actions: list[dict[str, Any]] = []
    sequence = 10

    if target_rule["cancel_payments"]:
        for payment in payments:
            if payment["cancelled"]:
                continue
            actions.append(
                {
                    "sequence": sequence,
                    "kind": "incoming_payment",
                    "label": "取消收款单 / Cancel Incoming Payment",
                    "doc_kind": "incoming_payment",
                    "doc_entry": int(payment["doc_entry"]),
                    "doc_num": int(payment["doc_num"]),
                    "mode": "auto",
                    "resource": "IncomingPayments",
                    "operation": "cancel",
                }
            )
            sequence += 10

    cancel_doc_kinds = target_rule["cancel_doc_kinds"]
    cancel_documents = [item for item in documents if item["kind"] in cancel_doc_kinds and item["status_label"] != "Canceled"]
    cancel_documents.sort(key=_doc_sort_order)

    for document in cancel_documents:
        operation = "create_cancellation_document"
        if document["kind"] == "order":
            operation = "cancel"
        actions.append(
            {
                "sequence": sequence,
                "kind": document["kind"],
                "label": f"取消 {document['label']} / Cancel {document['label']}",
                "doc_kind": document["kind"],
                "doc_entry": int(document["doc_entry"]),
                "doc_num": int(document["doc_num"]),
                "mode": "auto",
                "resource": document["resource"],
                "operation": operation,
            }
        )
        sequence += 10

    return actions


def _build_summary(root_document: dict[str, Any], documents: list[dict[str, Any]], payments: list[dict[str, Any]], target: str) -> dict[str, Any]:
    return {
        "root": {
            "kind": root_document["kind"],
            "label": root_document["label"],
            "doc_entry": int(root_document["doc_entry"]),
            "doc_num": int(root_document["doc_num"]),
            "card_code": root_document["card_code"],
            "card_name": root_document["card_name"],
        },
        "target": {
            "code": target,
            "label": RESET_TARGETS[target]["label"],
        },
        "documents": [
            {
                "kind": item["kind"],
                "label": item["label"],
                "doc_entry": int(item["doc_entry"]),
                "doc_num": int(item["doc_num"]),
                "status_label": item["status_label"],
                "doc_date": item["doc_date"],
            }
            for item in sorted(documents, key=lambda item: (item["doc_date"], item["doc_num"]))
        ],
        "payments": [
            {
                "doc_entry": int(item["doc_entry"]),
                "doc_num": int(item["doc_num"]),
                "doc_date": item["doc_date"],
                "status_label": item["status_label"],
                "matched_documents": item.get("matched_documents") or [],
            }
            for item in payments
        ],
    }


async def build_reset_plan(doc_kind: str, doc_entry: int, target: str) -> dict[str, Any]:
    normalized_kind = (doc_kind or "").strip().lower()
    normalized_target = (target or "").strip().lower()
    if normalized_kind not in SALES_DOC_SPECS:
        raise LookupError(f"Unsupported reset root doc_kind: {doc_kind}")
    if normalized_target not in RESET_TARGETS:
        raise LookupError(f"Unsupported reset target: {target}")

    async with service_layer_session() as client:
        root_document = await _fetch_document(client, normalized_kind, int(doc_entry))
        if not root_document:
            raise LookupError(f"SAP document not found: {doc_kind}:{doc_entry}")
        chain_map = await _collect_sales_chain(client, normalized_kind, int(doc_entry))
        documents = list(chain_map.values())
        payments = await _find_incoming_payments(client, documents)

    available_targets = _available_targets(documents, payments)
    if normalized_target not in available_targets:
        raise LookupError(f"Reset target {target} is not available for the current document chain.")

    blockers = _manual_blockers(payments if RESET_TARGETS[normalized_target]["cancel_payments"] else [])
    actions = _build_actions(normalized_target, documents, payments)
    execution_allowed = not any(item["severity"] == "block" for item in blockers)

    return {
        "summary": _build_summary(root_document, documents, payments, normalized_target),
        "available_targets": available_targets,
        "actions": actions,
        "manual_blockers": blockers,
        "execution_allowed": execution_allowed,
        "confirm_phrase": RESET_EXECUTION_CONFIRM_PHRASE,
        "notes": [
            "Planner is based on exact upstream base-link traversal plus downstream candidate scanning on the current SAP Service Layer. / 规划器基于上游基单链路和下游候选扫描构建。",
            "Internal reconciliation cannot be enumerated reliably from the current SAP instance; payment-related reset keeps a manual verification blocker. / 当前实例无法稳定枚举内部对账，因此收款相关重置保留人工核验阻塞项。",
            "Execution is intended for sales-side flows in the current SAP-first phase. / 当前执行器仅面向 SAP-first 阶段的销售侧流程。",
        ],
    }


async def _post_action(client, path: str) -> dict[str, Any]:
    response = await client.post(path, json={})
    await _raise_for_error(response)
    try:
        return response.json()
    except Exception:
        return {"status_code": response.status_code, "text": response.text}


async def _execute_action(client, action: dict[str, Any]) -> dict[str, Any]:
    doc_entry = int(action["doc_entry"])
    doc_kind = action["doc_kind"]

    if doc_kind == "incoming_payment":
        payload = await _post_action(client, f"/IncomingPayments({doc_entry})/Cancel")
        return {"action": action, "result": payload}

    resource = SALES_DOC_SPECS[doc_kind]["resource"]
    if action["operation"] == "cancel":
        payload = await _post_action(client, f"/{resource}({doc_entry})/Cancel")
        return {"action": action, "result": payload}

    try:
        payload = await _post_action(client, f"/{resource}({doc_entry})/CreateCancellationDocument")
        return {"action": action, "result": payload}
    except ServiceLayerError:
        service_map = {
            "invoice": "InvoicesService_Cancel2",
            "delivery": "DeliveryNotesService_Cancel2",
            "return": "ReturnsService_Cancel2",
            "credit_note": "CreditNotesService_Cancel2",
        }
        service_name = service_map.get(doc_kind)
        if not service_name:
            raise
        response = await client.post(f"/{service_name}", json={"DocEntry": doc_entry})
        await _raise_for_error(response)
        try:
            result = response.json()
        except Exception:
            result = {"status_code": response.status_code, "text": response.text}
        return {"action": action, "result": result}


async def execute_reset_plan(doc_kind: str, doc_entry: int, target: str, confirm_phrase: str) -> dict[str, Any]:
    plan = await build_reset_plan(doc_kind, doc_entry, target)
    if (confirm_phrase or "").strip() != RESET_EXECUTION_CONFIRM_PHRASE:
        raise PermissionError("Confirmation phrase does not match.")
    if not plan["execution_allowed"]:
        raise RuntimeError("Reset plan contains blocking manual prerequisites. Resolve them before execution.")

    results: list[dict[str, Any]] = []
    async with service_layer_session() as client:
        for action in sorted(plan["actions"], key=lambda item: int(item["sequence"])):
            results.append(await _execute_action(client, action))

    return {
        "plan": plan,
        "executed": True,
        "results": results,
    }
