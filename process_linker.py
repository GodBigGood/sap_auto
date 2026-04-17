# -*- coding: utf-8 -*-
from __future__ import annotations

from collections import defaultdict, deque
from typing import Any


def _doc_key(item: dict[str, Any]) -> str:
    return f"{item['kind']}:{int(item.get('doc_entry') or 0)}"


def _status_kind(item: dict[str, Any]) -> str:
    return str(item.get("status_kind") or "info")


def _status_label(item: dict[str, Any]) -> str:
    return str(item.get("status_label") or "Unknown")


def _safe_text(value: Any, fallback: str = "") -> str:
    text = "" if value is None else str(value).strip()
    return text or fallback


def _build_edges(documents: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    by_key = {_doc_key(item): item for item in documents}
    edges: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: set[tuple[str, str, str]] = set()

    for item in documents:
        target_key = _doc_key(item)
        for line in list(item.get("document_lines") or []):
            base_type = int(line.get("base_type") or 0)
            base_entry = int(line.get("base_entry") or 0)
            if base_entry <= 0 or base_type <= 0:
                continue
            source_key = ""
            if base_type == 17:
                source_key = f"order:{base_entry}"
            elif base_type == 15:
                source_key = f"delivery:{base_entry}"
            elif base_type == 13:
                source_key = f"invoice:{base_entry}"
            elif base_type == 112:
                source_key = f"draft:{base_entry}"

            if not source_key:
                continue
            relation_key = (source_key, target_key, "base_link")
            if relation_key in seen:
                continue
            seen.add(relation_key)
            if source_key in by_key:
                edges.append({"from": source_key, "to": target_key, "relation": "base_link"})
            else:
                warnings.append(f"Base document missing in current trace set: {source_key} -> {target_key}")

    return edges, warnings


def _walk_related(root_key: str, edges: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    parents: dict[str, list[str]] = defaultdict(list)
    children: dict[str, list[str]] = defaultdict(list)

    for edge in edges:
        source = str(edge.get("from") or "")
        target = str(edge.get("to") or "")
        if not source or not target:
            continue
        children[source].append(target)
        parents[target].append(source)

    upstream: set[str] = set()
    downstream: set[str] = set()

    queue = deque([root_key])
    seen = {root_key}
    while queue:
        current = queue.popleft()
        for parent in parents.get(current, []):
            if parent in seen:
                continue
            seen.add(parent)
            upstream.add(parent)
            queue.append(parent)

    queue = deque([root_key])
    seen = {root_key}
    while queue:
        current = queue.popleft()
        for child in children.get(current, []):
            if child in seen:
                continue
            seen.add(child)
            downstream.add(child)
            queue.append(child)

    return upstream, downstream


def _timeline_for_document(item: dict[str, Any]) -> list[dict[str, Any]]:
    title = f"{item['label']} #{item.get('doc_num') or item.get('doc_entry')}"
    subtitle = _safe_text(item.get("card_code"))
    events = []
    if _safe_text(item.get("doc_date")):
        events.append(
            {
                "timestamp": _safe_text(item.get("doc_date")),
                "system": "SAP",
                "title": title,
                "detail": f"Document date | {subtitle}",
                "confidence": "confirmed",
            }
        )
    if _safe_text(item.get("create_date")) and _safe_text(item.get("create_date")) != _safe_text(item.get("doc_date")):
        events.append(
            {
                "timestamp": _safe_text(item.get("create_date")),
                "system": "SAP",
                "title": f"{title} created",
                "detail": f"Status {_status_label(item)}",
                "confidence": "confirmed",
            }
        )
    if _safe_text(item.get("update_date")) and _safe_text(item.get("update_date")) not in {
        _safe_text(item.get("doc_date")),
        _safe_text(item.get("create_date")),
    }:
        events.append(
            {
                "timestamp": _safe_text(item.get("update_date")),
                "system": "SAP",
                "title": f"{title} updated",
                "detail": f"External ref {_safe_text(item.get('external_ref'), '(empty)')}",
                "confidence": "confirmed",
            }
        )
    return events


def build_process_bundle(
    root_document: dict[str, Any],
    related_documents: list[dict[str, Any]],
    business_partner: dict[str, Any] | None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    all_documents: list[dict[str, Any]] = [root_document]
    seen_keys = {_doc_key(root_document)}
    for item in related_documents:
        key = _doc_key(item)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        all_documents.append(item)

    edges, edge_warnings = _build_edges(all_documents)
    root_key = _doc_key(root_document)
    upstream, downstream = _walk_related(root_key, edges)

    nodes: list[dict[str, Any]] = []
    for item in all_documents:
        key = _doc_key(item)
        relation_label = "Root"
        if key in upstream:
            relation_label = "Upstream"
        elif key in downstream:
            relation_label = "Downstream"
        elif key != root_key:
            relation_label = "Related"

        nodes.append(
            {
                "key": key,
                "kind": item["kind"],
                "label": item["label"],
                "title": f"{item['label']} #{item.get('doc_num') or item.get('doc_entry')}",
                "doc_entry": int(item.get("doc_entry") or 0),
                "doc_num": int(item.get("doc_num") or 0),
                "card_code": _safe_text(item.get("card_code")),
                "card_name": _safe_text(item.get("card_name")),
                "external_ref": _safe_text(item.get("external_ref")),
                "doc_date": _safe_text(item.get("doc_date")),
                "status_label": _status_label(item),
                "status_kind": _status_kind(item),
                "relation_label": relation_label,
                "amount_text": f"{item.get('doc_total', 0.0):.2f} {_safe_text(item.get('doc_currency'))}".strip(),
            }
        )

    nodes.sort(
        key=lambda item: (
            0 if item["relation_label"] == "Root" else 1,
            item.get("doc_date") or "",
            item.get("doc_num") or 0,
        )
    )

    timeline = []
    for item in all_documents:
        timeline.extend(_timeline_for_document(item))
    timeline.sort(key=lambda item: (item.get("timestamp") or "", item.get("title") or ""))
    timeline.append(
        {
            "timestamp": "",
            "system": "BPM",
            "title": "BPM deferred",
            "detail": "BPM-side tracing will be added after deployment on the BPM server.",
            "confidence": "planned",
        }
    )

    risk_list: list[dict[str, Any]] = []
    if not related_documents:
        risk_list.append(
            {
                "level": "info",
                "title": "未找到更多 SAP 单据 / No additional SAP documents found",
                "detail": "当前追溯仅包含根 SAP 单据。 / Current trace only contains the root SAP document.",
            }
        )

    canceled_docs = [item for item in all_documents if _status_label(item) == "Canceled"]
    for item in canceled_docs:
        risk_list.append(
            {
                "level": "warn",
                "title": f"链路中存在已取消单据 / Canceled document in chain: {item['label']}",
                "detail": f"DocEntry {item.get('doc_entry')} | DocNum {item.get('doc_num')}",
            }
        )

    if root_document["kind"] == "draft":
        posted_docs = [item for item in all_documents if item["kind"] != "draft"]
        if not posted_docs:
            risk_list.append(
                {
                    "level": "warn",
                    "title": "草稿没有对应正式下游单据 / Draft has no posted follow-up document",
                    "detail": "请检查是否过账失败，或流程仍在处理中。 / Check whether posting failed or the process is still pending.",
                }
            )

    ext_ref = _safe_text(root_document.get("external_ref"))
    if ext_ref:
        same_ref = [item for item in all_documents if _safe_text(item.get("external_ref")) == ext_ref]
        if len(same_ref) > 1 and not edges:
            risk_list.append(
                {
                    "level": "warn",
                    "title": "共享外部参考号但无明确基单链路 / Shared external reference without explicit base link",
                    "detail": f"External ref {ext_ref} appears on multiple documents, but no base-link chain was built.",
                }
            )

    for warning in edge_warnings + list(warnings or []):
        risk_list.append({"level": "warn", "title": "追溯警告 / Trace warning", "detail": warning})

    actions = [
        {
            "title": "在 SAP B1 中打开根单据 / Open the root SAP document in SAP B1",
            "detail": f"Use DocEntry {root_document.get('doc_entry')} / DocNum {root_document.get('doc_num')} to verify the final business state.",
        },
        {
            "title": "核对业务伙伴与外部参考号 / Validate business partner and external reference",
            "detail": f"CardCode {_safe_text(root_document.get('card_code'), '(empty)')} | External ref {_safe_text(root_document.get('external_ref'), '(empty)')}",
        },
        {
            "title": "必要时记录本地管理快照 / Record management snapshot locally if needed",
            "detail": "sap_auto may store audit notes, exception flags, and manual action plans, but not BPM runtime master data.",
        },
        {
            "title": "规划 BPM 侧补齐 / Plan BPM completion on the BPM server",
            "detail": "Current phase only provides SAP-side tracing and API output. / 当前阶段仅提供 SAP 侧追溯与 API 输出。",
        },
    ]

    root_summary = {
        "doc_type": root_document["label"],
        "doc_entry": int(root_document.get("doc_entry") or 0),
        "doc_num": int(root_document.get("doc_num") or 0),
        "card_code": _safe_text(root_document.get("card_code"), "(empty)"),
        "card_name": _safe_text(root_document.get("card_name"), "(empty)"),
        "external_ref": _safe_text(root_document.get("external_ref"), "(empty)"),
        "doc_date": _safe_text(root_document.get("doc_date"), "(empty)"),
        "status_label": _status_label(root_document),
        "status_kind": _status_kind(root_document),
        "total_text": f"{root_document.get('doc_total', 0.0):.2f} {_safe_text(root_document.get('doc_currency'))}".strip(),
        "bp_phone": _safe_text((business_partner or {}).get("phone"), "(empty)"),
        "bp_email": _safe_text((business_partner or {}).get("email"), "(empty)"),
    }

    return {
        "root": root_summary,
        "bpm_process_tree": {
            "status": "deferred",
            "message": "BPM integration is deferred. Deploy the project on the BPM server to complete BPM tracing.",
            "nodes": [],
        },
        "sap_document_chain": {
            "nodes": nodes,
            "edges": edges,
        },
        "events": timeline,
        "risk_list": risk_list,
        "management_actions": actions,
    }
