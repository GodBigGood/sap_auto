# -*- coding: utf-8 -*-
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent

APP_TITLE = "SAP运维自动化 / SAP Operations Automation"
APP_SHORT_NAME = "sap_auto"
APP_PASSWORD = "testpwd"

HOST = "0.0.0.0"
PORT = 8010

PROCESS_SEARCH_LIMIT = 12
PROCESS_RELATED_LIMIT = 8
PROCESS_LOOKBACK_DAYS = 30
SAP_LIST_DEFAULT_LIMIT = 24
RESET_PLAN_CANDIDATE_LIMIT = 40
RESET_EXECUTION_CONFIRM_PHRASE = "CONFIRM_RESET"

PROCESS_PRODUCTION_DB_CONFIG = {
    "host": "localhost",
    "port": 3306,
    "user": "Cai",
    "password": "Weilin!@1604",
    "db": "zerocloud_data",
    "charset": "utf8mb4",
}

PROCESS_TEST_DB_CONFIG = {
    "host": "localhost",
    "port": 3306,
    "user": "root",
    "password": "Hy123!@#",
    "db": "zerocloud_data",
    "charset": "utf8mb4",
}

SERVICE_LAYER_BASE_URL = "https://hanab1:50000/b1s/v1"
SERVICE_LAYER_COMPANY_DB = "HY_DB"
SERVICE_LAYER_USERNAME = "manager"
SERVICE_LAYER_PASSWORD = "1111"
SERVICE_LAYER_TIMEOUT_SECONDS = 30.0
SERVICE_LAYER_VERIFY_SSL = False

DEFAULT_REGION = "YOL"
DEFAULT_NUMERIC_WIDTH = 4
DEFAULT_CARD_TYPE = "cCustomer"
DEFAULT_GROUP_CODE = 124
DEFAULT_CURRENCY = "NGN"
DEFAULT_SALES_PERSON_CODE = 56
DEFAULT_PAY_TERMS_GRP_CODE = -1
DEFAULT_PRICE_LIST_NUM = 1
DEFAULT_COUNTRY = "CN"
SYNC_STATUS_CREATE = "S"
SYNC_STATUS_UPDATE = "U"
DEFAULT_U_ZDDZ = "Y"
DEFAULT_U_IS_SYNC = SYNC_STATUS_CREATE
DEFAULT_VALID = "tYES"
DEFAULT_FROZEN = "tNO"

LOG_DIR = BASE_DIR / "log"
ARTIFACT_ROOT = BASE_DIR / "artifacts" / "customer-master"

BLOCK_DURATION_HOURS = 24
