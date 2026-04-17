# -*- coding: utf-8 -*-
from __future__ import annotations

from datetime import datetime
from difflib import get_close_matches
from html import escape
import json
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from config import APP_PASSWORD, APP_TITLE, ARTIFACT_ROOT, DEFAULT_REGION
from customer_rules import (
    build_payload,
    build_update_payload,
    infer_defaults,
    merge_form_data,
    normalize_region,
    validate_form_data,
)
from logger import log, log_json
from sap_service_layer import (
    ServiceLayerError,
    card_code_exists,
    create_customer,
    find_exact_name_matches,
    get_customer,
    get_recent_customers_by_region,
    list_active_sales_persons,
    list_customer_groups,
    list_recent_customer_regions,
    update_customer,
)


router = APIRouter()
_PENDING_CREATES: dict[str, dict[str, Any]] = {}
_CUSTOMER_UPDATE_ARTIFACT_ROOT = ARTIFACT_ROOT.parent / "customer-update"


def _is_authorized(pwd: str) -> bool:
    return pwd == APP_PASSWORD


def _render_unauthorized_page() -> str:
    return """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Unauthorized</title>
  <style>
    body { margin: 0; background: #f5f1ea; color: #1b1714; font: 16px/1.6 "Segoe UI", "Microsoft YaHei", sans-serif; }
    .wrap { max-width: 760px; margin: 72px auto; padding: 24px; }
    .card { background: #fffdf9; border: 1px solid #d9cfc4; border-radius: 20px; padding: 28px; box-shadow: 0 18px 40px rgba(45, 33, 20, 0.08); }
    h1 { margin: 0 0 10px; font-size: 28px; }
    p { margin: 8px 0; color: #5e544a; }
    code { background: #f0e7db; padding: 2px 6px; border-radius: 6px; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <h1>未授权访问 / Unauthorized</h1>
      <p>请通过带有 URL 密码的地址访问，例如：<code>/customer?pwd=******</code></p>
      <p>Please open the page with the URL password, for example: <code>/customer?pwd=******</code></p>
    </div>
  </div>
</body>
</html>"""


def _write_json(path: Path, payload: Any):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _customer_update_artifact_dir(card_code: str) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return _CUSTOMER_UPDATE_ARTIFACT_ROOT / timestamp / card_code


def _blocked_payload_preview() -> dict[str, Any]:
    return {
        "_blocked": True,
        "message": "Resolve blocking validation issues before building the SAP BusinessPartners payload.",
    }


def _sales_person_token(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(value or "").strip().upper())


def _group_name_token(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(value or "").strip().upper())


def _build_group_maps(group_items: list[dict[str, Any]]) -> tuple[dict[str, int], dict[int, str]]:
    code_by_region: dict[str, int] = {}
    name_by_code: dict[int, str] = {}
    for item in group_items:
        code = int(item.get("code") or 0)
        name = str(item.get("name") or "").strip()
        if code <= 0 or not name:
            continue
        name_by_code[code] = name
        token = _group_name_token(name)
        if token:
            code_by_region[token] = code
    return code_by_region, name_by_code


def _group_label_for_code(raw_code: Any, group_name_by_code: dict[int, str]) -> str:
    text = str(raw_code or "").strip()
    if not text or not text.lstrip("-").isdigit():
        return text
    code = int(text)
    return group_name_by_code.get(code) or text


def _sales_person_name_from_code(raw_code: Any, sales_people: list[dict[str, Any]]) -> str:
    code_text = str(raw_code or "").strip()
    if not code_text or not code_text.lstrip("-").isdigit():
        return ""
    code = int(code_text)
    for item in sales_people:
        if int(item.get("code") or 0) == code:
            return str(item.get("name") or "").strip()
    return ""


def _sales_person_candidates(query: Any, sales_people: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    text = str(query or "").strip()
    if not text:
        return []
    token = _sales_person_token(text)
    if not token:
        return []

    exact = [item for item in sales_people if _sales_person_token(item.get("name")) == token]
    contains = [
        item
        for item in sales_people
        if item not in exact and token in _sales_person_token(item.get("name"))
    ]
    name_by_token = {_sales_person_token(item.get("name")): item for item in sales_people if _sales_person_token(item.get("name"))}
    close = [
        name_by_token[item]
        for item in get_close_matches(token, list(name_by_token.keys()), n=limit, cutoff=0.6)
        if name_by_token[item] not in exact and name_by_token[item] not in contains
    ]
    return (exact + contains + close)[:limit]


async def _resolve_sales_person_value(
    raw_value: Any,
    *,
    sales_people: list[dict[str, Any]] | None = None,
) -> tuple[str, str, list[str], list[str]]:
    text = str(raw_value or "").strip()
    if not text:
        return text, "", [], []

    if sales_people is None:
        sales_people = await list_active_sales_persons()
    if not sales_people:
        return text, "", [], ["无法加载 SAP 业务员清单 / Failed to load SAP sales employee list."]

    if text.lstrip("-").isdigit():
        matched_name = _sales_person_name_from_code(text, sales_people)
        if matched_name:
            return text, matched_name, [], []
        return text, "", [], [f"业务员编码 {text} 未在 SAP 中找到 / Sales employee code {text} was not found in SAP SalesPersons."]

    token = _sales_person_token(text)
    exact_matches = [item for item in sales_people if _sales_person_token(item.get("name")) == token]
    if len(exact_matches) == 1:
        matched = exact_matches[0]
        return str(matched["code"]), str(matched["name"]), [f"已将业务员 {text} 匹配为 {matched['name']} ({matched['code']}) / Resolved sales employee {text} to {matched['name']} ({matched['code']})."], []
    if len(exact_matches) > 1:
        choices = ", ".join(f"{item['name']}({item['code']})" for item in exact_matches)
        return text, "", [], [f"业务员名称 {text} 匹配到多个编码，请改填数字编码：{choices} / Sales employee name {text} matched multiple codes. Use the numeric code explicitly: {choices}."]

    suggestions = _sales_person_candidates(text, sales_people, limit=3)
    if suggestions:
        suggestion_text = ", ".join(f"{item['name']}({item['code']})" for item in suggestions)
        return text, "", [], [f"业务员 {text} 不是 SAP 有效名称，请改填编码或准确姓名。可选接近项：{suggestion_text} / {text} is not a valid SAP sales employee name. Use the code or exact SAP name. Close matches: {suggestion_text}."]

    sample_text = ", ".join(f"{item['name']}({item['code']})" for item in sales_people[:5])
    return text, "", [], [f"业务员 {text} 未在 SAP 销售员主数据中找到，请填写数字编码或准确姓名 / Sales employee {text} was not found in SAP SalesPersons. Use the numeric code or exact name. Available examples: {sample_text}."]


def _build_recent_table(recent_customers: list[dict[str, Any]], group_name_by_code: dict[int, str]) -> str:
    if not recent_customers:
        return "<div class=\"muted\">暂无数据 / No recent customers found.</div>"

    rows = []
    for item in recent_customers:
        group_code = item.get("GroupCode")
        group_label = _group_label_for_code(group_code, group_name_by_code)
        rows.append(
            "<tr>"
            f"<td>{escape(str(item.get('CardCode') or ''))}</td>"
            f"<td>{escape(str(item.get('CardName') or ''))}</td>"
            f"<td>{escape(str(group_label or group_code or ''))}</td>"
            f"<td>{escape(str(item.get('Currency') or ''))}</td>"
            f"<td>{escape(str(item.get('SalesPersonCode') or ''))}</td>"
            f"<td>{escape(str(item.get('CreateDate') or ''))}</td>"
            "</tr>"
        )

    return f"""
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>客户编号 / Customer Code</th>
            <th>客户名称 / Customer Name</th>
            <th>客户分组 / Group</th>
            <th>币种 / Currency</th>
            <th>业务员 / Sales</th>
            <th>创建日期 / Created</th>
          </tr>
        </thead>
        <tbody>{''.join(rows)}</tbody>
      </table>
    </div>
    """


def _build_region_options(selected_region: str, region_options: list[str]) -> str:
    normalized_selected = normalize_region(selected_region) or DEFAULT_REGION
    options = list(region_options)
    if normalized_selected not in options:
        options.insert(0, normalized_selected)
    return "".join(
        f'<option value="{escape(region)}"' + (' selected' if region == normalized_selected else '') + f">{escape(region)}</option>"
        for region in options
    )


def _build_sales_person_datalist(sales_person_options: list[dict[str, Any]]) -> str:
    seen_names: set[str] = set()
    option_html: list[str] = []
    for item in sales_person_options:
        name = str(item.get("name") or "").strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        label = f"{name} ({item.get('code')})"
        option_html.append(f'<option value="{escape(name)}">{escape(label)}</option>')
    return "".join(option_html)


def _render_alert(message: str, kind: str) -> str:
    if not message:
        return ""
    return f'<div class="alert {escape(kind)}">{escape(message)}</div>'


def _render_validation_block(validation: dict[str, Any] | None) -> str:
    if not validation:
        return ""

    error_items = "".join(f"<li>{escape(item)}</li>" for item in validation.get("errors", []))
    warning_items = "".join(f"<li>{escape(item)}</li>" for item in validation.get("warnings", []))
    duplicate_rows = "".join(
        f"<li>{escape(str(item.get('CardCode') or ''))} - {escape(str(item.get('CardName') or ''))}</li>"
        for item in validation.get("name_matches", [])
    )

    sections: list[str] = []
    if error_items:
        sections.append(f"<div class=\"check-block error\"><strong>阻断问题 / Blocking Issues</strong><ul>{error_items}</ul></div>")
    if warning_items:
        sections.append(f"<div class=\"check-block warn\"><strong>提示 / Warnings</strong><ul>{warning_items}</ul></div>")
    if duplicate_rows:
        sections.append(f"<div class=\"check-block warn\"><strong>同名客户 / Exact Name Matches</strong><ul>{duplicate_rows}</ul></div>")
    if not sections:
        sections.append("<div class=\"check-block ok\"><strong>通过 / Passed</strong><div>当前预检查未发现阻断问题。 No blocking issue was found.</div></div>")

    return f"""
    <section class="panel">
      <div class="panel-title">预检查结果 / Pre-check Result</div>
      {''.join(sections)}
    </section>
    """


def _render_confirmation_block(
    pwd: str,
    confirmation: dict[str, Any] | None,
    group_name_by_code: dict[int, str],
) -> str:
    if not confirmation:
        return ""

    payload_html = escape(json.dumps(confirmation["payload"], ensure_ascii=False, indent=2))
    summary = confirmation["summary"]
    group_text = str(summary.get("group_label") or _group_label_for_code(summary.get("group_code"), group_name_by_code) or "")
    disabled = " disabled" if summary.get("blocking") else ""
    button_text = "存在阻断问题，无法创建 / Creation blocked by validation" if summary.get("blocking") else "确认创建 / Confirm Create"

    return f"""
    <section class="panel">
      <div class="panel-title">确认创建 / Confirm Creation</div>
      <div class="summary-grid">
        <div><strong>{escape(summary['region'])}</strong><span>地区 / Region</span></div>
        <div><strong>{escape(summary['card_code'])}</strong><span>客户编号 / Customer Code</span></div>
        <div><strong>{escape(summary['card_name'])}</strong><span>客户名称 / Customer Name</span></div>
        <div><strong>{escape(group_text)}</strong><span>分组 / Group</span></div>
      </div>
      <div class="payload-title">最终 Payload / Final Payload</div>
      <pre>{payload_html}</pre>
      <form action="/customer/create" method="post">
        <input type="hidden" name="pwd" value="{escape(pwd)}">
        <input type="hidden" name="pending_id" value="{escape(confirmation['pending_id'])}">
        <div class="actions">
          <button type="submit"{disabled}>{button_text}</button>
        </div>
      </form>
    </section>
    """


def _render_result_block(result: dict[str, Any] | None) -> str:
    if not result:
        return ""

    response_html = escape(json.dumps(result.get("response") or {}, ensure_ascii=False, indent=2))
    return f"""
    <section class="panel">
      <div class="panel-title">执行结果 / Result</div>
      <div class="summary-grid">
        <div><strong>{escape(result['status'])}</strong><span>状态 / Status</span></div>
        <div><strong>{escape(result['card_code'])}</strong><span>客户编号 / Customer Code</span></div>
        <div><strong>{escape(result['artifact_dir'])}</strong><span>归档目录 / Artifact Folder</span></div>
      </div>
      <div class="payload-title">返回内容 / Response</div>
      <pre>{response_html}</pre>
    </section>
    """


def _render_page(
    pwd: str,
    form_data: dict[str, Any],
    recent_customers: list[dict[str, Any]],
    region_options: list[str],
    sales_person_options: list[dict[str, Any]],
    group_name_by_code: dict[int, str],
    message: str = "",
    message_kind: str = "info",
    validation: dict[str, Any] | None = None,
    confirmation: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
) -> str:
    value = lambda key: escape(str(form_data.get(key) or ""))
    alert_html = _render_alert(message, message_kind)
    validation_html = _render_validation_block(validation)
    confirmation_html = _render_confirmation_block(pwd, confirmation, group_name_by_code)
    result_html = _render_result_block(result)
    recent_html = _build_recent_table(recent_customers, group_name_by_code)
    region_options_html = _build_region_options(str(form_data.get("region") or ""), region_options)
    sales_person_datalist_html = _build_sales_person_datalist(sales_person_options)
    visible_group_label = _group_label_for_code(form_data.get("group_code"), group_name_by_code)
    visible_sales_person_name = str(form_data.get("sales_person_name") or _sales_person_name_from_code(form_data.get("sales_person_code"), sales_person_options) or "")
    sales_person_status = ""
    if str(form_data.get("sales_person_code") or "").strip():
        sales_person_status = f"已匹配编码 / Resolved Code: {escape(str(form_data.get('sales_person_code') or ''))}"

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{APP_TITLE}</title>
  <style>
    :root {{
      --bg: #f2eee7; --paper: #fffdf9; --ink: #171411; --muted: #6b6157; --line: #d8cec2;
      --accent: #1e6e62; --accent-soft: #dceee9; --warn: #b25b2a; --error: #ad2f2f;
      --shadow: 0 24px 50px rgba(32, 24, 14, 0.08);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      color: var(--ink);
      background:
        radial-gradient(circle at top right, rgba(52, 123, 108, 0.12), transparent 28%),
        linear-gradient(180deg, #f7f3ec 0%, var(--bg) 100%);
      font: 15px/1.6 "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    }}
    .page {{ max-width: 1320px; margin: 0 auto; padding: 32px 20px 48px; }}
    .hero, .panel {{ background: var(--paper); border: 1px solid var(--line); border-radius: 22px; box-shadow: var(--shadow); }}
    .hero {{ padding: 28px; margin-bottom: 20px; }}
    .panel {{ padding: 22px; margin-bottom: 20px; }}
    h1 {{ margin: 0 0 6px; font-size: 34px; letter-spacing: .02em; }}
    .sub {{ color: var(--muted); margin-bottom: 8px; }}
    .lead {{ color: var(--muted); max-width: 920px; }}
    .panel-title {{ font-size: 18px; font-weight: 700; margin-bottom: 12px; }}
    .summary-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 14px; margin-bottom: 16px; }}
    .summary-grid > div {{ background: #f5efe6; border: 1px solid #eadfd1; border-radius: 16px; padding: 14px; min-height: 88px; }}
    .summary-grid strong {{ display: block; font-size: 22px; margin-bottom: 6px; }}
    .summary-grid span {{ color: var(--muted); font-size: 13px; }}
    .grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px 18px; }}
    .field {{ display: flex; flex-direction: column; gap: 6px; }}
    .field label {{ font-weight: 600; }}
    .field input, .field textarea, .field select {{ width: 100%; border: 1px solid #d9cfc4; border-radius: 12px; padding: 11px 12px; font: inherit; background: #fffdfa; }}
    .field textarea {{ min-height: 88px; resize: vertical; }}
    .field.full {{ grid-column: 1 / -1; }}
    .field-note {{ font-size: 12px; color: var(--muted); min-height: 18px; }}
    .field-note.ok {{ color: #1f5b35; }}
    .field-note.warn {{ color: #8d4a1f; }}
    .field-note.error {{ color: #8f2e2e; }}
    .actions {{ display: flex; gap: 12px; margin-top: 18px; flex-wrap: wrap; }}
    button {{ border: 0; border-radius: 999px; padding: 12px 18px; font: inherit; font-weight: 700; cursor: pointer; color: #fff; background: linear-gradient(135deg, #1e6e62, #244c4b); }}
    button[disabled] {{ cursor: not-allowed; opacity: .6; }}
    .alert {{ border-radius: 16px; padding: 14px 16px; margin-bottom: 18px; font-weight: 600; }}
    .alert.info {{ background: #eaf2f6; color: #244a5d; border: 1px solid #cfe2ee; }}
    .alert.error {{ background: #f8e8e8; color: #7b2525; border: 1px solid #e9c0c0; }}
    .alert.success {{ background: #e8f5eb; color: #1b5a31; border: 1px solid #c6e3cf; }}
    .muted {{ color: var(--muted); }}
    details {{ margin-top: 18px; border: 1px solid #eadfd1; border-radius: 16px; background: #faf6f0; padding: 14px 16px; }}
    summary {{ cursor: pointer; font-weight: 700; }}
    .table-wrap {{ overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; }}
    th, td {{ padding: 10px 12px; border-bottom: 1px solid #eee3d7; text-align: left; vertical-align: top; }}
    th {{ color: var(--muted); font-size: 13px; font-weight: 700; }}
    pre {{ white-space: pre-wrap; word-break: break-word; border-radius: 16px; background: #151412; color: #f7f2ea; padding: 18px; overflow: auto; font: 13px/1.55 Consolas, "Courier New", monospace; }}
    .payload-title {{ font-weight: 700; margin: 14px 0 8px; }}
    .check-block {{ border-radius: 16px; padding: 14px 16px; margin-bottom: 12px; border: 1px solid transparent; }}
    .check-block.ok {{ background: #e8f5eb; border-color: #c6e3cf; color: #1f5b35; }}
    .check-block.warn {{ background: #fff2e7; border-color: #f0d1b2; color: #8d4a1f; }}
    .check-block.error {{ background: #f9e7e7; border-color: #e8bcbc; color: #8f2e2e; }}
    .check-block ul {{ margin: 8px 0 0 18px; padding: 0; }}
    .nav {{ display: flex; gap: 10px; flex-wrap: wrap; margin-top: 16px; }}
    .chip {{ display: inline-flex; align-items: center; gap: 8px; padding: 7px 12px; border-radius: 999px; background: var(--accent-soft); color: #19574d; font-weight: 700; }}
    .chip-select {{ border: 0; background: transparent; color: inherit; font: inherit; font-weight: 700; padding: 0 20px 0 0; min-width: 68px; appearance: none; -webkit-appearance: none; -moz-appearance: none; cursor: pointer; }}
    .chip-select:focus {{ outline: none; }}
    @media (max-width: 900px) {{ .grid {{ grid-template-columns: 1fr; }} }}
  </style>
</head>
<body>
  <div class="page">
    <section class="hero">
      <h1>{APP_TITLE}</h1>
      <div class="sub">客户新增 / Customer Creation</div>
      <div class="lead">该页面用于按地区前缀自动生成客户编号，并通过 SAP Service Layer 创建客户主数据。<br>This page generates the next customer code by region prefix and creates customer master data through SAP Service Layer.</div>
      <div class="nav">
        <label class="chip" id="region-chip">地区前缀 / Region Prefix:
          <select id="region-select-chip" class="chip-select" aria-label="Region Prefix">{region_options_html}</select>
        </label>
        <span class="chip" id="card-code-chip">建议编号 / Suggested Code: {value('card_code')}</span>
      </div>
    </section>
    {alert_html}
    <section class="panel">
      <div class="panel-title">当前编号尾部五个 / Latest Five Customer Codes</div>
      <div id="recent-customers-wrap">{recent_html}</div>
    </section>
    <section class="panel">
      <div class="panel-title">基础信息 / Primary Fields</div>
      <form action="/customer/check" method="post">
        <input type="hidden" name="pwd" value="{escape(pwd)}">
        <input type="hidden" name="region" id="region-input" value="{value('region')}">
        <datalist id="sales-person-list">{sales_person_datalist_html}</datalist>
        <div class="grid">
          <div class="field"><label>客户编号 / Customer Code</label><input name="card_code" id="card-code-input" value="{value('card_code')}"></div>
          <div class="field full"><label>客户名称 / Customer Name</label><input name="card_name" value="{value('card_name')}"></div>
          <div class="field">
            <label>客户分组 / Customer Group</label>
            <input value="{escape(str(visible_group_label or ''))}" id="group-label-input" readonly>
            <input type="hidden" name="group_code" id="group-code-input" value="{value('group_code')}">
            <div class="field-note">选择地区后自动带出 / Auto-resolved from region prefix.</div>
          </div>
          <div class="field"><label>币种 / Currency</label><input name="currency" value="{value('currency')}"></div>
          <div class="field">
            <label>业务员 / Sales Employee</label>
            <input name="sales_person_name" id="sales-person-name-input" value="{escape(visible_sales_person_name)}" list="sales-person-list" autocomplete="off" placeholder="输入销售员姓名 / Type sales employee name">
            <input type="hidden" name="sales_person_code" id="sales-person-code-input" value="{value('sales_person_code')}">
            <div class="field-note {'ok' if sales_person_status else ''}" id="sales-person-status">{sales_person_status}</div>
          </div>
          <div class="field"><label>联系电话 / Phone</label><input name="phone1" value="{value('phone1')}"></div>
        </div>
        <details>
          <summary>高级信息 / Advanced Fields</summary>
          <div class="grid" style="margin-top: 14px;">
            <div class="field"><label>手机 / Mobile</label><input name="cellular" value="{value('cellular')}"></div>
            <div class="field"><label>邮箱 / Email</label><input name="email_address" value="{value('email_address')}"></div>
            <div class="field"><label>税号 / Tax ID</label><input name="federal_tax_id" value="{value('federal_tax_id')}"></div>
            <div class="field"><label>付款条件 / Payment Terms</label><input name="pay_terms_grp_code" value="{value('pay_terms_grp_code')}"></div>
            <div class="field"><label>价格列表 / Price List</label><input name="price_list_num" value="{value('price_list_num')}"></div>
            <div class="field"><label>区域 / Territory</label><input name="territory" value="{value('territory')}"></div>
            <div class="field"><label>国家 / Country</label><input name="country" value="{value('country')}"></div>
            <div class="field"><label>账单街道 / Bill To Street</label><input name="bill_to_street" value="{value('bill_to_street')}"></div>
            <div class="field"><label>账单楼栋 / Bill To Block</label><input name="bill_to_block" value="{value('bill_to_block')}"></div>
            <div class="field"><label>账单城市 / Bill To City</label><input name="bill_to_city" value="{value('bill_to_city')}"></div>
            <div class="field"><label>账单区县 / Bill To County</label><input name="bill_to_county" value="{value('bill_to_county')}"></div>
            <div class="field"><label>账单邮编 / Bill To Zip Code</label><input name="bill_to_zip_code" value="{value('bill_to_zip_code')}"></div>
            <div class="field"><label>收货街道 / Ship To Street</label><input name="ship_to_street" value="{value('ship_to_street')}"></div>
            <div class="field"><label>收货楼栋 / Ship To Block</label><input name="ship_to_block" value="{value('ship_to_block')}"></div>
            <div class="field"><label>收货城市 / Ship To City</label><input name="ship_to_city" value="{value('ship_to_city')}"></div>
            <div class="field"><label>收货区县 / Ship To County</label><input name="ship_to_county" value="{value('ship_to_county')}"></div>
            <div class="field"><label>收货邮编 / Ship To Zip Code</label><input name="ship_to_zip_code" value="{value('ship_to_zip_code')}"></div>
            <div class="field"><label>联系人 / Contact Name</label><input name="contact_name" value="{value('contact_name')}"></div>
            <div class="field"><label>联系人手机 / Contact Mobile</label><input name="contact_mobile" value="{value('contact_mobile')}"></div>
            <div class="field"><label>联系人邮箱 / Contact Email</label><input name="contact_email" value="{value('contact_email')}"></div>
            <div class="field"><label>联系人职位 / Contact Position</label><input name="contact_position" value="{value('contact_position')}"></div>
            <div class="field full"><label>备注 / Notes</label><textarea name="notes">{value('notes')}</textarea></div>
          </div>
        </details>
        <div class="actions">
          <button type="submit">预检查并生成确认页 / Pre-check and Prepare Confirmation</button>
        </div>
      </form>
    </section>
    {validation_html}
    {confirmation_html}
    {result_html}
  </div>
  <script>
    (() => {{
      const regionSelect = document.getElementById("region-select-chip");
      const regionInput = document.getElementById("region-input");
      const cardCodeInput = document.getElementById("card-code-input");
      const groupCodeInput = document.getElementById("group-code-input");
      const groupLabelInput = document.getElementById("group-label-input");
      const recentWrap = document.getElementById("recent-customers-wrap");
      const cardCodeChip = document.getElementById("card-code-chip");
      const salesPersonNameInput = document.getElementById("sales-person-name-input");
      const salesPersonCodeInput = document.getElementById("sales-person-code-input");
      const salesPersonStatus = document.getElementById("sales-person-status");
      if (!regionSelect || !regionInput || !cardCodeInput || !recentWrap || !cardCodeChip || !groupCodeInput || !groupLabelInput) {{
        return;
      }}

      let requestId = 0;
      regionSelect.addEventListener("change", async () => {{
        const currentRequestId = ++requestId;
        regionInput.value = regionSelect.value;
        const params = new URLSearchParams({{ pwd: "{escape(pwd)}", region: regionSelect.value }});
        try {{
          const response = await fetch(`/customer/region-data?${{params.toString()}}`, {{
            headers: {{ "X-Requested-With": "fetch" }},
          }});
          if (!response.ok) {{
            return;
          }}

          const payload = await response.json();
          if (currentRequestId !== requestId) {{
            return;
          }}

          regionSelect.value = payload.region;
          regionInput.value = payload.region;
          cardCodeInput.value = payload.card_code;
          groupCodeInput.value = payload.group_code || "";
          groupLabelInput.value = payload.group_label || "";
          cardCodeChip.textContent = `建议编号 / Suggested Code: ${{payload.card_code}}`;
          recentWrap.innerHTML = payload.recent_customers_html;
        }} catch (error) {{
        }}
      }});

      let salesPersonTimer = 0;
      const setSalesPersonStatus = (text, kind) => {{
        if (!salesPersonStatus) {{
          return;
        }}
        salesPersonStatus.textContent = text || "";
        salesPersonStatus.className = "field-note" + (kind ? " " + kind : "");
      }};

      const lookupSalesPerson = async (normalizeName) => {{
        if (!salesPersonNameInput || !salesPersonCodeInput) {{
          return;
        }}
        const query = salesPersonNameInput.value.trim();
        if (!query) {{
          salesPersonCodeInput.value = "";
          setSalesPersonStatus("", "");
          return;
        }}
        try {{
          const params = new URLSearchParams({{ pwd: "{escape(pwd)}", q: query }});
          const response = await fetch(`/customer/sales-person-lookup?${{params.toString()}}`, {{
            headers: {{ "X-Requested-With": "fetch" }},
          }});
          if (!response.ok) {{
            salesPersonCodeInput.value = "";
            setSalesPersonStatus("业务员匹配失败 / Sales employee lookup failed.", "error");
            return;
          }}
          const payload = await response.json();
          if (salesPersonNameInput.value.trim() !== query) {{
            return;
          }}
          if (payload.status === "exact") {{
            salesPersonCodeInput.value = String(payload.code || "");
            if (normalizeName && payload.name) {{
              salesPersonNameInput.value = payload.name;
            }}
            setSalesPersonStatus(`已匹配编码 / Resolved Code: ${{payload.code}}`, "ok");
            return;
          }}
          salesPersonCodeInput.value = "";
          if (payload.status === "suggestions" && Array.isArray(payload.matches) && payload.matches.length) {{
            const matchText = payload.matches.map((item) => `${{item.name}}(${{item.code}})`).join(", ");
            setSalesPersonStatus(`未精确匹配，候选：${{matchText}} / No exact match. Candidates: ${{matchText}}`, "warn");
            return;
          }}
          setSalesPersonStatus("未找到匹配业务员 / No matching sales employee found.", "warn");
        }} catch (error) {{
          salesPersonCodeInput.value = "";
          setSalesPersonStatus("业务员匹配失败 / Sales employee lookup failed.", "error");
        }}
      }};

      if (salesPersonNameInput) {{
        salesPersonNameInput.addEventListener("input", () => {{
          salesPersonCodeInput.value = "";
          setSalesPersonStatus("正在匹配业务员... / Matching sales employee...", "warn");
          window.clearTimeout(salesPersonTimer);
          salesPersonTimer = window.setTimeout(() => lookupSalesPerson(false), 280);
        }});
        salesPersonNameInput.addEventListener("blur", () => {{
          window.clearTimeout(salesPersonTimer);
          lookupSalesPerson(true);
        }});
      }}
    }})();
  </script>
</body>
</html>"""


async def _load_recent_customers(
    region: str,
    group_code_by_region: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    normalized_region = normalize_region(region) or DEFAULT_REGION
    recent_customers = await get_recent_customers_by_region(normalized_region, top=5)
    defaults = infer_defaults(normalized_region, recent_customers, group_code_by_region=group_code_by_region)
    return recent_customers, defaults


async def _load_region_options(selected_region: str) -> list[str]:
    normalized_selected = normalize_region(selected_region) or DEFAULT_REGION
    try:
        options = await list_recent_customer_regions()
    except ServiceLayerError as exc:
        log(f"[CUSTOMER] Failed to load region options: {exc}")
        options = []

    if normalized_selected not in options:
        options.insert(0, normalized_selected)
    if DEFAULT_REGION not in options:
        options.append(DEFAULT_REGION)
    return options


async def _load_customer_group_maps() -> tuple[dict[str, int], dict[int, str]]:
    try:
        groups = await list_customer_groups()
    except ServiceLayerError as exc:
        log(f"[CUSTOMER] Failed to load customer groups: {exc}")
        return {}, {}
    return _build_group_maps(groups)


async def _load_sales_person_options() -> list[dict[str, Any]]:
    try:
        items = await list_active_sales_persons()
    except ServiceLayerError as exc:
        log(f"[CUSTOMER] Failed to load sales employee options: {exc}")
        return []
    return sorted(items, key=lambda item: (int(item.get("code") or 0) < 0, str(item.get("name") or ""), int(item.get("code") or 0)))


@router.get("/customer", response_class=HTMLResponse)
async def customer_page(
    pwd: str = Query("", include_in_schema=False),
    region: str = Query(DEFAULT_REGION),
):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    group_code_by_region, group_name_by_code = await _load_customer_group_maps()
    try:
        recent_customers, defaults = await _load_recent_customers(region, group_code_by_region=group_code_by_region)
        region_options = await _load_region_options(defaults["region"])
        sales_person_options = await _load_sales_person_options()
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                form_data=defaults,
                recent_customers=recent_customers,
                region_options=region_options,
                sales_person_options=sales_person_options,
                group_name_by_code=group_name_by_code,
            )
        )
    except ServiceLayerError as exc:
        log(f"[CUSTOMER] Failed to load page: {exc}")
        defaults = infer_defaults(normalize_region(region) or DEFAULT_REGION, [], group_code_by_region=group_code_by_region)
        region_options = await _load_region_options(defaults["region"])
        sales_person_options = await _load_sales_person_options()
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                form_data=defaults,
                recent_customers=[],
                region_options=region_options,
                sales_person_options=sales_person_options,
                group_name_by_code=group_name_by_code,
                message=f"加载 SAP 数据失败 / Failed to load SAP data: {exc}",
                message_kind="error",
            ),
            status_code=502,
        )


@router.get("/customer/region-data")
async def customer_region_data(
    pwd: str = Query("", include_in_schema=False),
    region: str = Query(DEFAULT_REGION),
):
    if not _is_authorized(pwd):
        return JSONResponse({"message": "Unauthorized"}, status_code=401)

    group_code_by_region, group_name_by_code = await _load_customer_group_maps()
    recent_customers, defaults = await _load_recent_customers(region, group_code_by_region=group_code_by_region)
    return JSONResponse(
        {
            "region": str(defaults["region"]),
            "card_code": str(defaults["card_code"]),
            "group_code": str(defaults["group_code"]),
            "group_label": _group_label_for_code(defaults.get("group_code"), group_name_by_code),
            "recent_customers_html": _build_recent_table(recent_customers, group_name_by_code),
        }
    )


@router.get("/customer/sales-person-lookup")
async def customer_sales_person_lookup(
    pwd: str = Query("", include_in_schema=False),
    q: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"message": "Unauthorized"}, status_code=401)

    query = str(q or "").strip()
    if not query:
        return JSONResponse({"status": "empty", "query": ""})

    try:
        sales_people = await _load_sales_person_options()
        code, name, _infos, errors = await _resolve_sales_person_value(query, sales_people=sales_people)
    except ServiceLayerError as exc:
        return JSONResponse({"status": "error", "error": str(exc)}, status_code=502)

    if not errors and code:
        return JSONResponse(
            {
                "status": "exact",
                "query": query,
                "code": code,
                "name": name or _sales_person_name_from_code(code, sales_people),
            }
        )

    candidates = _sales_person_candidates(query, sales_people, limit=6)
    return JSONResponse(
        {
            "status": "suggestions" if candidates else "not_found",
            "query": query,
            "matches": candidates,
            "errors": errors,
        }
    )


@router.post("/customer/update-json")
async def customer_update_json(
    request: Request,
    pwd: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"message": "Unauthorized"}, status_code=401)

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"message": "Invalid JSON body."}, status_code=400)

    if not isinstance(body, dict):
        return JSONResponse({"message": "JSON body must be an object."}, status_code=400)

    explicit_payload = body.get("payload")
    if explicit_payload is None:
        explicit_payload = body.get("patch")
    if explicit_payload is None:
        explicit_payload = {
            key: value
            for key, value in body.items()
            if key not in {"card_code", "CardCode", "payload", "patch"}
        }
    if not isinstance(explicit_payload, dict):
        return JSONResponse({"message": "`payload` or `patch` must be a JSON object."}, status_code=400)

    card_code = str(
        body.get("card_code")
        or body.get("CardCode")
        or explicit_payload.get("CardCode")
        or ""
    ).strip()
    if not card_code:
        return JSONResponse({"message": "`card_code` is required."}, status_code=400)

    artifact_dir = _customer_update_artifact_dir(card_code)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    _write_json(artifact_dir / "request_body.json", body)

    try:
        existing_customer = await get_customer(
            card_code,
            select_fields="CardCode,CardName,U_ZDDZ,U_IsSync,UpdateDate",
        )
    except ServiceLayerError as exc:
        error_payload = {"message": str(exc)}
        _write_json(artifact_dir / "update_error.json", error_payload)
        _write_json(
            artifact_dir / "run_summary.json",
            {
                "status": "lookup-failed",
                "card_code": card_code,
                "artifact_dir": str(artifact_dir),
                "error": str(exc),
                "created_at": datetime.now().isoformat(timespec="seconds"),
            },
        )
        return JSONResponse(
            {
                "status": "lookup-failed",
                "card_code": card_code,
                "artifact_dir": str(artifact_dir),
                "message": str(exc),
            },
            status_code=502,
        )

    update_payload = build_update_payload(explicit_payload)
    _write_json(artifact_dir / "existing_customer.json", existing_customer)
    _write_json(artifact_dir / "update_payload.json", update_payload)
    log_json("[CUSTOMER] Update payload", {"card_code": card_code, "payload": update_payload})

    try:
        response = await update_customer(card_code, update_payload)
        _write_json(artifact_dir / "update_response.json", response)
        _write_json(
            artifact_dir / "run_summary.json",
            {
                "status": "updated",
                "card_code": card_code,
                "artifact_dir": str(artifact_dir),
                "previous_u_zddz": existing_customer.get("U_ZDDZ"),
                "previous_u_is_sync": existing_customer.get("U_IsSync"),
                "current_u_zddz": (response.get("customer") or {}).get("U_ZDDZ"),
                "current_u_is_sync": (response.get("customer") or {}).get("U_IsSync"),
                "created_at": datetime.now().isoformat(timespec="seconds"),
            },
        )
        return JSONResponse(
            {
                "status": "updated",
                "card_code": card_code,
                "artifact_dir": str(artifact_dir),
                "update_payload": update_payload,
                "customer": response.get("customer") or {},
            }
        )
    except ServiceLayerError as exc:
        error_payload = {"message": str(exc)}
        _write_json(artifact_dir / "update_error.json", error_payload)
        _write_json(
            artifact_dir / "run_summary.json",
            {
                "status": "update-failed",
                "card_code": card_code,
                "artifact_dir": str(artifact_dir),
                "error": str(exc),
                "created_at": datetime.now().isoformat(timespec="seconds"),
            },
        )
        return JSONResponse(
            {
                "status": "update-failed",
                "card_code": card_code,
                "artifact_dir": str(artifact_dir),
                "update_payload": update_payload,
                "message": str(exc),
            },
            status_code=502,
        )


@router.post("/customer/check", response_class=HTMLResponse)
async def customer_check(request: Request):
    form = await request.form()
    pwd = str(form.get("pwd") or "")
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    region = normalize_region(form.get("region")) or DEFAULT_REGION
    group_code_by_region, group_name_by_code = await _load_customer_group_maps()

    try:
        recent_customers, defaults = await _load_recent_customers(region, group_code_by_region=group_code_by_region)
    except ServiceLayerError as exc:
        log(f"[CUSTOMER] Failed to load overview during check: {exc}")
        defaults = infer_defaults(region, [], group_code_by_region=group_code_by_region)
        form_data = merge_form_data(defaults, form)
        region_options = await _load_region_options(form_data["region"])
        sales_person_options = await _load_sales_person_options()
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                form_data=form_data,
                recent_customers=[],
                region_options=region_options,
                sales_person_options=sales_person_options,
                group_name_by_code=group_name_by_code,
                message=f"加载 SAP 数据失败 / Failed to load SAP data: {exc}",
                message_kind="error",
            ),
            status_code=502,
        )

    form_data = merge_form_data(defaults, form)
    region_options = await _load_region_options(form_data["region"])
    sales_person_options = await _load_sales_person_options()
    info_messages: list[str] = []
    sales_person_errors: list[str] = []
    try:
        preferred_sales_person_value = str(form_data.get("sales_person_name") or "").strip() or str(form_data.get("sales_person_code") or "").strip()
        resolved_sales_person, resolved_sales_person_name, sales_person_infos, sales_person_lookup_errors = await _resolve_sales_person_value(
            preferred_sales_person_value,
            sales_people=sales_person_options,
        )
        form_data["sales_person_code"] = resolved_sales_person if not sales_person_lookup_errors else ""
        if resolved_sales_person_name:
            form_data["sales_person_name"] = resolved_sales_person_name
        info_messages.extend(sales_person_infos)
        sales_person_errors.extend(sales_person_lookup_errors)
    except ServiceLayerError as exc:
        sales_person_errors.append(f"SAP 业务员匹配失败 / SAP sales employee lookup failed: {exc}")

    errors = validate_form_data(form_data)
    if sales_person_errors:
        errors = [
            item
            for item in errors
            if "Sales Employee" not in item and "业务员" not in item
        ]
    errors.extend(sales_person_errors)
    warnings: list[str] = []

    duplicate_code = False
    name_matches: list[dict[str, Any]] = []
    if not errors:
        try:
            duplicate_code = await card_code_exists(str(form_data["card_code"]))
            name_matches = await find_exact_name_matches(str(form_data["card_name"]))
        except ServiceLayerError as exc:
            errors.append(f"SAP 预检查失败 / SAP pre-check failed: {exc}")

    if duplicate_code:
        errors.append("客户编号已存在 / Customer code already exists.")
    if name_matches:
        warnings.append("存在同名客户，请人工确认是否重复 / Exact customer name match found, please confirm manually.")

    blocking = len(errors) > 0
    payload: dict[str, Any]
    if blocking:
        payload = _blocked_payload_preview()
    else:
        try:
            payload = build_payload(form_data)
        except Exception as exc:
            blocking = True
            errors.append(f"无法生成 SAP payload / Failed to build SAP payload: {exc}")
            log(f"[CUSTOMER] Failed to build payload: {exc}")
            payload = _blocked_payload_preview()
    validation = {"errors": errors, "warnings": warnings, "name_matches": name_matches}

    confirmation = {
        "pending_id": "",
        "payload": payload,
        "summary": {
            "blocking": True,
            "region": str(form_data["region"]),
            "card_code": str(form_data["card_code"]),
            "card_name": str(form_data["card_name"]),
            "group_code": str(form_data["group_code"]),
            "group_label": _group_label_for_code(form_data.get("group_code"), group_name_by_code),
        },
    }
    if not blocking:
        pending_id = uuid4().hex
        _PENDING_CREATES[pending_id] = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "form_data": dict(form_data),
            "payload": payload,
            "validation": validation,
            "recent_customers": recent_customers,
        }
        confirmation = {
            "pending_id": pending_id,
            "payload": payload,
            "summary": {
                "blocking": False,
                "region": str(form_data["region"]),
                "card_code": str(form_data["card_code"]),
                "card_name": str(form_data["card_name"]),
                "group_code": str(form_data["group_code"]),
                "group_label": _group_label_for_code(form_data.get("group_code"), group_name_by_code),
            },
        }

    log_json("[CUSTOMER] Pre-check payload", payload)
    return HTMLResponse(
        _render_page(
            pwd=pwd,
            form_data=form_data,
            recent_customers=recent_customers,
            region_options=region_options,
            sales_person_options=sales_person_options,
            group_name_by_code=group_name_by_code,
            message=" | ".join(info_messages) if info_messages else "预检查完成 / Pre-check completed.",
            message_kind="success" if not blocking else ("info" if info_messages else "error"),
            validation=validation,
            confirmation=confirmation,
        )
    )


@router.post("/customer/create", response_class=HTMLResponse)
async def customer_create(
    pwd: str = Form(""),
    pending_id: str = Form(""),
):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    group_code_by_region, group_name_by_code = await _load_customer_group_maps()
    if pending_id not in _PENDING_CREATES:
        defaults = infer_defaults(DEFAULT_REGION, [], group_code_by_region=group_code_by_region)
        region_options = await _load_region_options(defaults["region"])
        sales_person_options = await _load_sales_person_options()
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                form_data=defaults,
                recent_customers=[],
                region_options=region_options,
                sales_person_options=sales_person_options,
                group_name_by_code=group_name_by_code,
                message="确认任务不存在或已失效 / Confirmation session was not found or expired.",
                message_kind="error",
            ),
            status_code=404,
        )

    pending = _PENDING_CREATES.pop(pending_id)
    form_data = pending["form_data"]
    payload = pending["payload"]
    validation = pending["validation"]
    recent_customers = pending["recent_customers"]
    region_options = await _load_region_options(form_data["region"])
    sales_person_options = await _load_sales_person_options()

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    artifact_dir = ARTIFACT_ROOT / timestamp
    artifact_dir.mkdir(parents=True, exist_ok=True)

    _write_json(artifact_dir / "form_data.json", form_data)
    _write_json(artifact_dir / "validation.json", validation)
    _write_json(artifact_dir / "payload.json", payload)

    try:
        response = await create_customer(payload)
        _write_json(artifact_dir / "create_response.json", response)
        _write_json(
            artifact_dir / "run_summary.json",
            {
                "status": "created",
                "card_code": form_data["card_code"],
                "artifact_dir": str(artifact_dir),
                "created_at": datetime.now().isoformat(timespec="seconds"),
            },
        )
        log_json("[CUSTOMER] Create response", response)
        success_region = normalize_region(form_data.get("region")) or DEFAULT_REGION
        try:
            refreshed_recent_customers, refreshed_defaults = await _load_recent_customers(success_region, group_code_by_region=group_code_by_region)
        except ServiceLayerError as refresh_exc:
            log(f"[CUSTOMER] Created customer but failed to refresh page defaults: {refresh_exc}")
            refreshed_recent_customers = []
            refreshed_defaults = infer_defaults(success_region, [], group_code_by_region=group_code_by_region)
        refreshed_region_options = await _load_region_options(refreshed_defaults["region"])
        refreshed_sales_person_options = await _load_sales_person_options()
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                form_data=refreshed_defaults,
                recent_customers=refreshed_recent_customers,
                region_options=refreshed_region_options,
                sales_person_options=refreshed_sales_person_options,
                group_name_by_code=group_name_by_code,
                message=f"客户创建成功：{form_data['card_code']} / Customer created successfully: {form_data['card_code']}.",
                message_kind="success",
            )
        )
    except ServiceLayerError as exc:
        error_payload = {"message": str(exc)}
        _write_json(artifact_dir / "create_error.json", error_payload)
        _write_json(
            artifact_dir / "run_summary.json",
            {
                "status": "create-failed",
                "card_code": form_data["card_code"],
                "artifact_dir": str(artifact_dir),
                "error": str(exc),
                "created_at": datetime.now().isoformat(timespec="seconds"),
            },
        )
        log(f"[CUSTOMER] Create failed: {exc}")
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                form_data=form_data,
                recent_customers=recent_customers,
                region_options=region_options,
                sales_person_options=sales_person_options,
                group_name_by_code=group_name_by_code,
                message=f"客户创建失败 / Customer creation failed: {exc}",
                message_kind="error",
                validation=validation,
                result={"status": "create-failed", "card_code": str(form_data["card_code"]), "artifact_dir": str(artifact_dir), "response": error_payload},
            ),
            status_code=502,
        )
