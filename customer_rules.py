# -*- coding: utf-8 -*-
from __future__ import annotations

import re
from typing import Any, Mapping

from config import (
    DEFAULT_COUNTRY,
    DEFAULT_CURRENCY,
    DEFAULT_FROZEN,
    DEFAULT_GROUP_CODE,
    DEFAULT_NUMERIC_WIDTH,
    DEFAULT_PAY_TERMS_GRP_CODE,
    DEFAULT_PRICE_LIST_NUM,
    DEFAULT_REGION,
    DEFAULT_SALES_PERSON_CODE,
    DEFAULT_U_IS_SYNC,
    DEFAULT_U_ZDDZ,
    DEFAULT_VALID,
    SYNC_STATUS_UPDATE,
)


def normalize_region(value: str) -> str:
    text = re.sub(r"[^A-Za-z0-9]", "", str(value or "").strip().upper())
    return text


def normalize_text(value: Any) -> str:
    return str(value or "").strip()


def normalize_optional_int(value: Any, default: int | None = None) -> int | None:
    text = normalize_text(value)
    if not text:
        return default
    return int(text)


def normalize_yes_no_flag(value: Any, default: str) -> str:
    text = normalize_text(value).upper()
    if text in {"Y", "N"}:
        return text
    return normalize_text(default).upper()


def apply_sync_status(payload: Mapping[str, Any], status: str) -> dict[str, Any]:
    updated = dict(payload)
    normalized_status = normalize_text(status).upper()
    updated["U_IsSync"] = normalized_status
    return updated


def build_next_code(region: str, existing_codes: list[str], numeric_width: int = DEFAULT_NUMERIC_WIDTH) -> str:
    normalized_region = normalize_region(region) or DEFAULT_REGION
    max_number = 0
    for code in existing_codes:
        if not code.startswith(normalized_region):
            continue
        suffix = code[len(normalized_region):]
        if suffix.isdigit():
            max_number = max(max_number, int(suffix))
    return f"{normalized_region}{str(max_number + 1).zfill(numeric_width)}"


def extract_existing_codes(customers: list[dict[str, Any]]) -> list[str]:
    return [normalize_text(item.get("CardCode")) for item in customers if normalize_text(item.get("CardCode"))]


def infer_defaults(
    region: str,
    recent_customers: list[dict[str, Any]],
    group_code_by_region: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    sample = recent_customers[0] if recent_customers else {}
    normalized_region = normalize_region(region) or normalize_region(sample.get("U_Division")) or DEFAULT_REGION
    existing_codes = extract_existing_codes(recent_customers)
    mapped_group_code = None
    if group_code_by_region:
        mapped_group_code = group_code_by_region.get(normalized_region)
    return {
        "region": normalized_region,
        "card_code": build_next_code(normalized_region, existing_codes),
        "card_name": "",
        "group_code": mapped_group_code or sample.get("GroupCode", DEFAULT_GROUP_CODE),
        "currency": normalize_text(sample.get("Currency")) or DEFAULT_CURRENCY,
        "sales_person_code": sample.get("SalesPersonCode", DEFAULT_SALES_PERSON_CODE),
        "sales_person_name": "",
        "phone1": normalize_text(sample.get("Phone1")),
        "cellular": normalize_text(sample.get("Cellular")),
        "email_address": normalize_text(sample.get("EmailAddress")),
        "federal_tax_id": normalize_text(sample.get("FederalTaxID")),
        "pay_terms_grp_code": sample.get("PayTermsGrpCode", DEFAULT_PAY_TERMS_GRP_CODE),
        "price_list_num": sample.get("PriceListNum", DEFAULT_PRICE_LIST_NUM),
        "territory": normalize_text(sample.get("Territory")),
        "country": normalize_text(sample.get("Country")) or DEFAULT_COUNTRY,
        "u_division": normalize_text(sample.get("U_Division")) or normalized_region,
        "u_zddz": DEFAULT_U_ZDDZ,
        "u_is_sync": DEFAULT_U_IS_SYNC,
        "bill_to_street": "",
        "bill_to_block": "",
        "bill_to_city": "",
        "bill_to_county": "",
        "bill_to_zip_code": "",
        "ship_to_street": "",
        "ship_to_block": "",
        "ship_to_city": "",
        "ship_to_county": "",
        "ship_to_zip_code": "",
        "contact_name": "",
        "contact_mobile": "",
        "contact_email": "",
        "contact_position": "",
        "notes": "",
    }


def merge_form_data(defaults: Mapping[str, Any], submitted: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(defaults)
    for key in defaults.keys():
        if key not in submitted:
            continue
        value = submitted.get(key)
        merged[key] = value.strip() if isinstance(value, str) else value

    merged["region"] = normalize_region(merged.get("region")) or normalize_region(defaults.get("region")) or DEFAULT_REGION
    merged["u_division"] = normalize_region(merged.get("u_division")) or merged["region"]
    return merged


def validate_form_data(form_data: Mapping[str, Any]) -> list[str]:
    errors: list[str] = []
    region = normalize_region(form_data.get("region"))
    card_code = normalize_text(form_data.get("card_code"))
    card_name = normalize_text(form_data.get("card_name"))

    if not region:
        errors.append("地区不能为空 / Region is required.")
    if not card_code:
        errors.append("客户编号不能为空 / Customer code is required.")
    if card_code and not card_code.startswith(region):
        errors.append("客户编号必须以前缀地区开头 / Customer code must start with the region prefix.")
    if not card_name:
        errors.append("客户名称不能为空 / Customer name is required.")

    for field_key, label in (
        ("group_code", "客户分组 / Customer Group"),
        ("sales_person_code", "业务员 / Sales Employee"),
        ("pay_terms_grp_code", "付款条件 / Payment Terms"),
        ("price_list_num", "价格列表 / Price List"),
    ):
        try:
            normalize_optional_int(form_data.get(field_key))
        except Exception:
            errors.append(f"{label} 必须为数字 / must be a number.")

    if not normalize_text(form_data.get("currency")):
        errors.append("币种不能为空 / Currency is required.")

    if normalize_text(form_data.get("email_address")) and "@" not in normalize_text(form_data.get("email_address")):
        errors.append("邮箱格式无效 / Email format is invalid.")

    return errors


def build_payload(form_data: Mapping[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "CardCode": normalize_text(form_data.get("card_code")),
        "CardName": normalize_text(form_data.get("card_name")),
        "CardType": "cCustomer",
        "GroupCode": normalize_optional_int(form_data.get("group_code"), DEFAULT_GROUP_CODE),
        "Currency": normalize_text(form_data.get("currency")) or DEFAULT_CURRENCY,
        "Phone1": normalize_text(form_data.get("phone1")) or None,
        "Cellular": normalize_text(form_data.get("cellular")) or None,
        "EmailAddress": normalize_text(form_data.get("email_address")) or None,
        "FederalTaxID": normalize_text(form_data.get("federal_tax_id")) or None,
        "SalesPersonCode": normalize_optional_int(form_data.get("sales_person_code"), DEFAULT_SALES_PERSON_CODE),
        "PayTermsGrpCode": normalize_optional_int(form_data.get("pay_terms_grp_code"), DEFAULT_PAY_TERMS_GRP_CODE),
        "PriceListNum": normalize_optional_int(form_data.get("price_list_num"), DEFAULT_PRICE_LIST_NUM),
        "Territory": normalize_optional_int(form_data.get("territory")) if normalize_text(form_data.get("territory")) else None,
        "Country": normalize_text(form_data.get("country")) or DEFAULT_COUNTRY,
        "FreeText": normalize_text(form_data.get("notes")) or None,
        "Valid": DEFAULT_VALID,
        "Frozen": DEFAULT_FROZEN,
        "U_Division": normalize_region(form_data.get("u_division")) or normalize_region(form_data.get("region")) or DEFAULT_REGION,
        "U_ZDDZ": normalize_yes_no_flag(form_data.get("u_zddz"), DEFAULT_U_ZDDZ),
        "U_IsSync": normalize_text(form_data.get("u_is_sync")) or DEFAULT_U_IS_SYNC,
    }

    addresses: list[dict[str, Any]] = []
    if any(normalize_text(form_data.get(key)) for key in ("bill_to_street", "bill_to_city", "bill_to_county", "bill_to_zip_code")):
        addresses.append(
            {
                "AddressName": "BillTo",
                "AddressType": "bo_BillTo",
                "Street": normalize_text(form_data.get("bill_to_street")) or None,
                "Block": normalize_text(form_data.get("bill_to_block")) or None,
                "City": normalize_text(form_data.get("bill_to_city")) or None,
                "County": normalize_text(form_data.get("bill_to_county")) or None,
                "Country": normalize_text(form_data.get("country")) or DEFAULT_COUNTRY,
                "ZipCode": normalize_text(form_data.get("bill_to_zip_code")) or None,
            }
        )
    if any(normalize_text(form_data.get(key)) for key in ("ship_to_street", "ship_to_city", "ship_to_county", "ship_to_zip_code")):
        addresses.append(
            {
                "AddressName": "ShipTo",
                "AddressType": "bo_ShipTo",
                "Street": normalize_text(form_data.get("ship_to_street")) or None,
                "Block": normalize_text(form_data.get("ship_to_block")) or None,
                "City": normalize_text(form_data.get("ship_to_city")) or None,
                "County": normalize_text(form_data.get("ship_to_county")) or None,
                "Country": normalize_text(form_data.get("country")) or DEFAULT_COUNTRY,
                "ZipCode": normalize_text(form_data.get("ship_to_zip_code")) or None,
            }
        )
    if addresses:
        payload["BPAddresses"] = addresses

    if normalize_text(form_data.get("contact_name")):
        payload["ContactEmployees"] = [
            {
                "Name": normalize_text(form_data.get("contact_name")),
                "MobilePhone": normalize_text(form_data.get("contact_mobile")) or None,
                "E_Mail": normalize_text(form_data.get("contact_email")) or None,
                "Position": normalize_text(form_data.get("contact_position")) or None,
            }
        ]

    filtered_payload = {key: value for key, value in payload.items() if value is not None}
    return apply_sync_status(filtered_payload, DEFAULT_U_IS_SYNC)


def build_update_payload(patch_fields: Mapping[str, Any]) -> dict[str, Any]:
    payload = {
        str(key): value.strip() if isinstance(value, str) else value
        for key, value in patch_fields.items()
        if str(key).strip() and str(key) != "CardCode"
    }
    payload = {key: value for key, value in payload.items() if value is not None}
    if "U_ZDDZ" in payload:
        payload["U_ZDDZ"] = normalize_yes_no_flag(payload.get("U_ZDDZ"), DEFAULT_U_ZDDZ)
    return apply_sync_status(payload, SYNC_STATUS_UPDATE)
