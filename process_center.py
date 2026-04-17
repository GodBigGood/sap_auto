# -*- coding: utf-8 -*-
from __future__ import annotations

from html import escape
import json
from typing import Any

from fastapi import APIRouter, Body, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from config import APP_PASSWORD, APP_TITLE
from process_service import (
    build_process_bundle,
    get_bpm_bridge_reset_plan,
    get_bpm_bridge_summary,
    get_process_capabilities,
    get_reset_plan,
    list_sap_open_flows,
    run_bpm_bridge_reset,
    run_reset_plan,
    search_process_candidates,
)
from sap_service_layer import (
    SERVICE_LAYER_ALLOWED_METHODS,
    execute_service_layer_request,
    summarize_service_layer_response,
)


router = APIRouter()


def _is_authorized(pwd: str) -> bool:
    return str(pwd or "").strip() == APP_PASSWORD


def _service_layer_gateway_meta() -> dict[str, Any]:
    return {
        "mode": "service-layer-http-gateway",
        "description": "sap_auto 登录 SAP Service Layer，并按每个 HTTP 请求转发一条命令。 / sap_auto logs in to SAP Service Layer and forwards one command per HTTP request.",
        "auth": {
            "query_param": "pwd",
            "required": True,
            "notes": [
                "网关调用必须在查询参数中提供密码。 / Gateway calls must provide the password in the query string.",
                "该网关禁用基于请求头的密码回退。 / Header-based password fallback is disabled for this gateway.",
                "只有已注册路由可访问，未配置 URL 会触发临时封锁。 / Only registered routes are reachable; unknown URLs trigger a temporary block.",
            ],
        },
        "methods": sorted(SERVICE_LAYER_ALLOWED_METHODS),
        "blocked_paths": ["/Login", "/Logout"],
        "endpoints": {
            "guide": "/sap/command",
            "json_command": "/sap/command",
            "http_proxy": "/sap/command/{service_path}",
        },
        "examples": [
            {
                "type": "http_proxy",
                "method": "GET",
                "url": "/sap/command/BusinessPartners('C0001')?$select=CardCode,CardName&pwd=******",
            },
            {
                "type": "http_proxy",
                "method": "PATCH",
                "url": "/sap/command/Orders(123)?pwd=******",
                "headers": {"B1S-ReplaceCollectionsOnPatch": "true"},
                "body": {"Comments": "Updated by BPM gateway"},
            },
            {
                "type": "json_command",
                "method": "POST",
                "url": "/sap/command?pwd=******",
                "payload": {
                    "method": "POST",
                    "path": "/QueryService_PostQuery",
                    "json": {
                        "QueryPath": "$crossjoin(Orders,BusinessPartners)",
                        "QueryOption": "$expand=Orders($select=DocEntry,DocNum)",
                    },
                },
            },
        ],
    }


def _render_sap_command_page(pwd: str) -> str:
    examples = _service_layer_gateway_meta()
    example_json = json.dumps(examples["examples"][-1]["payload"], ensure_ascii=False, indent=2)
    example_meta = json.dumps(examples, ensure_ascii=False, indent=2)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{APP_TITLE} - SAP Command Gateway</title>
  <style>
    body {{ margin:0; background:#f7f3ec; color:#171411; font:16px/1.6 "Segoe UI","Microsoft YaHei",sans-serif; }}
    .page {{ max-width:1080px; margin:0 auto; padding:32px 20px 48px; }}
    .hero,.panel {{ background:#fffdf8; border:1px solid #ddd1c3; border-radius:24px; padding:24px; box-shadow:0 12px 28px rgba(48,36,22,.06); }}
    .panel {{ margin-top:18px; }}
    .stack {{ display:grid; gap:12px; }}
    .chip {{ display:inline-block; padding:4px 10px; border-radius:999px; background:#efe4d5; margin:0 8px 8px 0; }}
    code {{ background:#efe4d5; padding:2px 6px; border-radius:6px; }}
    pre {{ margin:0; overflow-x:auto; background:#f7f1e7; border:1px solid #e5d8c7; border-radius:16px; padding:16px; font:13px/1.55 Consolas,"Courier New",monospace; }}
    a {{ color:#1f6a63; text-decoration:none; }}
  </style>
</head>
<body>
  <div class="page">
    <div class="hero">
      <h1>SAP Command Gateway / SAP 命令网关</h1>
      <p>将 <code>sap_auto</code> 作为 SAP Service Layer 的 HTTP 网关使用，BPM 不再需要按功能拆分固定桥接接口。 / Use <code>sap_auto</code> as an HTTP gateway to SAP Service Layer. BPM no longer needs a fixed per-function bridge for standard SAP reads and writes.</p>
      <p>认证方式：每个网关请求都必须包含 <code>?pwd=******</code>。 / Authentication: every gateway request must include <code>?pwd=******</code>.</p>
      <div class="stack">
        <div>
          <span class="chip">说明页 / Guide: <code>/sap/command?pwd=******</code></span>
          <span class="chip">JSON 命令 / JSON Command: <code>POST /sap/command</code></span>
          <span class="chip">HTTP 代理 / HTTP Proxy: <code>/sap/command/{{service_path}}</code></span>
        </div>
        <div>
          <span class="chip">允许方法 / Allowed Methods: {escape(", ".join(examples["methods"]))}</span>
          <span class="chip">禁止路径 / Blocked Paths: /Login, /Logout</span>
        </div>
      </div>
      <p style="margin-top:18px;"><a href="/?pwd={escape(pwd)}">返回首页 / Back Home</a> | <a href="/process?pwd={escape(pwd)}">流程中心 / Process Explorer</a></p>
    </div>
    <section class="panel">
      <h2>直接 HTTP 示例 / Direct HTTP Example</h2>
      <pre>{escape(examples["examples"][0]["method"] + " " + examples["examples"][0]["url"])}</pre>
    </section>
    <section class="panel">
      <h2>JSON 命令示例 / JSON Command Example</h2>
      <pre>{escape(example_json)}</pre>
    </section>
    <section class="panel">
      <h2>网关元数据 / Gateway Metadata</h2>
      <pre>{escape(example_meta)}</pre>
    </section>
  </div>
</body>
</html>"""


def _request_headers_for_service_layer(request: Request) -> dict[str, str]:
    blocked = {"x-sap-auto-pwd", "x-app-password"}
    return {
        key: value
        for key, value in request.headers.items()
        if key.lower() not in blocked
    }


def _request_query_params_without_pwd(request: Request) -> list[tuple[str, str]]:
    return [(key, value) for key, value in request.query_params.multi_items() if key != "pwd"]


def _render_unauthorized_page() -> str:
    return """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Unauthorized</title></head>
<body style="margin:0;background:#f5f1ea;color:#171411;font:16px/1.6 'Segoe UI','Microsoft YaHei',sans-serif;">
  <div style="max-width:760px;margin:72px auto;padding:24px;">
    <div style="background:#fffdf9;border:1px solid #d9cfc4;border-radius:20px;padding:28px;box-shadow:0 18px 40px rgba(45,33,20,.08);">
      <h1 style="margin:0 0 10px;">未授权访问 / Unauthorized</h1>
      <p>请通过带有 URL 密码的地址访问，例如：<code>/process?pwd=******</code></p>
      <p>Please open the page with the URL password, for example: <code>/process?pwd=******</code></p>
    </div>
  </div>
</body>
</html>"""


def _render_alerts(messages: list[str], tone: str) -> str:
    if not messages:
        return ""
    return "".join(f'<div class="alert {escape(tone)}">{escape(message)}</div>' for message in messages)


def _render_candidates(pwd: str, query: str, candidates: list[dict[str, Any]]) -> str:
    if not candidates:
        return '<div class="empty">未找到匹配的 SAP 单据 / No matching SAP documents were found.</div>'

    blocks: list[str] = []
    for item in candidates:
        href = f"/process?pwd={escape(pwd)}&q={escape(query)}&doc_kind={escape(item['kind'])}&doc_entry={item['doc_entry']}"
        blocks.append(
            f"""
            <a class="candidate" href="{href}">
              <div class="candidate-head">
                <strong>{escape(item['title'])}</strong>
                <span class="badge {escape(item['status_kind'])}">{escape(item['status_label'])}</span>
              </div>
              <div>{escape(item['label'])} | DocEntry {item['doc_entry']} | CardCode {escape(item['card_code'] or '(empty)')}</div>
              <div>{escape(item['card_name'] or '(empty)')} | 外部参考号 / External Ref {escape(item['external_ref'] or '(empty)')}</div>
              <div>{escape(item['doc_date'] or '(empty)')} | {escape(item['subtitle'] or '(empty)')}</div>
            </a>
            """
        )
    return "".join(blocks)


def _render_root_summary(root: dict[str, Any]) -> str:
    return f"""
    <section class="panel">
      <h2>根流程摘要 / Root Process Summary</h2>
      <div class="summary">
        <div><strong>{escape(str(root['doc_type']))}</strong><span>单据类型 / Document Type</span></div>
        <div><strong>{escape(str(root['doc_entry']))}</strong><span>内部编号 / DocEntry</span></div>
        <div><strong>{escape(str(root['doc_num']))}</strong><span>单据编号 / DocNum</span></div>
        <div><strong>{escape(root['card_code'])}</strong><span>客户编码 / CardCode</span></div>
        <div><strong>{escape(root['card_name'])}</strong><span>客户名称 / CardName</span></div>
        <div><strong>{escape(root['external_ref'])}</strong><span>外部参考号 / External Ref</span></div>
        <div><strong>{escape(root['doc_date'])}</strong><span>单据日期 / Document Date</span></div>
        <div><strong>{escape(root['total_text'])}</strong><span>金额 / Total</span></div>
        <div><strong>{escape(root['bp_phone'])}</strong><span>联系人电话 / BP Phone</span></div>
        <div><strong>{escape(root['bp_email'])}</strong><span>联系人邮箱 / BP Email</span></div>
      </div>
      <div style="margin-top:12px;"><span class="badge {escape(root['status_kind'])}">{escape(root['status_label'])}</span></div>
    </section>
    """


def _render_bpm_panel(bpm_tree: dict[str, Any]) -> str:
    return f"""
    <section class="panel">
      <h2>BPM 流程树 / BPM Process Tree</h2>
      <div class="empty">
        <strong>状态 / Status:</strong> {escape(str(bpm_tree.get('status') or 'deferred'))}<br>
        {escape(str(bpm_tree.get('message') or 'BPM tracing is not available in the current phase.'))}
      </div>
    </section>
    """


def _render_sap_chain(chain: dict[str, Any]) -> str:
    rows = []
    for item in chain.get("nodes") or []:
        rows.append(
            "<tr>"
            f"<td>{escape(item['relation_label'])}</td>"
            f"<td>{escape(item['label'])}</td>"
            f"<td>{escape(str(item['doc_entry']))}</td>"
            f"<td>{escape(str(item['doc_num']))}</td>"
            f"<td>{escape(item['card_code'] or '(empty)')}</td>"
            f"<td>{escape(item['external_ref'] or '(empty)')}</td>"
            f"<td>{escape(item['doc_date'] or '(empty)')}</td>"
            f"<td><span class=\"badge {escape(item['status_kind'])}\">{escape(item['status_label'])}</span></td>"
            "</tr>"
        )

    edge_rows = []
    for item in chain.get("edges") or []:
        edge_rows.append(
            "<tr>"
            f"<td>{escape(item['from'])}</td>"
            f"<td>{escape(item['to'])}</td>"
            f"<td>{escape(item['relation'])}</td>"
            "</tr>"
        )

    return f"""
    <section class="panel">
      <h2>SAP 单据链 / SAP Document Chain</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>关系 / Relation</th><th>类型 / Type</th><th>DocEntry</th><th>DocNum</th><th>CardCode</th><th>外部参考号 / External Ref</th><th>日期 / Date</th><th>状态 / Status</th></tr></thead>
          <tbody>{''.join(rows) or '<tr><td colspan="8">暂无 SAP 单据 / No SAP documents.</td></tr>'}</tbody>
        </table>
      </div>
      <div class="subpanel">
        <h3>识别到的链路 / Detected Links</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>起点 / From</th><th>终点 / To</th><th>关系 / Relation</th></tr></thead>
            <tbody>{''.join(edge_rows) or '<tr><td colspan="3">未找到明确的基单链路 / No explicit base-link edges were found.</td></tr>'}</tbody>
          </table>
        </div>
      </div>
    </section>
    """


def _render_timeline(events: list[dict[str, Any]]) -> str:
    rows = []
    for item in events:
        rows.append(
            "<tr>"
            f"<td>{escape(str(item.get('timestamp') or '-'))}</td>"
            f"<td>{escape(str(item.get('system') or '-'))}</td>"
            f"<td>{escape(str(item.get('title') or '-'))}</td>"
            f"<td>{escape(str(item.get('detail') or '-'))}</td>"
            f"<td>{escape(str(item.get('confidence') or '-'))}</td>"
            "</tr>"
        )
    return f"""
    <section class="panel">
      <h2>统一时间线 / Unified Timeline</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>时间 / Timestamp</th><th>系统 / System</th><th>事件 / Event</th><th>详情 / Detail</th><th>置信度 / Confidence</th></tr></thead>
          <tbody>{''.join(rows) or '<tr><td colspan="5">暂无事件 / No events.</td></tr>'}</tbody>
        </table>
      </div>
    </section>
    """


def _render_risks(items: list[dict[str, Any]]) -> str:
    if not items:
        return """
        <section class="panel">
          <h2>风险清单 / Risk List</h2>
          <div class="empty">未检测到风险 / No risks were detected.</div>
        </section>
        """
    blocks = []
    for item in items:
        blocks.append(
            f"""
            <div class="risk risk-{escape(str(item.get('level') or 'info'))}">
              <strong>{escape(str(item.get('title') or 'Risk'))}</strong>
              <div>{escape(str(item.get('detail') or ''))}</div>
            </div>
            """
        )
    return f"""
    <section class="panel">
      <h2>风险清单 / Risk List</h2>
      <div class="stack">{''.join(blocks)}</div>
    </section>
    """


def _render_actions(items: list[dict[str, Any]]) -> str:
    blocks = []
    for item in items:
        blocks.append(
            f"""
            <div class="action">
              <strong>{escape(str(item.get('title') or 'Action'))}</strong>
              <div>{escape(str(item.get('detail') or ''))}</div>
            </div>
            """
        )
    return f"""
    <section class="panel">
      <h2>管理动作 / Management Actions</h2>
      <div class="stack">{''.join(blocks) or '<div class="empty">暂无管理动作 / No management actions.</div>'}</div>
    </section>
    """


def _render_lookup_summary(summary: dict[str, Any]) -> str:
    payload = escape(json.dumps(summary, ensure_ascii=False, indent=2))
    return f"""
    <section class="panel">
      <h2>查询摘要 / Lookup Summary</h2>
      <pre>{payload}</pre>
    </section>
    """


def _render_reset_page(
    pwd: str,
    doc_kind: str,
    doc_entry: int,
    target: str,
    plan: dict[str, Any] | None,
    info_messages: list[str],
    error_messages: list[str],
) -> str:
    target_options = "".join(
        [
            f"<option value='sales_order' {'selected' if target == 'sales_order' else ''}>重启销售订单 / Restart Sales Order</option>",
            f"<option value='delivery' {'selected' if target == 'delivery' else ''}>重启发货单 / Restart Delivery</option>",
            f"<option value='invoice' {'selected' if target == 'invoice' else ''}>重启应收发票 / Restart A/R Invoice</option>",
            f"<option value='incoming_payment' {'selected' if target == 'incoming_payment' else ''}>重启收款 / Restart Incoming Payment</option>",
        ]
    )

    summary_html = ""
    if plan:
        summary = plan.get("summary") or {}
        root = summary.get("root") or {}
        docs = summary.get("documents") or []
        pays = summary.get("payments") or []
        blockers = plan.get("manual_blockers") or []
        actions = plan.get("actions") or []
        notes = "".join(f"<li>{escape(str(item))}</li>" for item in plan.get("notes") or [])
        blocker_html = "".join(
            f"<li>[{escape(str(item.get('severity') or 'warn'))}] {escape(str(item.get('title') or 'Blocker'))}: {escape(str(item.get('detail') or ''))}</li>"
            for item in blockers
        )
        action_rows = "".join(
            "<tr>"
            f"<td>{escape(str(item.get('sequence') or ''))}</td>"
            f"<td>{escape(str(item.get('label') or ''))}</td>"
            f"<td>{escape(str(item.get('doc_kind') or ''))}</td>"
            f"<td>{escape(str(item.get('doc_num') or item.get('doc_entry') or ''))}</td>"
            f"<td>{escape(str(item.get('operation') or ''))}</td>"
            "</tr>"
            for item in actions
        )
        doc_rows = "".join(
            "<tr>"
            f"<td>{escape(str(item.get('kind') or ''))}</td>"
            f"<td>{escape(str(item.get('doc_num') or item.get('doc_entry') or ''))}</td>"
            f"<td>{escape(str(item.get('status_label') or ''))}</td>"
            f"<td>{escape(str(item.get('doc_date') or ''))}</td>"
            "</tr>"
            for item in docs
        )
        payment_rows = "".join(
            "<tr>"
            f"<td>{escape(str(item.get('doc_num') or item.get('doc_entry') or ''))}</td>"
            f"<td>{escape(str(item.get('status_label') or ''))}</td>"
            f"<td>{escape(', '.join(str(x) for x in (item.get('matched_documents') or [])))}</td>"
            "</tr>"
            for item in pays
        )

        summary_html = f"""
        <section class="panel">
          <h2>重置摘要 / Reset Summary</h2>
          <div class="summary">
            <div><strong>{escape(str(root.get('label') or doc_kind))}</strong><span>根类型 / Root Type</span></div>
            <div><strong>{escape(str(root.get('doc_entry') or doc_entry))}</strong><span>内部编号 / DocEntry</span></div>
            <div><strong>{escape(str(root.get('doc_num') or '-'))}</strong><span>单据编号 / DocNum</span></div>
            <div><strong>{escape(str((summary.get('target') or {}).get('label') or target))}</strong><span>目标 / Target</span></div>
            <div><strong>{escape(str(len(actions)))}</strong><span>自动动作 / Auto Actions</span></div>
            <div><strong>{escape(str(len(blockers)))}</strong><span>人工阻塞项 / Manual Blockers</span></div>
          </div>
        </section>
        <section class="panel">
          <h2>关联单据 / Connected Documents</h2>
          <div class="table-wrap">
            <table>
              <thead><tr><th>类型 / Kind</th><th>DocNum</th><th>状态 / Status</th><th>日期 / Date</th></tr></thead>
              <tbody>{doc_rows or '<tr><td colspan="4">暂无单据 / No documents.</td></tr>'}</tbody>
            </table>
          </div>
        </section>
        <section class="panel">
          <h2>匹配到的收款 / Matched Incoming Payments</h2>
          <div class="table-wrap">
            <table>
              <thead><tr><th>收款 / Payment</th><th>状态 / Status</th><th>匹配单据 / Matched Docs</th></tr></thead>
              <tbody>{payment_rows or '<tr><td colspan="3">未匹配到收款 / No incoming payments matched.</td></tr>'}</tbody>
            </table>
          </div>
        </section>
        <section class="panel">
          <h2>计划动作 / Planned Actions</h2>
          <div class="table-wrap">
            <table>
              <thead><tr><th>顺序 / Seq</th><th>动作 / Action</th><th>类型 / Kind</th><th>单据 / Doc</th><th>操作 / Operation</th></tr></thead>
              <tbody>{action_rows or '<tr><td colspan="5">暂无自动动作 / No automatic actions.</td></tr>'}</tbody>
            </table>
          </div>
        </section>
        <section class="panel">
          <h2>人工阻塞项 / Manual Blockers</h2>
          <ul>{blocker_html or '<li>暂无阻塞项 / No blockers.</li>'}</ul>
        </section>
        <section class="panel">
          <h2>执行说明 / Execution</h2>
          <p>执行前必须进入二次确认页，任何取消动作都不会在此页直接触发。 / Execution requires a second confirmation page before any cancel action can run.</p>
          <p>确认短语 / Confirm phrase: <code>{escape(str(plan.get('confirm_phrase') or ''))}</code></p>
          <p>允许执行 / Execution allowed: <strong>{escape(str(plan.get('execution_allowed')))}</strong></p>
          {
            f'<p><a href="/process/reset-confirm?pwd={escape(pwd)}&doc_kind={escape(doc_kind)}&doc_entry={doc_entry}&target={escape(target)}">打开确认页 / Open Confirmation Page</a></p>'
            if plan.get('execution_allowed')
            else '<p>阻塞项未解除前，确认执行不可用。 / Confirmation is disabled until blocking prerequisites are cleared.</p>'
          }
        </section>
        <section class="panel">
          <h2>规划说明 / Planner Notes</h2>
          <ul>{notes}</ul>
        </section>
        """

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{APP_TITLE} - Reset Planner</title>
  <style>
    body {{ margin:0; background:#f7f3ec; color:#171411; font:16px/1.6 "Segoe UI","Microsoft YaHei",sans-serif; }}
    .page {{ max-width:1180px; margin:0 auto; padding:32px 20px 48px; }}
    .hero,.panel {{ background:#fffdf8; border:1px solid #ddd1c3; border-radius:24px; padding:24px; box-shadow:0 12px 28px rgba(48,36,22,.06); }}
    .panel {{ margin-top:18px; }}
    .toolbar {{ display:flex; gap:12px; flex-wrap:wrap; margin-top:18px; align-items:center; }}
    .toolbar input,.toolbar select {{ border:1px solid #d9cdbf; border-radius:12px; padding:12px 14px; font:inherit; background:#fffdf8; }}
    .toolbar button {{ border:none; border-radius:12px; background:#1f6a63; color:#fff; padding:12px 18px; font:inherit; cursor:pointer; }}
    .toolbar a {{ color:#1f6a63; text-decoration:none; padding:12px 4px; }}
    .alert {{ border-radius:14px; padding:12px 14px; margin-top:12px; }}
    .alert.info {{ background:#eef6f5; border:1px solid #bad9d4; color:#1d5b55; }}
    .alert.error {{ background:#fff1ef; border:1px solid #f0c7c0; color:#963d35; }}
    .summary {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:12px; }}
    .summary div {{ background:#f7f1e7; border:1px solid #e5d8c7; border-radius:16px; padding:12px; }}
    .summary strong {{ display:block; font-size:18px; }}
    .summary span {{ color:#6a6054; font-size:13px; }}
    .table-wrap {{ overflow-x:auto; }}
    table {{ width:100%; border-collapse:collapse; }}
    th,td {{ text-align:left; padding:10px 8px; border-bottom:1px solid #eadfce; vertical-align:top; }}
    code {{ background:#efe4d5; padding:2px 6px; border-radius:6px; }}
  </style>
</head>
<body>
  <div class="page">
    <div class="hero">
      <h1>工作流重置规划 / Workflow Reset Planner</h1>
      <p>在执行任何 SAP 侧回撤前，先生成重置/撤销计划。 / Generate a reset/cancel plan before executing any SAP-side rollback.</p>
      <form class="toolbar" method="get" action="/process/reset">
        <input type="hidden" name="pwd" value="{escape(pwd)}">
        <label>单据类型 / Doc Kind
          <input type="text" name="doc_kind" value="{escape(doc_kind)}" placeholder="invoice / delivery / order">
        </label>
        <label>DocEntry / 内部编号
          <input type="number" name="doc_entry" value="{doc_entry}">
        </label>
        <label>目标步骤 / Target
          <select name="target">{target_options}</select>
        </label>
        <button type="submit">生成计划 / Build Plan</button>
        <a href="/process?pwd={escape(pwd)}&doc_kind={escape(doc_kind)}&doc_entry={doc_entry}">返回追溯页 / Back To Process</a>
        <a href="/?pwd={escape(pwd)}">返回首页 / Home</a>
      </form>
      {_render_alerts(info_messages, 'info')}
      {_render_alerts(error_messages, 'error')}
    </div>
    {summary_html}
  </div>
</body>
</html>"""


def _render_reset_confirm_page(
    pwd: str,
    doc_kind: str,
    doc_entry: int,
    target: str,
    plan: dict[str, Any] | None,
    info_messages: list[str],
    error_messages: list[str],
    executed_payload: dict[str, Any] | None = None,
) -> str:
    summary_html = ""
    if plan:
        summary = plan.get("summary") or {}
        root = summary.get("root") or {}
        target_label = (summary.get("target") or {}).get("label") or target
        blockers = plan.get("manual_blockers") or []
        actions = plan.get("actions") or []
        blocker_html = "".join(
            f"<li>[{escape(str(item.get('severity') or 'warn'))}] {escape(str(item.get('title') or 'Blocker'))}: {escape(str(item.get('detail') or ''))}</li>"
            for item in blockers
        )
        action_html = "".join(
            f"<li>{escape(str(item.get('sequence') or ''))}. {escape(str(item.get('label') or ''))} | {escape(str(item.get('doc_kind') or ''))} #{escape(str(item.get('doc_num') or item.get('doc_entry') or ''))}</li>"
            for item in actions
        )
        execution_section = ""
        if executed_payload is None:
            execution_section = f"""
            <section class="panel danger">
              <h2>二次确认 / Second Confirmation</h2>
              <p>这是最终确认关卡，提交后会立即调用 SAP 取消动作。 / This page is the final confirmation gate. Execution will call SAP cancellation actions immediately.</p>
              <form method="post" action="/process/reset-confirm" class="confirm-form">
                <input type="hidden" name="pwd" value="{escape(pwd)}">
                <input type="hidden" name="doc_kind" value="{escape(doc_kind)}">
                <input type="hidden" name="doc_entry" value="{doc_entry}">
                <input type="hidden" name="target" value="{escape(target)}">
                <label class="confirm-check"><input type="checkbox" name="acknowledged" value="yes"> 我已复核计划动作并确认继续。 / I reviewed the planned actions and want to continue.</label>
                <label>输入确认短语 / Type confirm phrase
                  <input type="text" name="confirm_phrase" placeholder="{escape(str(plan.get('confirm_phrase') or ''))}">
                </label>
                <button type="submit" {'disabled' if not plan.get('execution_allowed') else ''}>执行重置 / Execute Reset</button>
              </form>
            </section>
            """
        else:
            result_rows = "".join(
                "<tr>"
                f"<td>{escape(str(item.get('action', {}).get('sequence') or ''))}</td>"
                f"<td>{escape(str(item.get('action', {}).get('label') or ''))}</td>"
                f"<td>{escape(json.dumps(item.get('result') or {}, ensure_ascii=False)[:240])}</td>"
                "</tr>"
                for item in executed_payload.get("results") or []
            )
            execution_section = f"""
            <section class="panel">
              <h2>执行结果 / Execution Result</h2>
              <div class="summary">
                <div><strong>{escape(str(executed_payload.get('executed')))}</strong><span>已执行 / Executed</span></div>
                <div><strong>{escape(str(len(executed_payload.get('results') or [])))}</strong><span>执行动作数 / Applied Actions</span></div>
              </div>
              <div class="table-wrap" style="margin-top:12px;">
                <table>
                  <thead><tr><th>顺序 / Seq</th><th>动作 / Action</th><th>结果 / Result</th></tr></thead>
                  <tbody>{result_rows or '<tr><td colspan="3">暂无执行结果 / No execution result.</td></tr>'}</tbody>
                </table>
              </div>
            </section>
            """

        summary_html = f"""
        <section class="panel">
          <h2>确认范围 / Confirmation Scope</h2>
          <div class="summary">
            <div><strong>{escape(str(root.get('label') or doc_kind))}</strong><span>根类型 / Root Type</span></div>
            <div><strong>{escape(str(root.get('doc_entry') or doc_entry))}</strong><span>内部编号 / DocEntry</span></div>
            <div><strong>{escape(str(root.get('doc_num') or '-'))}</strong><span>单据编号 / DocNum</span></div>
            <div><strong>{escape(str(target_label))}</strong><span>重置目标 / Reset Target</span></div>
          </div>
        </section>
        <section class="panel">
          <h2>计划动作 / Planned Actions</h2>
          <ol>{action_html or '<li>暂无自动动作 / No automatic actions.</li>'}</ol>
        </section>
        <section class="panel">
          <h2>人工阻塞项 / Manual Blockers</h2>
          <ul>{blocker_html or '<li>暂无阻塞项 / No blockers.</li>'}</ul>
        </section>
        {execution_section}
        """

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{APP_TITLE} - Reset Confirmation</title>
  <style>
    body {{ margin:0; background:#f7f3ec; color:#171411; font:16px/1.6 "Segoe UI","Microsoft YaHei",sans-serif; }}
    .page {{ max-width:980px; margin:0 auto; padding:32px 20px 48px; }}
    .hero,.panel {{ background:#fffdf8; border:1px solid #ddd1c3; border-radius:24px; padding:24px; box-shadow:0 12px 28px rgba(48,36,22,.06); }}
    .panel {{ margin-top:18px; }}
    .danger {{ border-color:#e1b4ae; background:#fff8f6; }}
    .toolbar {{ display:flex; gap:12px; flex-wrap:wrap; margin-top:18px; align-items:center; }}
    .toolbar a {{ color:#1f6a63; text-decoration:none; padding:8px 4px; }}
    .alert {{ border-radius:14px; padding:12px 14px; margin-top:12px; }}
    .alert.info {{ background:#eef6f5; border:1px solid #bad9d4; color:#1d5b55; }}
    .alert.error {{ background:#fff1ef; border:1px solid #f0c7c0; color:#963d35; }}
    .summary {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:12px; }}
    .summary div {{ background:#f7f1e7; border:1px solid #e5d8c7; border-radius:16px; padding:12px; }}
    .summary strong {{ display:block; font-size:18px; }}
    .summary span {{ color:#6a6054; font-size:13px; }}
    .confirm-form {{ display:grid; gap:12px; }}
    .confirm-form input[type='text'] {{ width:100%; box-sizing:border-box; border:1px solid #d9cdbf; border-radius:12px; padding:12px 14px; font:inherit; background:#fffdf8; }}
    .confirm-form button {{ width:max-content; border:none; border-radius:12px; background:#8a2f28; color:#fff; padding:12px 18px; font:inherit; cursor:pointer; }}
    .confirm-form button:disabled {{ opacity:.45; cursor:not-allowed; }}
    .confirm-check {{ display:flex; gap:10px; align-items:flex-start; }}
    .table-wrap {{ overflow-x:auto; }}
    table {{ width:100%; border-collapse:collapse; }}
    th,td {{ text-align:left; padding:10px 8px; border-bottom:1px solid #eadfce; vertical-align:top; }}
    code {{ background:#efe4d5; padding:2px 6px; border-radius:6px; }}
  </style>
</head>
<body>
  <div class="page">
    <div class="hero">
      <h1>二次确认 / Reset Confirmation</h1>
      <p>此页用于防止误触撤销，执行前请再次复核计划。 / This page prevents accidental cancellation. Review the plan one more time before execution.</p>
      <div class="toolbar">
        <a href="/process/reset?pwd={escape(pwd)}&doc_kind={escape(doc_kind)}&doc_entry={doc_entry}&target={escape(target)}">返回规划页 / Back To Planner</a>
        <a href="/process?pwd={escape(pwd)}&doc_kind={escape(doc_kind)}&doc_entry={doc_entry}">返回追溯页 / Back To Process</a>
        <a href="/?pwd={escape(pwd)}">返回首页 / Home</a>
      </div>
      {_render_alerts(info_messages, 'info')}
      {_render_alerts(error_messages, 'error')}
    </div>
    {summary_html}
  </div>
</body>
</html>"""


def _render_sap_list_page(
    pwd: str,
    doc_kind: str,
    limit: int,
    payload: dict[str, Any],
    info_messages: list[str],
    error_messages: list[str],
) -> str:
    counts = payload.get("counts_by_kind") or {}
    count_blocks = "".join(
        f'<div><strong>{escape(str(value))}</strong><span>{escape(str(key))}</span></div>'
        for key, value in counts.items()
    )

    item_blocks: list[str] = []
    for item in payload.get("items") or []:
        root = item["root"]
        related_blocks = []
        for related in item.get("related_forms") or []:
            href = f"/process?pwd={escape(pwd)}&doc_kind={escape(related['kind'])}&doc_entry={related['doc_entry']}"
            related_blocks.append(
                f"""
                <a class="mini-link" href="{href}">
                  <strong>{escape(related['label'])} #{escape(str(related['doc_num'] or related['doc_entry']))}</strong>
                  <span>{escape(related['doc_date'] or '(no date)')} | {escape(related['status_label'])}</span>
                </a>
                """
            )

        warning_html = "".join(f"<li>{escape(message)}</li>" for message in item.get("warnings") or [])
        root_href = f"/process?pwd={escape(pwd)}&doc_kind={escape(root['kind'])}&doc_entry={root['doc_entry']}"
        item_blocks.append(
            f"""
            <section class="panel">
              <div class="candidate-head">
                <div>
                  <h2 style="margin:0;">{escape(root['label'])} #{escape(str(root['doc_num'] or root['doc_entry']))}</h2>
                  <div class="muted-line">DocEntry {escape(str(root['doc_entry']))} | CardCode {escape(root['card_code'] or '(empty)')} | {escape(root['card_name'] or '(empty)')}</div>
                  <div class="muted-line">外部参考号 / External Ref {escape(root['external_ref'] or '(empty)')} | 日期 / Date {escape(root['doc_date'] or '(empty)')} | 金额 / Amount {escape(root['amount_text'] or '(empty)')}</div>
                </div>
                <span class="badge {escape(root['status_kind'])}">{escape(root['status_label'])}</span>
              </div>
              <div class="toolbar small-toolbar">
                <a href="{root_href}">打开完整追溯 / Open Full Trace</a>
              </div>
              <div class="summary mini-summary" style="margin-top:12px;">
                <div><strong>{escape(str(item.get('related_open_count') or 0))}</strong><span>未完结关联 / Open Related</span></div>
                <div><strong>{escape(str(item.get('related_total_count') or 0))}</strong><span>关联总数 / Total Related</span></div>
                <div><strong>{escape(root['kind'])}</strong><span>根类型 / Root Kind</span></div>
                <div><strong>{escape(root['update_date'] or '(empty)')}</strong><span>最近更新 / Last Update</span></div>
              </div>
              <div class="subpanel">
                <h3>相关表单 / Related Forms</h3>
                <div class="mini-grid">{''.join(related_blocks) or '<div class="empty">未找到相关表单 / No related forms found.</div>'}</div>
              </div>
              <div class="subpanel">
                <h3>提示 / Warnings</h3>
                <ul>{warning_html or '<li>暂无提示 / No warnings.</li>'}</ul>
              </div>
            </section>
            """
        )

    kind_options = "".join(
        [
            f"<option value='' {'selected' if not doc_kind else ''}>全部 / All</option>",
            f"<option value='draft' {'selected' if doc_kind == 'draft' else ''}>草稿 / Draft</option>",
            f"<option value='order' {'selected' if doc_kind == 'order' else ''}>订单 / Order</option>",
            f"<option value='delivery' {'selected' if doc_kind == 'delivery' else ''}>发货 / Delivery</option>",
            f"<option value='invoice' {'selected' if doc_kind == 'invoice' else ''}>发票 / Invoice</option>",
        ]
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{APP_TITLE} - SAP Open List</title>
  <style>
    body {{ margin:0; background:#f7f3ec; color:#171411; font:16px/1.6 "Segoe UI","Microsoft YaHei",sans-serif; }}
    .page {{ max-width:1180px; margin:0 auto; padding:32px 20px 48px; }}
    .hero,.panel {{ background:#fffdf8; border:1px solid #ddd1c3; border-radius:24px; padding:24px; box-shadow:0 12px 28px rgba(48,36,22,.06); }}
    .panel {{ margin-top:18px; }}
    .subpanel {{ margin-top:18px; padding-top:18px; border-top:1px solid #eadfce; }}
    .toolbar {{ display:flex; gap:12px; flex-wrap:wrap; margin-top:18px; align-items:center; }}
    .toolbar input,.toolbar select {{ border:1px solid #d9cdbf; border-radius:12px; padding:12px 14px; font:inherit; background:#fffdf8; }}
    .toolbar button {{ border:none; border-radius:12px; background:#1f6a63; color:#fff; padding:12px 18px; font:inherit; cursor:pointer; }}
    .toolbar a {{ color:#1f6a63; text-decoration:none; padding:12px 4px; }}
    .small-toolbar {{ margin-top:10px; }}
    .alert {{ border-radius:14px; padding:12px 14px; margin-top:12px; }}
    .alert.info {{ background:#eef6f5; border:1px solid #bad9d4; color:#1d5b55; }}
    .alert.error {{ background:#fff1ef; border:1px solid #f0c7c0; color:#963d35; }}
    .summary {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:12px; }}
    .summary div {{ background:#f7f1e7; border:1px solid #e5d8c7; border-radius:16px; padding:12px; }}
    .summary strong {{ display:block; font-size:18px; }}
    .summary span,.muted-line {{ color:#6a6054; font-size:13px; }}
    .mini-summary strong {{ font-size:16px; }}
    .mini-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:12px; }}
    .mini-link {{ display:block; text-decoration:none; color:inherit; background:#f8f2e8; border:1px solid #e4d8c9; border-radius:16px; padding:12px; }}
    .mini-link strong {{ display:block; }}
    .mini-link span {{ color:#6a6054; font-size:13px; }}
    .candidate-head {{ display:flex; justify-content:space-between; gap:12px; align-items:flex-start; }}
    .badge {{ display:inline-block; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:700; }}
    .badge.ok {{ background:#dff3e6; color:#25613d; }}
    .badge.warn {{ background:#fff1cf; color:#8a6300; }}
    .badge.info {{ background:#e5f0ff; color:#2857a4; }}
    .empty {{ background:#f8f2e8; border:1px dashed #d6c8b6; border-radius:16px; padding:18px; color:#6a6054; }}
  </style>
</head>
<body>
  <div class="page">
    <div class="hero">
      <h1>SAP 未完结流程清单 / SAP Open Process List</h1>
      <p>列出 SAP 中当前未完结单据，并展示它们已检测到的相关表单。 / This page lists current open SAP-side business flows and their related forms.</p>
      <form class="toolbar" method="get" action="/sap_list">
        <input type="hidden" name="pwd" value="{escape(pwd)}">
        <label>类型 / Kind
          <select name="doc_kind">{kind_options}</select>
        </label>
        <label>数量上限 / Limit
          <input type="number" name="limit" min="1" max="100" value="{limit}">
        </label>
        <button type="submit">刷新 / Refresh</button>
        <a href="/?pwd={escape(pwd)}">返回首页 / Home</a>
        <a href="/process?pwd={escape(pwd)}">流程中心 / Process Explorer</a>
      </form>
      {_render_alerts(info_messages, 'info')}
      {_render_alerts(error_messages, 'error')}
    </div>
    <section class="panel">
      <h2>概览 / Overview</h2>
      <div class="summary">
        <div><strong>{escape(str(payload.get('total') or 0))}</strong><span>未完结根单据 / Open Roots</span></div>
        <div><strong>{escape(str(payload.get('limit') or limit))}</strong><span>当前上限 / Current Limit</span></div>
        {count_blocks}
      </div>
    </section>
    {''.join(item_blocks) or '<section class="panel"><div class="empty">未找到未完结 SAP 流程 / No open SAP flows were found.</div></section>'}
  </div>
</body>
</html>"""


def _render_bundle(bundle: dict[str, Any]) -> str:
    return "".join(
        [
            _render_root_summary(bundle["root"]),
            _render_bpm_panel(bundle["bpm_process_tree"]),
            _render_sap_chain(bundle["sap_document_chain"]),
            _render_timeline(bundle.get("events") or []),
            _render_risks(bundle.get("risk_list") or []),
            _render_actions(bundle.get("management_actions") or []),
            _render_lookup_summary(bundle.get("lookup_summary") or {}),
        ]
    )


def _render_page(
    pwd: str,
    query: str,
    candidates: list[dict[str, Any]],
    bundle: dict[str, Any] | None,
    info_messages: list[str],
    error_messages: list[str],
) -> str:
    intro = """
    <section class="panel">
      <h2>当前阶段 / Current Phase</h2>
      <p>当前页面运行在目标服务器上的 <code>sap_auto</code>，既支持 SAP 单据追溯，也向当前服务器上的 <code>bpm_auto</code> 暴露远程桥接 API。 / This page now runs on the target-server <code>sap_auto</code> and exposes remote bridge APIs for <code>bpm_auto</code>.</p>
      <p>BPM 主控入口位于当前服务器的 <code>bpm_auto</code>，这里主要负责提供 SAP 侧解析、reset plan 和执行能力。 / BPM remains the primary entry point in <code>bpm_auto</code>; this page focuses on SAP-side tracing, reset planning and execution.</p>
      <p>当前支持查询：<code>DocEntry</code>、<code>DocNum</code>、<code>CardCode</code>、<code>External Reference</code>，以及 <code>CardName</code> / <code>Comments</code> 关键字。 / Current query inputs: <code>DocEntry</code>, <code>DocNum</code>, <code>CardCode</code>, <code>External Reference</code>, and keyword search on <code>CardName</code> / <code>Comments</code>.</p>
    </section>
    """
    candidates_html = ""
    if query:
        candidates_html = "<section class='panel'><h2>搜索结果 / Search Matches</h2>" + _render_candidates(pwd, query, candidates) + "</section>"
    bundle_html = _render_bundle(bundle) if bundle else ""
    reset_link = ""
    if bundle and (bundle.get("lookup_summary") or {}).get("query_basis"):
        basis = bundle["lookup_summary"]["query_basis"]
        reset_link = (
            f'<a href="/process/reset?pwd={escape(pwd)}&doc_kind={escape(str(basis.get("doc_kind") or ""))}&doc_entry={escape(str(basis.get("doc_entry") or ""))}&target=invoice">'
            "重置规划 / Reset Planner</a>"
        )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{APP_TITLE} - Process Explorer</title>
  <style>
    body {{ margin:0; background:#f7f3ec; color:#171411; font:16px/1.6 "Segoe UI","Microsoft YaHei",sans-serif; }}
    .page {{ max-width:1180px; margin:0 auto; padding:32px 20px 48px; }}
    .hero,.panel {{ background:#fffdf8; border:1px solid #ddd1c3; border-radius:24px; padding:24px; box-shadow:0 12px 28px rgba(48,36,22,.06); }}
    .panel {{ margin-top:18px; }}
    .subpanel {{ margin-top:18px; padding-top:18px; border-top:1px solid #eadfce; }}
    .toolbar {{ display:flex; gap:12px; flex-wrap:wrap; margin-top:18px; }}
    .toolbar input {{ flex:1 1 420px; border:1px solid #d9cdbf; border-radius:12px; padding:12px 14px; font:inherit; }}
    .toolbar button {{ border:none; border-radius:12px; background:#1f6a63; color:#fff; padding:12px 18px; font:inherit; cursor:pointer; }}
    .toolbar a {{ color:#1f6a63; text-decoration:none; padding:12px 4px; }}
    .alert {{ border-radius:14px; padding:12px 14px; margin-top:12px; }}
    .alert.info {{ background:#eef6f5; border:1px solid #bad9d4; color:#1d5b55; }}
    .alert.error {{ background:#fff1ef; border:1px solid #f0c7c0; color:#963d35; }}
    .candidate,.risk,.action {{ display:block; background:#f8f2e8; border:1px solid #e4d8c9; border-radius:16px; padding:14px; color:inherit; }}
    .candidate {{ margin-top:12px; text-decoration:none; }}
    .candidate-head {{ display:flex; justify-content:space-between; gap:12px; align-items:flex-start; }}
    .summary {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:12px; }}
    .summary div {{ background:#f7f1e7; border:1px solid #e5d8c7; border-radius:16px; padding:12px; }}
    .summary strong {{ display:block; font-size:18px; }}
    .summary span {{ color:#6a6054; font-size:13px; }}
    .badge {{ display:inline-block; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:700; }}
    .badge.ok {{ background:#dff3e6; color:#25613d; }}
    .badge.warn {{ background:#fff1cf; color:#8a6300; }}
    .badge.info {{ background:#e5f0ff; color:#2857a4; }}
    .stack {{ display:grid; gap:12px; }}
    .risk-warn {{ background:#fff4de; }}
    .table-wrap {{ overflow-x:auto; }}
    table {{ width:100%; border-collapse:collapse; }}
    th,td {{ text-align:left; padding:10px 8px; border-bottom:1px solid #eadfce; vertical-align:top; }}
    pre {{ margin:0; overflow-x:auto; background:#f7f1e7; border:1px solid #e5d8c7; border-radius:16px; padding:16px; font:13px/1.55 Consolas,"Courier New",monospace; }}
    .empty {{ background:#f8f2e8; border:1px dashed #d6c8b6; border-radius:16px; padding:18px; color:#6a6054; }}
  </style>
</head>
<body>
  <div class="page">
    <div class="hero">
      <h1>流程中心 / Process Explorer</h1>
      <p>当前阶段以 SAP 为主，由 <code>sap_auto</code> 统一提供 SAP 侧追溯 API 与管理入口。 / In the current SAP-first phase, use <code>sap_auto</code> as the SAP-side trace API and management entrance.</p>
      <form class="toolbar" method="get" action="/process">
        <input type="hidden" name="pwd" value="{escape(pwd)}">
        <input type="text" name="q" value="{escape(query)}" placeholder="按 DocEntry / DocNum / CardCode / External Ref / 关键字查询">
        <button type="submit">搜索 / Search</button>
        <a href="/?pwd={escape(pwd)}">返回首页 / Home</a>
        {reset_link}
      </form>
      {_render_alerts(info_messages, 'info')}
      {_render_alerts(error_messages, 'error')}
    </div>
    {intro}
    {candidates_html}
    {bundle_html}
  </div>
</body>
</html>"""


@router.get("/process", response_class=HTMLResponse)
async def process_page(
    pwd: str = Query("", include_in_schema=False),
    q: str = Query("", include_in_schema=False),
    doc_kind: str = Query("", include_in_schema=False),
    doc_entry: int = Query(0, include_in_schema=False),
):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    query = (q or "").strip()
    info_messages: list[str] = []
    error_messages: list[str] = []
    candidates: list[dict[str, Any]] = []
    bundle: dict[str, Any] | None = None

    if query:
        try:
            payload = await search_process_candidates(query)
            candidates = payload["candidates"]
            info_messages.extend(payload.get("warnings") or [])
            if not doc_kind and not doc_entry and len(candidates) == 1:
                doc_kind = str(candidates[0]["kind"])
                doc_entry = int(candidates[0]["doc_entry"])
        except Exception as exc:
            error_messages.append(f"Search failed: {exc}")

    if doc_kind and doc_entry:
        try:
            bundle = await build_process_bundle(doc_kind, doc_entry)
        except Exception as exc:
            error_messages.append(f"Failed to load document detail: {exc}")

    return HTMLResponse(_render_page(pwd, query, candidates, bundle, info_messages, error_messages))


@router.get("/process/search")
async def process_search(
    pwd: str = Query("", include_in_schema=False),
    q: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    return JSONResponse(await search_process_candidates(q))


@router.get("/process/detail")
async def process_detail(
    pwd: str = Query("", include_in_schema=False),
    doc_kind: str = Query("", include_in_schema=False),
    doc_entry: int = Query(0, include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    if not doc_kind or doc_entry <= 0:
        return JSONResponse({"error": "doc_kind and doc_entry are required"}, status_code=400)
    return JSONResponse(await build_process_bundle(doc_kind, doc_entry))


@router.get("/process/capabilities")
async def process_capabilities(
    pwd: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    return JSONResponse(await get_process_capabilities())


@router.get("/process/bpm-link")
async def process_bpm_link(
    pwd: str = Query("", include_in_schema=False),
    record_id: int = Query(0, include_in_schema=False),
    business_key: str = Query("", include_in_schema=False),
    sn: str = Query("", include_in_schema=False),
    doc_entry: int = Query(0, include_in_schema=False),
    pay_doc_entry: int = Query(0, include_in_schema=False),
    customer_code: str = Query("", include_in_schema=False),
    customer_name: str = Query("", include_in_schema=False),
    sap_synced: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    return JSONResponse(
        await get_bpm_bridge_summary(
            record_id=record_id,
            business_key=business_key,
            sn=sn,
            doc_entry=doc_entry,
            pay_doc_entry=pay_doc_entry,
            customer_code=customer_code,
            customer_name=customer_name,
            sap_synced=sap_synced,
        )
    )


@router.get("/process/bpm-link/reset-plan")
async def process_bpm_link_reset_plan(
    pwd: str = Query("", include_in_schema=False),
    record_id: int = Query(0, include_in_schema=False),
    business_key: str = Query("", include_in_schema=False),
    sn: str = Query("", include_in_schema=False),
    doc_entry: int = Query(0, include_in_schema=False),
    pay_doc_entry: int = Query(0, include_in_schema=False),
    customer_code: str = Query("", include_in_schema=False),
    customer_name: str = Query("", include_in_schema=False),
    sap_synced: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    return JSONResponse(
        await get_bpm_bridge_reset_plan(
            record_id=record_id,
            business_key=business_key,
            sn=sn,
            doc_entry=doc_entry,
            pay_doc_entry=pay_doc_entry,
            customer_code=customer_code,
            customer_name=customer_name,
            sap_synced=sap_synced,
        )
    )


@router.post("/process/bpm-link/reset-execute")
async def process_bpm_link_reset_execute(
    pwd: str = Query("", include_in_schema=False),
    record_id: int = Query(0, include_in_schema=False),
    business_key: str = Query("", include_in_schema=False),
    sn: str = Query("", include_in_schema=False),
    doc_entry: int = Query(0, include_in_schema=False),
    pay_doc_entry: int = Query(0, include_in_schema=False),
    customer_code: str = Query("", include_in_schema=False),
    customer_name: str = Query("", include_in_schema=False),
    sap_synced: str = Query("", include_in_schema=False),
    confirm_phrase: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    try:
        return JSONResponse(
            await run_bpm_bridge_reset(
                confirm_phrase=confirm_phrase,
                record_id=record_id,
                business_key=business_key,
                sn=sn,
                doc_entry=doc_entry,
                pay_doc_entry=pay_doc_entry,
                customer_code=customer_code,
                customer_name=customer_name,
                sap_synced=sap_synced,
            )
        )
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@router.get("/process/reset", response_class=HTMLResponse)
async def process_reset_page(
    pwd: str = Query("", include_in_schema=False),
    doc_kind: str = Query("", include_in_schema=False),
    doc_entry: int = Query(0, include_in_schema=False),
    target: str = Query("invoice", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    info_messages: list[str] = []
    error_messages: list[str] = []
    plan: dict[str, Any] | None = None
    if doc_kind and doc_entry > 0:
        try:
            plan = await get_reset_plan(doc_kind=doc_kind, doc_entry=doc_entry, target=target)
        except Exception as exc:
            error_messages.append(f"Failed to build reset plan: {exc}")

    return HTMLResponse(_render_reset_page(pwd, doc_kind, doc_entry, target, plan, info_messages, error_messages))


@router.get("/process/reset-plan")
async def process_reset_plan(
    pwd: str = Query("", include_in_schema=False),
    doc_kind: str = Query("", include_in_schema=False),
    doc_entry: int = Query(0, include_in_schema=False),
    target: str = Query("invoice", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    if not doc_kind or doc_entry <= 0:
        return JSONResponse({"error": "doc_kind, doc_entry and target are required"}, status_code=400)
    return JSONResponse(await get_reset_plan(doc_kind=doc_kind, doc_entry=doc_entry, target=target))


@router.get("/process/reset-confirm", response_class=HTMLResponse)
async def process_reset_confirm_page(
    pwd: str = Query("", include_in_schema=False),
    doc_kind: str = Query("", include_in_schema=False),
    doc_entry: int = Query(0, include_in_schema=False),
    target: str = Query("invoice", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    info_messages: list[str] = []
    error_messages: list[str] = []
    plan: dict[str, Any] | None = None
    if doc_kind and doc_entry > 0:
        try:
            plan = await get_reset_plan(doc_kind=doc_kind, doc_entry=doc_entry, target=target)
        except Exception as exc:
            error_messages.append(f"Failed to load confirmation plan: {exc}")

    return HTMLResponse(_render_reset_confirm_page(pwd, doc_kind, doc_entry, target, plan, info_messages, error_messages))


@router.post("/process/reset-confirm", response_class=HTMLResponse)
async def process_reset_confirm_execute(
    pwd: str = Form(""),
    doc_kind: str = Form(""),
    doc_entry: int = Form(0),
    target: str = Form("invoice"),
    acknowledged: str = Form(""),
    confirm_phrase: str = Form(""),
):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    info_messages: list[str] = []
    error_messages: list[str] = []
    executed_payload: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None

    try:
        plan = await get_reset_plan(doc_kind=doc_kind, doc_entry=doc_entry, target=target)
        if (acknowledged or "").strip().lower() != "yes":
            raise ValueError("Second confirmation checkbox is required.")
        executed_payload = await run_reset_plan(
            doc_kind=doc_kind,
            doc_entry=doc_entry,
            target=target,
            confirm_phrase=confirm_phrase,
        )
        info_messages.append("Reset execution completed.")
    except Exception as exc:
        error_messages.append(f"Reset execution failed: {exc}")

    return HTMLResponse(
        _render_reset_confirm_page(
            pwd=pwd,
            doc_kind=doc_kind,
            doc_entry=doc_entry,
            target=target,
            plan=plan,
            info_messages=info_messages,
            error_messages=error_messages,
            executed_payload=executed_payload,
        )
    )


@router.post("/process/reset-execute")
async def process_reset_execute(
    pwd: str = Query("", include_in_schema=False),
    doc_kind: str = Query("", include_in_schema=False),
    doc_entry: int = Query(0, include_in_schema=False),
    target: str = Query("invoice", include_in_schema=False),
    confirm_phrase: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    if not doc_kind or doc_entry <= 0:
        return JSONResponse({"error": "doc_kind, doc_entry and target are required"}, status_code=400)
    try:
        return JSONResponse(
            await run_reset_plan(
                doc_kind=doc_kind,
                doc_entry=doc_entry,
                target=target,
                confirm_phrase=confirm_phrase,
            )
        )
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@router.get("/sap/command", response_class=HTMLResponse)
async def sap_command_guide(
    request: Request,
    pwd: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)
    return HTMLResponse(_render_sap_command_page(pwd))


@router.get("/sap/command/meta")
async def sap_command_meta(
    request: Request,
    pwd: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    return JSONResponse(_service_layer_gateway_meta())


@router.post("/sap/command")
async def sap_command_execute(
    request: Request,
    payload: dict[str, Any] = Body(...),
    pwd: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    method = str(payload.get("method") or "").strip().upper()
    path = str(payload.get("path") or "").strip()
    params = payload.get("params")
    forwarded_headers = payload.get("headers") if isinstance(payload.get("headers"), dict) else None
    json_body = payload.get("json", payload.get("body"))

    try:
        response = await execute_service_layer_request(
            method=method,
            path=path,
            params=params,
            json_body=json_body,
            headers=forwarded_headers,
        )
        summarized = summarize_service_layer_response(response)
        return JSONResponse(
            {
                "gateway": "sap_auto",
                "request": {
                    "method": method,
                    "path": path,
                    "params": params or {},
                },
                "response": summarized,
            },
            status_code=summarized["status_code"],
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"error": f"SAP command execution failed: {exc}"}, status_code=502)


@router.api_route("/sap/command/{service_path:path}", methods=sorted(SERVICE_LAYER_ALLOWED_METHODS))
async def sap_command_proxy(
    service_path: str,
    request: Request,
    pwd: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    try:
        response = await execute_service_layer_request(
            method=request.method,
            path=service_path,
            params=_request_query_params_without_pwd(request),
            content=await request.body(),
            headers=_request_headers_for_service_layer(request),
        )
        forwarded_headers = {
            key: value
            for key, value in response.headers.items()
            if key.lower() in {"content-type", "etag", "location", "preference-applied"}
        }
        return Response(
            content=response.content,
            status_code=response.status_code,
            headers=forwarded_headers,
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"error": f"SAP proxy request failed: {exc}"}, status_code=502)


@router.get("/sap_list", response_class=HTMLResponse)
async def sap_list_page(
    pwd: str = Query("", include_in_schema=False),
    doc_kind: str = Query("", include_in_schema=False),
    limit: int = Query(24, include_in_schema=False),
):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    info_messages: list[str] = []
    error_messages: list[str] = []
    payload: dict[str, Any] = {
        "total": 0,
        "limit": limit,
        "counts_by_kind": {"draft": 0, "order": 0, "delivery": 0, "invoice": 0},
        "items": [],
    }
    try:
        payload = await list_sap_open_flows(doc_kind=doc_kind, limit=limit)
        info_messages.extend(payload.get("warnings") or [])
    except Exception as exc:
        error_messages.append(f"Failed to load SAP open list: {exc}")

    return HTMLResponse(_render_sap_list_page(pwd, doc_kind, limit, payload, info_messages, error_messages))


@router.get("/sap_list/data")
async def sap_list_data(
    pwd: str = Query("", include_in_schema=False),
    doc_kind: str = Query("", include_in_schema=False),
    limit: int = Query(24, include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    return JSONResponse(await list_sap_open_flows(doc_kind=doc_kind, limit=limit))
