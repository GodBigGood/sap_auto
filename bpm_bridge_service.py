# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
from typing import Any

from config import RESET_EXECUTION_CONFIRM_PHRASE
from process_reset_service import (
    PAYMENT_SELECT,
    SALES_DOC_SPECS,
    _fetch_document,
    _normalize_payment,
    build_reset_plan,
    execute_reset_plan,
)
from sap_service_layer import _raise_for_error, service_layer_session


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _bool(value: Any) -> bool:
    text = _text(value).lower()
    return text in {"1", "true", "yes", "y", "tyes"}


def _sales_summary(item: dict[str, Any] | None) -> dict[str, Any] | None:
    if not item:
        return None
    return {
        "kind": _text(item.get("kind")),
        "label": _text(item.get("label")),
        "doc_entry": _int(item.get("doc_entry")),
        "doc_num": _int(item.get("doc_num")),
        "card_code": _text(item.get("card_code")),
        "card_name": _text(item.get("card_name")),
        "external_ref": _text(item.get("external_ref")),
        "doc_date": _text(item.get("doc_date")),
        "status_label": _text(item.get("status_label")) or "Unknown",
        "status_kind": _text(item.get("status_kind")) or "warn",
    }


def _payment_summary(item: dict[str, Any] | None) -> dict[str, Any] | None:
    if not item:
        return None
    return {
        "kind": "incoming_payment",
        "label": _text(item.get("label")) or "Incoming Payment",
        "doc_entry": _int(item.get("doc_entry")),
        "doc_num": _int(item.get("doc_num")),
        "card_code": _text(item.get("card_code")),
        "card_name": _text(item.get("card_name")),
        "doc_date": _text(item.get("doc_date")),
        "status_label": _text(item.get("status_label")) or "Unknown",
        "status_kind": _text(item.get("status_kind")) or "warn",
        "matched_documents": list(item.get("matched_documents") or []),
    }


async def _fetch_payment(client, doc_entry: int) -> dict[str, Any] | None:
    if doc_entry <= 0:
        return None
    response = await client.get(
        f"/IncomingPayments({doc_entry})",
        params={"$select": PAYMENT_SELECT},
    )
    if response.status_code == 404:
        return None
    await _raise_for_error(response)
    return _normalize_payment(response.json())


async def _resolve_sales_document(client, doc_entry: int) -> dict[str, Any] | None:
    if doc_entry <= 0:
        return None
    tasks = [_fetch_document(client, kind, doc_entry) for kind in SALES_DOC_SPECS]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for result in results:
        if isinstance(result, Exception):
            continue
        if result:
            return result
    return None


async def _resolve_payment_sales_documents(client, payment: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not payment:
        return []
    doc_entries: list[int] = []
    for line in list(payment.get("payment_invoices") or []):
        doc_entry = _int(line.get("doc_entry"))
        if doc_entry > 0 and doc_entry not in doc_entries:
            doc_entries.append(doc_entry)
    if not doc_entries:
        return []
    results = await asyncio.gather(
        *[_resolve_sales_document(client, doc_entry) for doc_entry in doc_entries],
        return_exceptions=True,
    )
    documents: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for result in results:
        if isinstance(result, Exception) or not result:
            continue
        key = (_text(result.get("kind")), _int(result.get("doc_entry")))
        if key in seen:
            continue
        seen.add(key)
        documents.append(result)
    return documents


def _customer_matches(stored_code: str, stored_name: str, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    codes = {_text(item.get("card_code")) for item in candidates if _text(item.get("card_code"))}
    names = {_text(item.get("card_name")) for item in candidates if _text(item.get("card_name"))}
    return {
        "customer_code_match": (not stored_code) or (stored_code in codes),
        "customer_name_match": (not stored_name) or (stored_name in names),
        "candidate_codes": sorted(codes),
        "candidate_names": sorted(names),
    }


def _pick_reset_root(
    stored_doc_entry: int,
    stored_pay_doc_entry: int,
    sales_document: dict[str, Any] | None,
    payment_document: dict[str, Any] | None,
    payment_sales_documents: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str, str]:
    if payment_document:
        if payment_sales_documents:
            for candidate in payment_sales_documents:
                if _int(candidate.get("doc_entry")) == stored_doc_entry and _text(candidate.get("kind")) in SALES_DOC_SPECS:
                    return candidate, "incoming_payment", "Matched the stored DocEntry from Incoming Payment."
            for candidate in payment_sales_documents:
                if _text(candidate.get("kind")) == "invoice":
                    return candidate, "incoming_payment", "Derived reset root from payment-applied invoice."
            candidate = payment_sales_documents[0]
            return candidate, "incoming_payment", "Derived reset root from payment-applied sales document."
        if sales_document and _text(sales_document.get("kind")) == "invoice":
            return sales_document, "incoming_payment", "Using stored invoice DocEntry as the reset root."
        return None, "", "Incoming Payment was found, but no linked sales document could be derived."

    if sales_document and stored_pay_doc_entry <= 0:
        return None, "", "Only sales-side document reference is present. No automatic SAP reset target was inferred."

    return None, "", "No SAP reset root was derived."


async def get_bpm_link_summary(
    *,
    record_id: int = 0,
    business_key: str = "",
    sn: str = "",
    doc_entry: int = 0,
    pay_doc_entry: int = 0,
    customer_code: str = "",
    customer_name: str = "",
    sap_synced: Any = False,
) -> dict[str, Any]:
    stored = {
        "record_id": int(record_id or 0),
        "business_key": _text(business_key),
        "sn": _text(sn),
        "doc_entry": _int(doc_entry),
        "pay_doc_entry": _int(pay_doc_entry),
        "customer_code": _text(customer_code),
        "customer_name": _text(customer_name),
        "sap_synced": _bool(sap_synced),
    }
    has_sap_reference = bool(stored["sap_synced"] or stored["doc_entry"] > 0 or stored["pay_doc_entry"] > 0)
    if not has_sap_reference:
        return {
            "status": "bpm_only",
            "has_sap_reference": False,
            "stored": stored,
            "resolved": {
                "sales_document": None,
                "incoming_payment": None,
                "payment_sales_documents": [],
                "reset_root": None,
            },
            "consistency": {
                "doc_entry_resolved": False,
                "pay_doc_entry_resolved": False,
                "customer_code_match": True,
                "customer_name_match": True,
                "candidate_codes": [],
                "candidate_names": [],
            },
            "recommended_reset": {
                "available": False,
                "target": "",
                "reason": "No SAP reference is recorded on the BPM side.",
            },
            "notes": ["BPM record has not been synchronized to SAP yet."],
            "risks": [],
        }

    async with service_layer_session() as client:
        sales_document, payment_document = await asyncio.gather(
            _resolve_sales_document(client, stored["doc_entry"]),
            _fetch_payment(client, stored["pay_doc_entry"]),
        )
        payment_sales_documents = await _resolve_payment_sales_documents(client, payment_document)

    reset_root, reset_target, reset_reason = _pick_reset_root(
        stored_doc_entry=stored["doc_entry"],
        stored_pay_doc_entry=stored["pay_doc_entry"],
        sales_document=sales_document,
        payment_document=payment_document,
        payment_sales_documents=payment_sales_documents,
    )
    consistency = _customer_matches(
        stored_code=stored["customer_code"],
        stored_name=stored["customer_name"],
        candidates=[item for item in [sales_document, payment_document, *payment_sales_documents] if item],
    )
    consistency["doc_entry_resolved"] = bool(sales_document)
    consistency["pay_doc_entry_resolved"] = bool(payment_document)

    risks: list[dict[str, Any]] = []
    if stored["doc_entry"] > 0 and not sales_document:
        risks.append(
            {
                "level": "warn",
                "title": "Stored DocEntry not resolved",
                "detail": f"The BPM record stores SAP DocEntry {stored['doc_entry']}, but sap_auto could not resolve it.",
            }
        )
    if stored["pay_doc_entry"] > 0 and not payment_document:
        risks.append(
            {
                "level": "warn",
                "title": "Stored PayDocEntry not resolved",
                "detail": f"The BPM record stores PayDocEntry {stored['pay_doc_entry']}, but sap_auto could not resolve it.",
            }
        )
    if not consistency["customer_code_match"]:
        risks.append(
            {
                "level": "warn",
                "title": "Customer code mismatch",
                "detail": f"BPM customer_code={stored['customer_code']} is different from the SAP documents resolved by sap_auto.",
            }
        )
    if not consistency["customer_name_match"]:
        risks.append(
            {
                "level": "info",
                "title": "Customer name mismatch",
                "detail": f"BPM customer_name={stored['customer_name']} is different from the SAP documents resolved by sap_auto.",
            }
        )
    if payment_document and not payment_sales_documents:
        risks.append(
            {
                "level": "warn",
                "title": "Payment root could not be linked back",
                "detail": "Incoming Payment was found, but no linked sales-side document was derived from PaymentInvoices.",
            }
        )

    if not has_sap_reference:
        status = "bpm_only"
    elif consistency["doc_entry_resolved"] and (stored["pay_doc_entry"] <= 0 or consistency["pay_doc_entry_resolved"]):
        status = "synced"
    elif consistency["doc_entry_resolved"] or consistency["pay_doc_entry_resolved"]:
        status = "partial"
    else:
        status = "unresolved"

    return {
        "status": status,
        "has_sap_reference": has_sap_reference,
        "stored": stored,
        "resolved": {
            "sales_document": _sales_summary(sales_document),
            "incoming_payment": _payment_summary(payment_document),
            "payment_sales_documents": [_sales_summary(item) for item in payment_sales_documents],
            "reset_root": _sales_summary(reset_root),
        },
        "consistency": consistency,
        "recommended_reset": {
            "available": bool(reset_root and reset_target),
            "doc_kind": _text((reset_root or {}).get("kind")),
            "doc_entry": _int((reset_root or {}).get("doc_entry")),
            "target": reset_target,
            "reason": reset_reason,
        },
        "notes": [
            "sap_auto resolves SAP references from the BPM-side DocEntry and PayDocEntry values.",
            "The recommended reset stays conservative: payment-linked flows default to Incoming Payment reset only.",
        ],
        "risks": risks,
    }


async def get_bpm_link_reset_plan(**kwargs: Any) -> dict[str, Any]:
    summary = await get_bpm_link_summary(**kwargs)
    recommended = summary["recommended_reset"]
    reset_payload = {
        "available": False,
        "execution_required": False,
        "execution_allowed": False,
        "doc_kind": "",
        "doc_entry": 0,
        "target": "",
        "reason": "No SAP reset is required.",
        "actions": [],
        "manual_blockers": [],
        "confirm_phrase": RESET_EXECUTION_CONFIRM_PHRASE,
        "plan": None,
    }
    if not summary["has_sap_reference"]:
        return {"summary": summary, "reset": reset_payload}

    if not recommended["available"]:
        reset_payload["reason"] = recommended["reason"] or "SAP references exist, but no safe reset root was derived."
        return {"summary": summary, "reset": reset_payload}

    doc_kind = _text(recommended["doc_kind"])
    doc_entry = _int(recommended["doc_entry"])
    target = _text(recommended["target"])

    try:
        plan = await build_reset_plan(doc_kind=doc_kind, doc_entry=doc_entry, target=target)
    except Exception as exc:
        reset_payload["reason"] = f"Failed to build remote SAP reset plan: {exc}"
        return {"summary": summary, "reset": reset_payload}

    reset_payload.update(
        {
            "available": True,
            "execution_required": bool(plan.get("actions") or []),
            "execution_allowed": bool(plan.get("execution_allowed")) or not bool(plan.get("actions") or []),
            "doc_kind": doc_kind,
            "doc_entry": doc_entry,
            "target": target,
            "reason": "No active SAP rollback action is required." if not (plan.get("actions") or []) else "",
            "actions": list(plan.get("actions") or []),
            "manual_blockers": list(plan.get("manual_blockers") or []),
            "confirm_phrase": _text(plan.get("confirm_phrase")) or RESET_EXECUTION_CONFIRM_PHRASE,
            "plan": plan,
        }
    )
    return {"summary": summary, "reset": reset_payload}


async def execute_bpm_link_reset(confirm_phrase: str, **kwargs: Any) -> dict[str, Any]:
    payload = await get_bpm_link_reset_plan(**kwargs)
    reset = payload["reset"]
    if (confirm_phrase or "").strip() != RESET_EXECUTION_CONFIRM_PHRASE:
        raise PermissionError("Confirmation phrase does not match the sap_auto reset phrase.")
    if not reset["available"]:
        raise RuntimeError(reset["reason"] or "No remote SAP reset plan is available.")
    if not reset["execution_required"]:
        return {
            "executed": False,
            "required": False,
            "message": reset["reason"] or "No active SAP rollback action is required.",
            "plan": payload,
        }
    if not reset["execution_allowed"]:
        raise RuntimeError("Remote SAP reset plan contains blocking manual prerequisites.")

    result = await execute_reset_plan(
        doc_kind=reset["doc_kind"],
        doc_entry=int(reset["doc_entry"]),
        target=reset["target"],
        confirm_phrase=confirm_phrase,
    )
    return {
        "executed": True,
        "required": True,
        "plan": payload,
        "result": result,
    }
