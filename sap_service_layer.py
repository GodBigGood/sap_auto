# -*- coding: utf-8 -*-
from __future__ import annotations

from contextlib import asynccontextmanager
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from config import (
    DEFAULT_CARD_TYPE,
    DEFAULT_REGION,
    SERVICE_LAYER_BASE_URL,
    SERVICE_LAYER_COMPANY_DB,
    SERVICE_LAYER_PASSWORD,
    SERVICE_LAYER_TIMEOUT_SECONDS,
    SERVICE_LAYER_USERNAME,
    SERVICE_LAYER_VERIFY_SSL,
)


class ServiceLayerError(RuntimeError):
    pass


SERVICE_LAYER_ALLOWED_METHODS = {"GET", "POST", "PATCH", "PUT", "DELETE"}
_BLOCKED_SERVICE_LAYER_PATHS = {"/Login", "/Logout"}
_BLOCKED_FORWARD_HEADERS = {
    "authorization",
    "connection",
    "content-length",
    "cookie",
    "host",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
_SAFE_RESPONSE_HEADERS = {
    "content-type",
    "etag",
    "location",
    "preference-applied",
}


def _escape_odata_literal(value: str) -> str:
    return value.replace("'", "''")


def _extract_error_message(payload: Any) -> str:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, dict):
                text = str(message.get("value") or "").strip()
                if text:
                    return text
            text = str(error.get("message") or "").strip()
            if text:
                return text
        text = str(payload.get("message") or "").strip()
        if text:
            return text
    return ""


async def _raise_for_error(response: httpx.Response):
    if response.is_success:
        return
    message = ""
    try:
        payload = response.json()
        message = _extract_error_message(payload)
    except Exception:
        payload = response.text
        message = response.text.strip()
    raise ServiceLayerError(f"HTTP {response.status_code}: {message or payload}")


def normalize_service_layer_method(method: str) -> str:
    normalized = str(method or "").strip().upper()
    if normalized not in SERVICE_LAYER_ALLOWED_METHODS:
        supported = ", ".join(sorted(SERVICE_LAYER_ALLOWED_METHODS))
        raise ValueError(f"Unsupported SAP method: {method}. Allowed methods: {supported}.")
    return normalized


def normalize_service_layer_path(path: str) -> str:
    raw = str(path or "").strip()
    if not raw:
        raise ValueError("SAP path is required.")

    parsed = urlsplit(raw)
    if parsed.scheme or parsed.netloc:
        raise ValueError("Absolute URL is not allowed. Use a Service Layer relative path.")

    normalized = raw
    if parsed.path:
        normalized = parsed.path
        if parsed.query:
            normalized = f"{normalized}?{parsed.query}"

    normalized = "/" + normalized.lstrip("/")
    bare_path = "/" + normalized.lstrip("/").split("?", 1)[0]
    if bare_path in _BLOCKED_SERVICE_LAYER_PATHS:
        raise ValueError("Login and Logout are managed by sap_auto and cannot be called directly.")
    return normalized


def filter_service_layer_request_headers(headers: dict[str, str] | None) -> dict[str, str]:
    output: dict[str, str] = {}
    for key, value in (headers or {}).items():
        header_name = str(key or "").strip()
        if not header_name:
            continue
        if header_name.lower() in _BLOCKED_FORWARD_HEADERS:
            continue
        output[header_name] = str(value)
    return output


def summarize_service_layer_response(response: httpx.Response) -> dict[str, Any]:
    headers = {
        key: value
        for key, value in response.headers.items()
        if key.lower() in _SAFE_RESPONSE_HEADERS
    }
    content_type = str(response.headers.get("content-type") or "").lower()
    body: Any
    body_kind = "text"
    if response.content and "json" in content_type:
        try:
            body = response.json()
            body_kind = "json"
        except Exception:
            body = response.text
    else:
        body = response.text

    return {
        "status_code": int(response.status_code),
        "headers": headers,
        "body_kind": body_kind,
        "body": body,
    }


@asynccontextmanager
async def service_layer_session():
    async with httpx.AsyncClient(
        base_url=SERVICE_LAYER_BASE_URL,
        timeout=SERVICE_LAYER_TIMEOUT_SECONDS,
        verify=SERVICE_LAYER_VERIFY_SSL,
    ) as client:
        login_body = {
            "CompanyDB": SERVICE_LAYER_COMPANY_DB,
            "UserName": SERVICE_LAYER_USERNAME,
            "Password": SERVICE_LAYER_PASSWORD,
        }
        login_response = await client.post("/Login", json=login_body)
        await _raise_for_error(login_response)
        try:
            yield client
        finally:
            try:
                await client.post("/Logout", json={})
            except Exception:
                pass


async def execute_service_layer_request(
    method: str,
    path: str,
    *,
    params: Any = None,
    json_body: Any = None,
    content: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    normalized_method = normalize_service_layer_method(method)
    normalized_path = normalize_service_layer_path(path)
    forwarded_headers = filter_service_layer_request_headers(headers)

    async with service_layer_session() as client:
        response = await client.request(
            normalized_method,
            normalized_path,
            params=params,
            json=json_body if json_body is not None else None,
            content=content if json_body is None else None,
            headers=forwarded_headers or None,
        )
        await response.aread()
        return response


async def get_recent_customers_by_region(region: str = DEFAULT_REGION, top: int = 5) -> list[dict[str, Any]]:
    normalized_region = region.strip().upper()
    select_fields = (
        "CardCode,CardName,GroupCode,Currency,Phone1,Cellular,EmailAddress,"
        "FederalTaxID,SalesPersonCode,PayTermsGrpCode,PriceListNum,Territory,"
        "Country,U_Division,U_ZDDZ,U_IsSync,CreateDate,UpdateDate"
    )
    params = {
        "$filter": f"CardType eq '{DEFAULT_CARD_TYPE}' and startswith(CardCode,'{_escape_odata_literal(normalized_region)}')",
        "$select": select_fields,
        "$orderby": "CardCode desc",
        "$top": str(top),
    }
    async with service_layer_session() as client:
        response = await client.get("/BusinessPartners", params=params)
        await _raise_for_error(response)
        payload = response.json()
        return list(payload.get("value") or [])


def _extract_region_from_customer(customer: dict[str, Any]) -> str:
    division = str(customer.get("U_Division") or "").strip().upper()
    if division:
        return division

    card_code = re.sub(r"[^A-Za-z0-9]", "", str(customer.get("CardCode") or "").strip().upper())
    if not card_code:
        return ""
    return re.sub(r"\d+$", "", card_code)


async def list_recent_customer_regions(top: int = 200) -> list[str]:
    params = {
        "$filter": f"CardType eq '{DEFAULT_CARD_TYPE}'",
        "$select": "CardCode,U_Division,CreateDate",
        "$orderby": "CreateDate desc,CardCode desc",
        "$top": str(top),
    }
    async with service_layer_session() as client:
        response = await client.get("/BusinessPartners", params=params)
        await _raise_for_error(response)
        payload = response.json()

    regions: list[str] = []
    for customer in list(payload.get("value") or []):
        region = _extract_region_from_customer(customer)
        if region and region not in regions:
            regions.append(region)
    return regions


async def list_customer_groups(top: int = 100) -> list[dict[str, Any]]:
    params: dict[str, str] | None = {
        "$select": "Code,Name,Type",
        "$top": str(top),
    }
    next_path = "/BusinessPartnerGroups"
    raw_items: list[dict[str, Any]] = []

    async with service_layer_session() as client:
        while next_path:
            response = await client.get(next_path, params=params)
            await _raise_for_error(response)
            payload = response.json()
            raw_items.extend(list(payload.get("value") or []))
            next_link = str(payload.get("odata.nextLink") or payload.get("@odata.nextLink") or "").strip()
            next_path = "/" + next_link.lstrip("/") if next_link else ""
            params = None

    items: list[dict[str, Any]] = []
    for item in raw_items:
        if str(item.get("Type") or "").strip() != "bbpgt_CustomerGroup":
            continue
        items.append(
            {
                "code": int(item.get("Code") or 0),
                "name": str(item.get("Name") or "").strip(),
                "type": str(item.get("Type") or "").strip(),
            }
        )
    return items


async def card_code_exists(card_code: str) -> bool:
    escaped = _escape_odata_literal(card_code.strip())
    async with service_layer_session() as client:
        response = await client.get(f"/BusinessPartners('{escaped}')")
        if response.status_code == 404:
            return False
        await _raise_for_error(response)
        return True


async def get_customer(card_code: str, *, select_fields: str | None = None) -> dict[str, Any]:
    escaped = _escape_odata_literal(card_code.strip())
    params = {"$select": select_fields} if select_fields else None
    async with service_layer_session() as client:
        response = await client.get(f"/BusinessPartners('{escaped}')", params=params)
        await _raise_for_error(response)
        return response.json()


async def find_exact_name_matches(card_name: str, top: int = 5) -> list[dict[str, Any]]:
    cleaned_name = card_name.strip()
    if not cleaned_name:
        return []
    params = {
        "$filter": f"CardType eq '{DEFAULT_CARD_TYPE}' and CardName eq '{_escape_odata_literal(cleaned_name)}'",
        "$select": "CardCode,CardName,CreateDate",
        "$orderby": "CardCode desc",
        "$top": str(top),
    }
    async with service_layer_session() as client:
        response = await client.get("/BusinessPartners", params=params)
        await _raise_for_error(response)
        payload = response.json()
        return list(payload.get("value") or [])


async def create_customer(payload: dict[str, Any]) -> dict[str, Any]:
    async with service_layer_session() as client:
        response = await client.post("/BusinessPartners", json=payload)
        await _raise_for_error(response)
        return response.json()


async def update_customer(card_code: str, payload: dict[str, Any]) -> dict[str, Any]:
    escaped = _escape_odata_literal(card_code.strip())
    async with service_layer_session() as client:
        response = await client.patch(f"/BusinessPartners('{escaped}')", json=payload)
        await _raise_for_error(response)
        refreshed = await client.get(f"/BusinessPartners('{escaped}')")
        await _raise_for_error(refreshed)
        return {
            "status_code": int(response.status_code),
            "customer": refreshed.json(),
        }


async def list_active_sales_persons(top: int = 200) -> list[dict[str, Any]]:
    params: dict[str, str] | None = {
        "$select": "SalesEmployeeCode,SalesEmployeeName,Active,Locked",
        "$top": str(top),
    }
    next_path = "/SalesPersons"
    raw_items: list[dict[str, Any]] = []

    async with service_layer_session() as client:
        while next_path:
            response = await client.get(next_path, params=params)
            await _raise_for_error(response)
            payload = response.json()
            raw_items.extend(list(payload.get("value") or []))
            next_link = str(payload.get("odata.nextLink") or payload.get("@odata.nextLink") or "").strip()
            next_path = "/" + next_link.lstrip("/") if next_link else ""
            params = None

    items: list[dict[str, Any]] = []
    for item in raw_items:
        if str(item.get("Active") or "").upper() != "TYES":
            continue
        items.append(
            {
                "code": int(item.get("SalesEmployeeCode") or 0),
                "name": str(item.get("SalesEmployeeName") or "").strip(),
                "locked": str(item.get("Locked") or "").strip(),
                "active": str(item.get("Active") or "").strip(),
            }
        )
    return items
