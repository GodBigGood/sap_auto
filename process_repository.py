# -*- coding: utf-8 -*-
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from config import (
    PROCESS_LOOKBACK_DAYS,
    PROCESS_PRODUCTION_DB_CONFIG,
    PROCESS_RELATED_LIMIT,
    PROCESS_SEARCH_LIMIT,
    PROCESS_TEST_DB_CONFIG,
)


_RESOLVED_DB_CONFIG: dict[str, Any] | None = None
_RESOLVED_DB_LABEL: str | None = None


def _get_pymysql():
    import pymysql

    return pymysql


def _resolve_db_config() -> dict[str, Any]:
    global _RESOLVED_DB_CONFIG, _RESOLVED_DB_LABEL

    if _RESOLVED_DB_CONFIG is not None:
        return dict(_RESOLVED_DB_CONFIG)

    pymysql = _get_pymysql()
    candidates = (
        ("production", dict(PROCESS_PRODUCTION_DB_CONFIG)),
        ("test", dict(PROCESS_TEST_DB_CONFIG)),
    )
    errors: list[str] = []
    for label, config in candidates:
        try:
            conn = pymysql.connect(
                host=config["host"],
                port=config["port"],
                user=config["user"],
                password=config["password"],
                database=config["db"],
                charset=config["charset"],
                connect_timeout=2,
                read_timeout=2,
                write_timeout=2,
            )
            conn.close()
            _RESOLVED_DB_CONFIG = dict(config)
            _RESOLVED_DB_LABEL = label
            return dict(_RESOLVED_DB_CONFIG)
        except Exception as exc:
            errors.append(f"{label}: {exc}")

    detail = "; ".join(errors) or "no database config"
    raise RuntimeError(f"Unable to connect to process database: {detail}")


def get_database_label() -> str:
    if _RESOLVED_DB_LABEL is not None:
        return _RESOLVED_DB_LABEL
    _resolve_db_config()
    return _RESOLVED_DB_LABEL or "unknown"


def _connect():
    pymysql = _get_pymysql()
    config = _resolve_db_config()
    return pymysql.connect(
        host=config["host"],
        port=config["port"],
        user=config["user"],
        password=config["password"],
        database=config["db"],
        charset=config["charset"],
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )


def _fetchall(sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    conn = _connect()
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _fetchone(sql: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
    rows = _fetchall(sql, params)
    return rows[0] if rows else None


def search_statement_candidates(query: str, limit: int = PROCESS_SEARCH_LIMIT) -> list[dict[str, Any]]:
    cleaned = (query or "").strip()
    if not cleaned:
        return []

    like = f"%{cleaned}%"
    sql = """
        SELECT
            id,
            transaction_date,
            value_date,
            bank_account,
            deposits,
            withdrawal,
            reference,
            customer_code,
            company,
            transaction_remarks,
            is_ts
        FROM sd_statement_m
        WHERE CAST(id AS CHAR) = %s
           OR reference = %s
           OR customer_code = %s
           OR bank_account = %s
           OR company = %s
           OR reference LIKE %s
           OR customer_code LIKE %s
           OR bank_account LIKE %s
           OR company LIKE %s
           OR transaction_remarks LIKE %s
        ORDER BY
            CASE
                WHEN CAST(id AS CHAR) = %s THEN 0
                WHEN reference = %s THEN 1
                WHEN customer_code = %s THEN 2
                WHEN bank_account = %s THEN 3
                ELSE 9
            END,
            transaction_date DESC,
            id DESC
        LIMIT %s
    """
    params = (
        cleaned,
        cleaned,
        cleaned,
        cleaned,
        cleaned,
        like,
        like,
        like,
        like,
        like,
        cleaned,
        cleaned,
        cleaned,
        cleaned,
        limit,
    )
    return _fetchall(sql, params)


def get_statement_by_id(statement_id: int) -> dict[str, Any] | None:
    sql = """
        SELECT
            id,
            transaction_date,
            value_date,
            bank,
            bank_account,
            deposits,
            withdrawal,
            transaction_remarks,
            reference,
            currency_name,
            account_balance,
            is_ts,
            email_address,
            company,
            customer_code
        FROM sd_statement_m
        WHERE id = %s
        LIMIT 1
    """
    return _fetchone(sql, (statement_id,))


def get_customer_info(customer_code: str) -> dict[str, Any] | None:
    if not customer_code:
        return None

    sql = """
        SELECT
            p.bus_part_code,
            p.bus_part_name,
            p.address_code,
            COALESCE(
                NULLIF(TRIM(MAX(c.mobile_phone)), ''),
                NULLIF(TRIM(MAX(c.telephone)), ''),
                NULLIF(TRIM(MAX(p.mobile)), '')
            ) AS mobile_num,
            COALESCE(
                NULLIF(TRIM(MAX(c.email)), ''),
                NULLIF(TRIM(MAX(p.email)), '')
            ) AS email,
            NULLIF(TRIM(MAX(a.address)), '') AS address
        FROM sys_business_part_m p
        LEFT JOIN sys_business_part_t_contact c ON c.business_key = p.business_key
        LEFT JOIN sys_business_part_t_address a ON a.business_key = p.business_key
        WHERE p.bus_part_code = %s
        GROUP BY p.bus_part_code, p.bus_part_name, p.address_code
        LIMIT 1
    """
    return _fetchone(sql, (customer_code,))


def get_bank_mapping_by_virtual_account(bank_account: str) -> dict[str, Any] | None:
    if not bank_account:
        return None

    sql = """
        SELECT
            m.business_key,
            m.subject_code,
            m.remark AS subject_name,
            m.account_no AS real_bank_account,
            m.open_bank AS real_bank_name,
            t1.virtual_account,
            t1.customer_code
        FROM sys_cash_bank m
        INNER JOIN sys_cash_bank_va t1 ON m.business_key = t1.business_key
        WHERE t1.virtual_account = %s
        LIMIT 1
    """
    return _fetchone(sql, (bank_account,))


def get_customer_virtual_accounts(customer_code: str, limit: int = PROCESS_RELATED_LIMIT) -> list[dict[str, Any]]:
    if not customer_code:
        return []

    sql = """
        SELECT
            t1.virtual_account,
            t1.customer_code,
            m.account_no,
            m.subject_code,
            m.remark AS subject_name,
            m.open_bank,
            CAST(m.enabled AS UNSIGNED) AS enabled
        FROM sys_cash_bank_va t1
        INNER JOIN sys_cash_bank m ON m.business_key = t1.business_key
        WHERE t1.customer_code = %s
        ORDER BY t1.virtual_account DESC
        LIMIT %s
    """
    return _fetchall(sql, (customer_code, limit))


def get_related_statements(statement: dict[str, Any], limit: int = PROCESS_RELATED_LIMIT) -> list[dict[str, Any]]:
    statement_id = int(statement.get("id") or 0)
    customer_code = str(statement.get("customer_code") or "").strip()
    reference = str(statement.get("reference") or "").strip()
    bank_account = str(statement.get("bank_account") or "").strip()
    company = str(statement.get("company") or "").strip()
    transaction_date = statement.get("transaction_date")

    related: dict[int, dict[str, Any]] = {}

    def merge(rows: list[dict[str, Any]], relation_type: str):
        for row in rows:
            row_id = int(row.get("id") or 0)
            if row_id == statement_id or row_id <= 0:
                continue
            item = related.setdefault(row_id, dict(row))
            labels = item.setdefault("relation_types", [])
            if relation_type not in labels:
                labels.append(relation_type)

    base_sql = """
        SELECT
            id,
            transaction_date,
            value_date,
            bank_account,
            deposits,
            withdrawal,
            reference,
            customer_code,
            company,
            transaction_remarks,
            is_ts
        FROM sd_statement_m
        WHERE {condition}
        ORDER BY transaction_date DESC, id DESC
        LIMIT %s
    """

    if reference:
        merge(_fetchall(base_sql.format(condition="reference = %s"), (reference, limit)), "same_reference")
    if customer_code:
        merge(_fetchall(base_sql.format(condition="customer_code = %s"), (customer_code, limit)), "same_customer")
    if bank_account:
        merge(_fetchall(base_sql.format(condition="bank_account = %s"), (bank_account, limit)), "same_bank_account")
    if company:
        merge(_fetchall(base_sql.format(condition="company = %s"), (company, limit)), "same_company")

    if transaction_date and customer_code:
        if isinstance(transaction_date, datetime):
            pivot = transaction_date
        else:
            pivot = datetime.strptime(str(transaction_date), "%Y-%m-%d %H:%M:%S")
        date_from = (pivot - timedelta(days=PROCESS_LOOKBACK_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        date_to = (pivot + timedelta(days=PROCESS_LOOKBACK_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        merge(
            _fetchall(
                base_sql.format(condition="transaction_date BETWEEN %s AND %s AND customer_code = %s"),
                (date_from, date_to, customer_code, limit),
            ),
            "same_customer_window",
        )

    ordered = sorted(
        related.values(),
        key=lambda item: (
            0 if "same_reference" in item.get("relation_types", []) else 1,
            str(item.get("transaction_date") or ""),
            int(item.get("id") or 0),
        ),
        reverse=True,
    )
    return ordered[:limit]
