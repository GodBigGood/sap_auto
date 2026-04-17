# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Any

from bpm_bridge_service import (
    execute_bpm_link_reset,
    get_bpm_link_reset_plan,
    get_bpm_link_summary,
)
from logger import log
from process_linker import build_process_bundle as build_linked_bundle
from process_reset_service import build_reset_plan, execute_reset_plan
from process_sap_service import (
    list_open_sap_flows,
    load_sap_process_context,
    process_capabilities,
    search_sap_documents,
)


def _candidate_summary(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": item["kind"],
        "label": item["label"],
        "doc_entry": int(item.get("doc_entry") or 0),
        "doc_num": int(item.get("doc_num") or 0),
        "card_code": str(item.get("card_code") or ""),
        "card_name": str(item.get("card_name") or ""),
        "external_ref": str(item.get("external_ref") or ""),
        "doc_date": str(item.get("doc_date") or ""),
        "status_label": str(item.get("status_label") or "Unknown"),
        "status_kind": str(item.get("status_kind") or "warn"),
        "title": f"{item['label']} #{item.get('doc_num') or item.get('doc_entry')}",
        "subtitle": str(item.get("comments") or "") or str(item.get("card_name") or ""),
    }


async def search_process_candidates(query: str) -> dict[str, Any]:
    cleaned = (query or "").strip()
    if not cleaned:
        return {
            "query": "",
            "phase": "distributed-collaboration",
            "candidates": [],
            "warnings": [],
            "capabilities": process_capabilities(),
        }

    payload = await search_sap_documents(cleaned)
    candidates = [_candidate_summary(item) for item in payload.get("documents") or []]
    warnings = list(payload.get("warnings") or [])
    if not candidates:
        warnings.append("No matching SAP document was found on the target-server sap_auto.")

    return {
        "query": cleaned,
        "phase": "distributed-collaboration",
        "candidates": candidates,
        "warnings": warnings,
        "capabilities": process_capabilities(),
    }


async def build_process_bundle(doc_kind: str, doc_entry: int) -> dict[str, Any]:
    context = await load_sap_process_context(doc_kind, doc_entry)
    bundle = build_linked_bundle(
        root_document=context["root_document"],
        related_documents=context.get("related_documents") or [],
        business_partner=context.get("business_partner"),
        warnings=context.get("warnings") or [],
    )
    bundle["lookup_summary"] = {
        "phase": "distributed-collaboration",
        "query_basis": {
            "doc_kind": doc_kind,
            "doc_entry": int(doc_entry),
        },
        "capabilities": process_capabilities(),
    }
    log(f"[PROCESS] Built target-server SAP bundle for {doc_kind}:{doc_entry}")
    return bundle


async def get_process_capabilities() -> dict[str, Any]:
    return process_capabilities()


async def list_sap_open_flows(doc_kind: str = "", limit: int = 24) -> dict[str, Any]:
    payload = await list_open_sap_flows(doc_kind=doc_kind, limit=limit)
    log(f"[SAP_LIST] Listed open SAP flows kind={doc_kind or 'all'} total={payload.get('total', 0)}")
    return payload


async def get_reset_plan(doc_kind: str, doc_entry: int, target: str) -> dict[str, Any]:
    payload = await build_reset_plan(doc_kind=doc_kind, doc_entry=doc_entry, target=target)
    log(f"[RESET] Built reset plan for {doc_kind}:{doc_entry} target={target}")
    return payload


async def run_reset_plan(doc_kind: str, doc_entry: int, target: str, confirm_phrase: str) -> dict[str, Any]:
    payload = await execute_reset_plan(doc_kind=doc_kind, doc_entry=doc_entry, target=target, confirm_phrase=confirm_phrase)
    log(f"[RESET] Executed reset plan for {doc_kind}:{doc_entry} target={target}")
    return payload


async def get_bpm_bridge_summary(**kwargs: Any) -> dict[str, Any]:
    payload = await get_bpm_link_summary(**kwargs)
    log(
        "[BPM_BRIDGE] Built summary "
        f"business_key={kwargs.get('business_key') or '-'} "
        f"doc_entry={kwargs.get('doc_entry') or '-'} pay_doc_entry={kwargs.get('pay_doc_entry') or '-'}"
    )
    return payload


async def get_bpm_bridge_reset_plan(**kwargs: Any) -> dict[str, Any]:
    payload = await get_bpm_link_reset_plan(**kwargs)
    log(
        "[BPM_BRIDGE] Built reset plan "
        f"business_key={kwargs.get('business_key') or '-'} "
        f"doc_entry={kwargs.get('doc_entry') or '-'} pay_doc_entry={kwargs.get('pay_doc_entry') or '-'}"
    )
    return payload


async def run_bpm_bridge_reset(confirm_phrase: str, **kwargs: Any) -> dict[str, Any]:
    payload = await execute_bpm_link_reset(confirm_phrase=confirm_phrase, **kwargs)
    log(
        "[BPM_BRIDGE] Executed reset "
        f"business_key={kwargs.get('business_key') or '-'} "
        f"doc_entry={kwargs.get('doc_entry') or '-'} pay_doc_entry={kwargs.get('pay_doc_entry') or '-'}"
    )
    return payload
