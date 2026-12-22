"""
BloodBridge - Emergency Blood Donation Coordination Platform
Single-file Flask backend supporting both:
  1. AWS Mode (Amazon DynamoDB + Amazon SNS via Boto3 default IAM credential chain)
  2. Local Demo Mode (Persistent JSON datastore in instance/demo_data.json + Local SNS simulator)

Non-secret configuration is loaded strictly from environment variables.
Never hardcode AWS access keys or secret keys.
"""

from __future__ import annotations

import copy
import hmac
import json
import logging
import os
import re
import secrets
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import boto3
    from botocore.config import Config as BotoConfig
    from botocore.exceptions import BotoCoreError, ClientError, EndpointConnectionError, NoCredentialsError

    BOTO3_AVAILABLE = True
except ImportError:  # pragma: no cover
    boto3 = None
    BotoConfig = None
    BotoCoreError = Exception
    ClientError = Exception
    EndpointConnectionError = Exception
    NoCredentialsError = Exception
    BOTO3_AVAILABLE = False

load_dotenv()

# ---------------------------------------------------------------------------
# Logging Configuration
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("BloodBridge")

# ---------------------------------------------------------------------------
# Domain Constants
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
LOCAL_DB_PATH = INSTANCE_DIR / "demo_data.json"

VALID_BLOOD_GROUPS = ("A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-")
VALID_AVAILABILITY = ("Available", "Unavailable", "Cooldown")
VALID_URGENCY = ("Critical", "High", "Standard")
VALID_REQUEST_STATUS = ("Open", "Matched", "Accepted", "Fulfilled", "Cancelled")
COOLDOWN_DAYS = 90

# Recipient blood group -> compatible donor blood groups (RBC compatibility)
RECIPIENT_COMPATIBILITY: dict[str, list[str]] = {
    "O-": ["O-"],
    "O+": ["O+", "O-"],
    "A-": ["A-", "O-"],
    "A+": ["A+", "A-", "O+", "O-"],
    "B-": ["B-", "O-"],
    "B+": ["B+", "B-", "O+", "O-"],
    "AB-": ["AB-", "A-", "B-", "O-"],
    "AB+": ["AB+", "AB-", "A+", "A-", "B+", "B-", "O+", "O-"],
}

# Donor blood group -> recipient blood groups they can donate to
DONOR_COMPATIBILITY: dict[str, list[str]] = {
    "O-": ["O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"],
    "O+": ["O+", "A+", "B+", "AB+"],
    "A-": ["A-", "A+", "AB-", "AB+"],
    "A+": ["A+", "AB+"],
    "B-": ["B-", "B+", "AB-", "AB+"],
    "B+": ["B+", "AB+"],
    "AB-": ["AB-", "AB+"],
    "AB+": ["AB+"],
}

URGENCY_PRIORITY = {"Critical": 0, "High": 1, "Standard": 2}
STATUS_PRIORITY = {"Open": 0, "Matched": 1, "Accepted": 2, "Fulfilled": 3, "Cancelled": 4}

# ---------------------------------------------------------------------------
# Non-Secret AWS & Application Configuration
# ---------------------------------------------------------------------------
CONFIG = {
    "mode": os.getenv("BLOODBRIDGE_MODE", "local").strip().lower(),  # local | aws | auto
    "aws_region": os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "ap-south-1")).strip(),
    "donors_table": os.getenv("DYNAMODB_DONORS_TABLE", "BloodBridge_Donors").strip(),
    "requests_table": os.getenv("DYNAMODB_REQUESTS_TABLE", "BloodBridge_Requests").strip(),
    "hospitals_table": os.getenv("DYNAMODB_HOSPITALS_TABLE", "BloodBridge_Hospitals").strip(),
    "notifications_table": os.getenv("DYNAMODB_NOTIFICATIONS_TABLE", "BloodBridge_Notifications").strip(),
    "sns_topic_arn": os.getenv("SNS_TOPIC_ARN", "").strip(),
    "port": int(os.getenv("PORT", "5000")),
    "debug": os.getenv("FLASK_DEBUG", "false").strip().lower() in ("1", "true", "yes"),
}


# ---------------------------------------------------------------------------
# Utility Helpers
# ---------------------------------------------------------------------------
def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def generate_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:6].upper()}"


def normalize_str(value: Any, max_len: int = 200) -> str:
    if value is None:
        return ""
    return str(value).strip()[:max_len]


def is_valid_email(email: str) -> bool:
    if not email:
        return False
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email))


def is_valid_phone(phone: str) -> bool:
    digits = re.sub(r"\D", "", phone or "")
    return 7 <= len(digits) <= 15


def days_since_date(date_str: str) -> int | None:
    if not date_str:
        return None
    try:
        parsed = date.fromisoformat(date_str[:10])
        delta = (date.today() - parsed).days
        return max(delta, 0)
    except ValueError:
        return None


def enrich_donor(donor: dict[str, Any]) -> dict[str, Any]:
    item = copy.deepcopy(donor)
    days = days_since_date(item.get("last_donation_date", ""))
    item["days_since_donation"] = days
    item["eligible_to_donate"] = days is None or days >= COOLDOWN_DAYS
    item["can_donate_to"] = DONOR_COMPATIBILITY.get(item.get("blood_group", ""), [])
    return item


def rank_compatible_donors(
    blood_group: str,
    city: str,
    donors: list[dict[str, Any]],
    include_compatible: bool = True,
    only_available: bool = True,
) -> list[dict[str, Any]]:
    allowed_groups = RECIPIENT_COMPATIBILITY.get(blood_group, [blood_group]) if include_compatible else [blood_group]
    target_city = city.strip().lower() if city else ""

    matches: list[dict[str, Any]] = []
    for donor in donors:
        if donor.get("blood_group") not in allowed_groups:
            continue
        if only_available and donor.get("availability") != "Available":
            continue

        enriched = enrich_donor(donor)
        exact_group = donor.get("blood_group") == blood_group
        same_city = bool(target_city) and donor.get("city", "").strip().lower() == target_city

        enriched["match_type"] = "Exact" if exact_group else "Compatible"
        enriched["same_city"] = same_city

        if exact_group and same_city:
            score = 0
        elif not exact_group and same_city:
            score = 1
        elif exact_group and not same_city:
            score = 2
        else:
            score = 3
        enriched["_rank"] = (score, 0 if donor.get("availability") == "Available" else 1, donor.get("full_name", ""))
        matches.append(enriched)

    matches.sort(key=lambda d: d["_rank"])
    for item in matches:
        item.pop("_rank", None)
    return matches


def rank_matching_hospitals(
    blood_group: str,
    city: str,
    units_needed: int,
    hospitals: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Find partner hospital blood banks with stock for the requested blood group.
    Prioritizes same-city banks (case-insensitive) and sufficient stock before highest units.
    """
    target_city = city.strip().lower() if city else ""
    matches: list[dict[str, Any]] = []
    for hosp in hospitals:
        stock = hosp.get("blood_stock") or {}
        units_avail = int(stock.get(blood_group, 0))
        if units_avail <= 0:
            continue
        same_city = bool(target_city) and hosp.get("city", "").strip().lower() == target_city
        sufficient = units_avail >= int(units_needed or 1)
        matches.append(
            {
                "hospital_id": hosp["hospital_id"],
                "name": hosp["name"],
                "city": hosp.get("city", ""),
                "phone": hosp.get("phone", ""),
                "blood_group": blood_group,
                "units_available": units_avail,
                "same_city": same_city,
                "sufficient_stock": sufficient,
                "emergency_24x7": bool(hosp.get("emergency_24x7", True)),
            }
        )
    # Prioritize: same city -> sufficient units -> highest available units -> name
    matches.sort(key=lambda m: (0 if m["same_city"] else 1, 0 if m["sufficient_stock"] else 1, -m["units_available"], m["name"]))
    return matches


def to_dynamodb_types(obj: Any) -> Any:
    """Recursively convert floats to Decimal for DynamoDB compatibility."""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: to_dynamodb_types(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_dynamodb_types(v) for v in obj]
    return obj


def from_dynamodb_types(obj: Any) -> Any:
    """Recursively convert DynamoDB Decimal values back to int/float for JSON."""
    if isinstance(obj, Decimal):
        if obj % 1 == 0:
            return int(obj)
        return float(obj)
    if isinstance(obj, dict):
        return {k: from_dynamodb_types(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [from_dynamodb_types(v) for v in obj]
    return obj


def default_seed_data() -> dict[str, Any]:
    now = utc_now_iso()
    return {
        "meta": {"seeded_at": now, "version": "1.0.0", "description": "BloodBridge persistent local demo datastore"},
        "donors": [
            {
                "donor_id": "DNR-1001",
                "full_name": "Aarav Sharma",
                "blood_group": "O-",
                "city": "Mumbai",
                "state": "Maharashtra",
                "phone": "+91-98201-44101",
                "email": "aarav.sharma@example.org",
                "age": 29,
                "weight_kg": 72,
                "availability": "Available",
                "last_donation_date": "2026-07-14",
                "donations_count": 8,
                "verified": True,
                "sns_subscribed": True,
                "created_at": now,
                "updated_at": now,
            },
            {
                "donor_id": "DNR-1002",
                "full_name": "Priya Nair",
                "blood_group": "O+",
                "city": "Bengaluru",
                "state": "Karnataka",
                "phone": "+91-98450-22198",
                "email": "priya.nair@example.org",
                "age": 26,
                "weight_kg": 58,
                "availability": "Available",
                "last_donation_date": "2026-08-20",
                "donations_count": 5,
                "verified": True,
                "sns_subscribed": True,
                "created_at": now,
                "updated_at": now,
            },
        ],
        "hospitals": [
            {
                "hospital_id": "HSP-201",
                "name": "Apex Care Multispeciality Hospital",
                "city": "Mumbai",
                "state": "Maharashtra",
                "address": "14 Linking Road, Bandra West, Mumbai 400050",
                "phone": "+91-22-4012-8800",
                "email": "bloodbank@apexcare-mumbai.example.org",
                "license_no": "MH-BB-2024-0412",
                "emergency_24x7": True,
                "blood_stock": {"A+": 14, "A-": 3, "B+": 11, "B-": 2, "AB+": 6, "AB-": 1, "O+": 18, "O-": 2},
                "created_at": now,
                "updated_at": now,
            }
        ],
        "requests": [],
        "notifications": [],
    }


def format_aws_error(exc: Exception) -> tuple[str, int]:
    if isinstance(exc, NoCredentialsError):
        return (
            "AWS credentials not found. On EC2, attach an IAM Role/Instance Profile with DynamoDB and SNS permissions, "
            "or set BLOODBRIDGE_MODE=local for local demo mode.",
            503,
        )
    if isinstance(exc, ClientError):
        err = exc.response.get("Error", {})
        code = err.get("Code", "ClientError")
        msg = err.get("Message", str(exc))
        status = 503 if code in ("AccessDeniedException", "AccessDenied", "ResourceNotFoundException", "UnrecognizedClientException") else 500
        return (f"AWS service error ({code}): {msg}", status)
    if isinstance(exc, EndpointConnectionError):
        return (f"Unable to reach AWS endpoint in region {CONFIG['aws_region']}. Check network connectivity and region.", 503)
    return (f"AWS error: {exc}", 500)


# ---------------------------------------------------------------------------
# Storage Backends: Local JSON Store vs. Amazon DynamoDB Store
# ---------------------------------------------------------------------------
class LocalJSONStore:
    """Thread-safe persistent JSON datastore stored inside instance/demo_data.json."""

    mode = "local"

    def __init__(self, file_path: Path):
        self.file_path = file_path
        self.lock = threading.RLock()
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.file_path.exists():
            self._write_unsafe(default_seed_data())

    def _read_unsafe(self) -> dict[str, Any]:
        with self.file_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        for key in ("donors", "requests", "hospitals", "notifications"):
            data.setdefault(key, [])
        return data

    def _write_unsafe(self, data: dict[str, Any]) -> None:
        tmp_path = self.file_path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        tmp_path.replace(self.file_path)

    # --- Donors ---
    def list_donors(self) -> list[dict[str, Any]]:
        with self.lock:
            return copy.deepcopy(self._read_unsafe()["donors"])

    def get_donor(self, donor_id: str) -> dict[str, Any] | None:
        with self.lock:
            for item in self._read_unsafe()["donors"]:
                if item["donor_id"] == donor_id:
                    return copy.deepcopy(item)
        return None

    def put_donor(self, donor: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            data = self._read_unsafe()
            donors = data["donors"]
            for idx, existing in enumerate(donors):
                if existing["donor_id"] == donor["donor_id"]:
                    donors[idx] = copy.deepcopy(donor)
                    self._write_unsafe(data)
                    return copy.deepcopy(donor)
            donors.append(copy.deepcopy(donor))
            self._write_unsafe(data)
            return copy.deepcopy(donor)

    def delete_donor(self, donor_id: str) -> bool:
        with self.lock:
            data = self._read_unsafe()
            original_len = len(data["donors"])
            data["donors"] = [d for d in data["donors"] if d["donor_id"] != donor_id]
            if len(data["donors"]) == original_len:
                return False
            self._write_unsafe(data)
            return True

    # --- Blood Requests ---
    def list_requests(self) -> list[dict[str, Any]]:
        with self.lock:
            return copy.deepcopy(self._read_unsafe()["requests"])

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        with self.lock:
            for item in self._read_unsafe()["requests"]:
                if item["request_id"] == request_id:
                    return copy.deepcopy(item)
        return None

    def put_request(self, req: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            data = self._read_unsafe()
            items = data["requests"]
            for idx, existing in enumerate(items):
                if existing["request_id"] == req["request_id"]:
                    items[idx] = copy.deepcopy(req)
                    self._write_unsafe(data)
                    return copy.deepcopy(req)
            items.insert(0, copy.deepcopy(req))
            self._write_unsafe(data)
            return copy.deepcopy(req)

    def delete_request(self, request_id: str) -> bool:
        with self.lock:
            data = self._read_unsafe()
            original_len = len(data["requests"])
            data["requests"] = [r for r in data["requests"] if r["request_id"] != request_id]
            if len(data["requests"]) == original_len:
                return False
            self._write_unsafe(data)
            return True

    # --- Hospitals ---
    def list_hospitals(self) -> list[dict[str, Any]]:
        with self.lock:
            return copy.deepcopy(self._read_unsafe()["hospitals"])

    def get_hospital(self, hospital_id: str) -> dict[str, Any] | None:
        with self.lock:
            for item in self._read_unsafe()["hospitals"]:
                if item["hospital_id"] == hospital_id:
                    return copy.deepcopy(item)
        return None

    def put_hospital(self, hospital: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            data = self._read_unsafe()
            items = data["hospitals"]
            for idx, existing in enumerate(items):
                if existing["hospital_id"] == hospital["hospital_id"]:
                    items[idx] = copy.deepcopy(hospital)
                    self._write_unsafe(data)
                    return copy.deepcopy(hospital)
            items.append(copy.deepcopy(hospital))
            self._write_unsafe(data)
            return copy.deepcopy(hospital)

    def delete_hospital(self, hospital_id: str) -> bool:
        with self.lock:
            data = self._read_unsafe()
            original_len = len(data["hospitals"])
            data["hospitals"] = [h for h in data["hospitals"] if h["hospital_id"] != hospital_id]
            if len(data["hospitals"]) == original_len:
                return False
            self._write_unsafe(data)
            return True

    # --- Notifications ---
    def list_notifications(self) -> list[dict[str, Any]]:
        with self.lock:
            items = copy.deepcopy(self._read_unsafe()["notifications"])
        items.sort(key=lambda n: n.get("created_at", ""), reverse=True)
        return items

    def put_notification(self, notif: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            data = self._read_unsafe()
            data["notifications"].insert(0, copy.deepcopy(notif))
            self._write_unsafe(data)
            return copy.deepcopy(notif)


class DynamoDBStore:
    """
    Amazon DynamoDB datastore using Boto3's default credential provider chain.
    On EC2, credentials come automatically from the attached IAM Instance Profile.
    """

    mode = "aws"

    def __init__(self, region: str, table_names: dict[str, str]):
        if not BOTO3_AVAILABLE:
            raise RuntimeError("Boto3 is not installed. Run pip install -r requirements.txt.")
        boto_cfg = BotoConfig(region_name=region, connect_timeout=4, read_timeout=6, retries={"max_attempts": 2})
        self.resource = boto3.resource("dynamodb", region_name=region, config=boto_cfg)
        self.region = region
        self.table_names = table_names
        self.donors_table = self.resource.Table(table_names["donors"])
        self.requests_table = self.resource.Table(table_names["requests"])
        self.hospitals_table = self.resource.Table(table_names["hospitals"])
        self.notifications_table = self.resource.Table(table_names["notifications"])

    @staticmethod
    def _scan_all(table: Any) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        response = table.scan()
        items.extend(response.get("Items", []))
        while "LastEvaluatedKey" in response:
            response = table.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
            items.extend(response.get("Items", []))
        return [from_dynamodb_types(item) for item in items]

    # --- Donors ---
    def list_donors(self) -> list[dict[str, Any]]:
        return self._scan_all(self.donors_table)

    def get_donor(self, donor_id: str) -> dict[str, Any] | None:
        resp = self.donors_table.get_item(Key={"donor_id": donor_id})
        item = resp.get("Item")
        return from_dynamodb_types(item) if item else None

    def put_donor(self, donor: dict[str, Any]) -> dict[str, Any]:
        self.donors_table.put_item(Item=to_dynamodb_types(donor))
        return copy.deepcopy(donor)

    def delete_donor(self, donor_id: str) -> bool:
        existing = self.get_donor(donor_id)
        if not existing:
            return False
        self.donors_table.delete_item(Key={"donor_id": donor_id})
        return True

    # --- Blood Requests ---
    def list_requests(self) -> list[dict[str, Any]]:
        return self._scan_all(self.requests_table)

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        resp = self.requests_table.get_item(Key={"request_id": request_id})
        item = resp.get("Item")
        return from_dynamodb_types(item) if item else None

    def put_request(self, req: dict[str, Any]) -> dict[str, Any]:
        self.requests_table.put_item(Item=to_dynamodb_types(req))
        return copy.deepcopy(req)

    def delete_request(self, request_id: str) -> bool:
        existing = self.get_request(request_id)
        if not existing:
            return False
        self.requests_table.delete_item(Key={"request_id": request_id})
        return True

    # --- Hospitals ---
    def list_hospitals(self) -> list[dict[str, Any]]:
        return self._scan_all(self.hospitals_table)

    def get_hospital(self, hospital_id: str) -> dict[str, Any] | None:
        resp = self.hospitals_table.get_item(Key={"hospital_id": hospital_id})
        item = resp.get("Item")
        return from_dynamodb_types(item) if item else None

    def put_hospital(self, hospital: dict[str, Any]) -> dict[str, Any]:
        self.hospitals_table.put_item(Item=to_dynamodb_types(hospital))
        return copy.deepcopy(hospital)

    def delete_hospital(self, hospital_id: str) -> bool:
        existing = self.get_hospital(hospital_id)
        if not existing:
            return False
        self.hospitals_table.delete_item(Key={"hospital_id": hospital_id})
        return True

    # --- Notifications ---
    def list_notifications(self) -> list[dict[str, Any]]:
        items = self._scan_all(self.notifications_table)
        items.sort(key=lambda n: n.get("created_at", ""), reverse=True)
        return items

    def put_notification(self, notif: dict[str, Any]) -> dict[str, Any]:
        self.notifications_table.put_item(Item=to_dynamodb_types(notif))
        return copy.deepcopy(notif)


# ---------------------------------------------------------------------------
# Notification Service: Local SNS Simulator vs. Amazon SNS
# ---------------------------------------------------------------------------
class NotificationService:
    def __init__(self, store: LocalJSONStore | DynamoDBStore, mode: str, region: str, topic_arn: str):
        self.store = store
        self.mode = mode
        self.region = region
        self.topic_arn = topic_arn or f"arn:aws:sns:{region}:123456789012:bloodbridge-emergency-alerts"
        self.sns_client = None
        if mode == "aws" and BOTO3_AVAILABLE:
            boto_cfg = BotoConfig(region_name=region, connect_timeout=4, read_timeout=6, retries={"max_attempts": 2})
            self.sns_client = boto3.client("sns", region_name=region, config=boto_cfg)

    def publish(
        self,
        *,
        event_type: str,
        subject: str,
        message: str,
        request_id: str = "",
        donor_id: str = "",
        blood_group: str = "",
        city: str = "",
        recipients_count: int = 0,
    ) -> dict[str, Any]:
        notif_id = generate_id("NTF")
        created_at = utc_now_iso()
        channel = "SNS_LOCAL_SIM"
        status = "SIMULATED"
        sns_message_id = f"sim-msg-{uuid.uuid4().hex[:8]}"

        if self.mode == "aws" and self.sns_client and CONFIG["sns_topic_arn"]:
            try:
                response = self.sns_client.publish(
                    TopicArn=CONFIG["sns_topic_arn"],
                    Subject=subject[:100],
                    Message=message,
                    MessageAttributes={
                        "event_type": {"DataType": "String", "StringValue": event_type},
                        "blood_group": {"DataType": "String", "StringValue": blood_group or "ALL"},
                        "city": {"DataType": "String", "StringValue": city or "ALL"},
                    },
                )
                sns_message_id = response.get("MessageId", sns_message_id)
                channel = "SNS_LIVE"
                status = "SENT"
                logger.info("Published SNS notification %s (%s) -> MessageId=%s", notif_id, event_type, sns_message_id)
            except (ClientError, NoCredentialsError, EndpointConnectionError, BotoCoreError) as exc:
                channel = "SNS_LIVE"
                status = "FAILED"
                logger.error("SNS publish failed for %s: %s", event_type, exc)
                message = f"{message} [SNS Delivery Error: {exc}]"
        else:
            logger.info("[LOCAL SNS SIM] %s | %s | Recipients=%d", event_type, subject, recipients_count)

        record = {
            "notification_id": notif_id,
            "created_at": created_at,
            "event_type": event_type,
            "subject": subject[:140],
            "message": message,
            "channel": channel,
            "topic_arn": self.topic_arn,
            "request_id": request_id,
            "donor_id": donor_id,
            "blood_group": blood_group,
            "city": city,
            "recipients_count": int(recipients_count),
            "sns_message_id": sns_message_id,
            "status": status,
        }
        return self.store.put_notification(record)


# ---------------------------------------------------------------------------
# Runtime Mode Initialization (Clean Separation: AWS vs Local Demo)
# ---------------------------------------------------------------------------
def initialize_services() -> tuple[LocalJSONStore | DynamoDBStore, NotificationService, str, str]:
    requested_mode = CONFIG["mode"]
    aws_reason = ""

    if requested_mode == "aws":
        if not BOTO3_AVAILABLE:
            raise RuntimeError("BLOODBRIDGE_MODE=aws requires boto3 to be installed.")
        store = DynamoDBStore(
            region=CONFIG["aws_region"],
            table_names={
                "donors": CONFIG["donors_table"],
                "requests": CONFIG["requests_table"],
                "hospitals": CONFIG["hospitals_table"],
                "notifications": CONFIG["notifications_table"],
            },
        )
        notifier = NotificationService(store, "aws", CONFIG["aws_region"], CONFIG["sns_topic_arn"])
        logger.info("Running BloodBridge in AWS MODE (Region: %s)", CONFIG["aws_region"])
        return store, notifier, "aws", "Connected to Amazon DynamoDB and Amazon SNS configuration via Boto3 IAM chain."

    if requested_mode == "auto" and BOTO3_AVAILABLE:
        try:
            session = boto3.Session(region_name=CONFIG["aws_region"])
            creds = session.get_credentials()
            if creds is not None:
                # Verify table access with fast timeout before committing to AWS mode
                fast_cfg = BotoConfig(region_name=CONFIG["aws_region"], connect_timeout=2, read_timeout=2, retries={"max_attempts": 1})
                ddb_client = session.client("dynamodb", config=fast_cfg)
                ddb_client.describe_table(TableName=CONFIG["donors_table"])
                store = DynamoDBStore(
                    region=CONFIG["aws_region"],
                    table_names={
                        "donors": CONFIG["donors_table"],
                        "requests": CONFIG["requests_table"],
                        "hospitals": CONFIG["hospitals_table"],
                        "notifications": CONFIG["notifications_table"],
                    },
                )
                notifier = NotificationService(store, "aws", CONFIG["aws_region"], CONFIG["sns_topic_arn"])
                logger.info("Auto-detected AWS DynamoDB & credentials. Running in AWS MODE.")
                return store, notifier, "aws", "Auto-detected active AWS IAM credentials and DynamoDB tables."
            aws_reason = "No AWS credentials detected in default provider chain; using local demo mode."
        except Exception as exc:
            aws_reason = f"AWS auto-detection fell back to local demo mode ({type(exc).__name__})."
    else:
        aws_reason = "BLOODBRIDGE_MODE=local — running with persistent instance/demo_data.json and local SNS simulator."

    store = LocalJSONStore(LOCAL_DB_PATH)
    notifier = NotificationService(store, "local", CONFIG["aws_region"], CONFIG["sns_topic_arn"])
    logger.info("Running BloodBridge in LOCAL DEMO MODE (%s)", LOCAL_DB_PATH)
    return store, notifier, "local", aws_reason


# ---------------------------------------------------------------------------
# Flask App Initialization
# ---------------------------------------------------------------------------
app = Flask(__name__, template_folder="templates", static_folder="static")
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
app.config["JSON_SORT_KEYS"] = False

store, notifier, ACTIVE_MODE, MODE_REASON = initialize_services()

# Session & CSRF Security Configuration (no hardcoded secrets or passwords)
_env_secret = os.getenv("SECRET_KEY", "").strip()
if _env_secret:
    app.secret_key = _env_secret
else:
    app.secret_key = secrets.token_hex(32)
    logger.warning("SECRET_KEY not set; generated ephemeral session key. Set SECRET_KEY in .env for persistent sessions.")

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.getenv(
    "SESSION_COOKIE_SECURE",
    "true" if ACTIVE_MODE == "aws" else "false",
).strip().lower() in ("1", "true", "yes")
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin").strip() or "admin"
_env_pw_hash = os.getenv("ADMIN_PASSWORD_HASH", "").strip()
_env_pw_plain = os.getenv("ADMIN_PASSWORD", "").strip()

if _env_pw_hash:
    ADMIN_PASSWORD_HASH = _env_pw_hash
    ADMIN_AUTH_CONFIGURED = True
elif _env_pw_plain:
    ADMIN_PASSWORD_HASH = generate_password_hash(_env_pw_plain)
    ADMIN_AUTH_CONFIGURED = True
else:
    ADMIN_PASSWORD_HASH = ""
    ADMIN_AUTH_CONFIGURED = False
    logger.warning("Admin login disabled: set ADMIN_PASSWORD_HASH or ADMIN_PASSWORD in .env.")


def get_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def is_admin_logged_in() -> bool:
    return bool(session.get("is_admin") is True and session.get("admin_user"))


def verify_csrf_token(supplied: str | None) -> bool:
    expected = session.get("csrf_token")
    if not expected or not supplied:
        return False
    return hmac.compare_digest(str(expected), str(supplied))


def safe_next_url(target: str | None) -> str:
    if not target:
        return url_for("admin_page")
    cleaned = target.strip()
    if cleaned.startswith("/") and not cleaned.startswith("//") and "\\" not in cleaned:
        return cleaned
    return url_for("admin_page")


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not is_admin_logged_in():
            if request.path.startswith("/api/"):
                return (
                    jsonify(
                        {
                            "ok": False,
                            "error": "Admin login required to perform this action. Please sign in at /login.",
                        }
                    ),
                    401,
                )
            return redirect(url_for("login_page", next=request.full_path.rstrip("?")))
        if request.path.startswith("/api/") and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            csrf_header = request.headers.get("X-CSRF-Token")
            if not verify_csrf_token(csrf_header):
                return jsonify({"ok": False, "error": "Invalid or missing CSRF token. Refresh the page and try again."}), 403
        return fn(*args, **kwargs)

    return wrapper


@app.context_processor
def inject_global_context() -> dict[str, Any]:
    return {
        "active_mode": ACTIVE_MODE,
        "mode_label": "AWS Live Mode" if ACTIVE_MODE == "aws" else "Local Demo Mode",
        "aws_region": CONFIG["aws_region"],
        "blood_groups": VALID_BLOOD_GROUPS,
        "current_year": datetime.now().year,
        "is_admin": is_admin_logged_in(),
        "admin_user": session.get("admin_user", "") if is_admin_logged_in() else "",
        "csrf_token": get_csrf_token(),
    }


@app.errorhandler(404)
def handle_not_found(err: Any):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "API endpoint not found."}), 404
    return render_template("404.html", active_page=""), 404


@app.errorhandler(500)
def handle_server_error(err: Any):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "An unexpected internal server error occurred."}), 500
    return jsonify({"ok": False, "error": "Internal server error."}), 500


@app.errorhandler(ClientError)
@app.errorhandler(NoCredentialsError)
@app.errorhandler(EndpointConnectionError)
def handle_aws_exception(exc: Exception):
    message, status_code = format_aws_error(exc)
    logger.error("Handled AWS error: %s", message)
    return jsonify({"ok": False, "error": message, "mode": ACTIVE_MODE}), status_code


# ---------------------------------------------------------------------------
# Frontend Page Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index_page():
    return render_template("index.html", active_page="dashboard")


@app.route("/donors")
def donors_page():
    return render_template("donors.html", active_page="donors")


@app.route("/requests")
def requests_page():
    return render_template("requests.html", active_page="requests")


@app.route("/requests/<request_id>")
def request_detail_page(request_id: str):
    return render_template("request_detail.html", active_page="requests", request_id=request_id)


@app.route("/hospitals")
def hospitals_page():
    return render_template("hospitals.html", active_page="hospitals")


@app.route("/notifications")
def notifications_page():
    return render_template("notifications.html", active_page="notifications")


@app.route("/login", methods=["GET", "POST"])
def login_page():
    next_url = safe_next_url(request.values.get("next"))
    if request.method == "GET":
        if is_admin_logged_in():
            return redirect(next_url)
        return render_template("login.html", active_page="admin", next_url=next_url, error=None, auth_configured=ADMIN_AUTH_CONFIGURED)

    if not verify_csrf_token(request.form.get("csrf_token")):
        return (
            render_template(
                "login.html",
                active_page="admin",
                next_url=next_url,
                error="Your session expired. Please refresh and try signing in again.",
                auth_configured=ADMIN_AUTH_CONFIGURED,
            ),
            403,
        )

    if not ADMIN_AUTH_CONFIGURED:
        return (
            render_template(
                "login.html",
                active_page="admin",
                next_url=next_url,
                error="Admin authentication is not configured on this server (set ADMIN_PASSWORD_HASH in .env).",
                auth_configured=False,
            ),
            503,
        )

    username = normalize_str(request.form.get("username"), 80)
    password = request.form.get("password") or ""
    user_ok = hmac.compare_digest(username, ADMIN_USERNAME)
    pass_ok = bool(password) and check_password_hash(ADMIN_PASSWORD_HASH, password)

    if not (user_ok and pass_ok):
        logger.warning("Failed admin login attempt for username='%s' from %s", username, request.remote_addr)
        return (
            render_template(
                "login.html",
                active_page="admin",
                next_url=next_url,
                error="Invalid username or password.",
                auth_configured=True,
            ),
            401,
        )

    session.clear()
    session.permanent = True
    session["is_admin"] = True
    session["admin_user"] = ADMIN_USERNAME
    session["csrf_token"] = secrets.token_urlsafe(32)
    logger.info("Admin user '%s' signed in from %s", ADMIN_USERNAME, request.remote_addr)
    return redirect(next_url)


@app.route("/logout", methods=["POST"])
def logout_action():
    if verify_csrf_token(request.form.get("csrf_token")) or not is_admin_logged_in():
        session.clear()
        return redirect(url_for("index_page"))
    return jsonify({"ok": False, "error": "Invalid CSRF token."}), 403


@app.route("/admin")
@admin_required
def admin_page():
    donors = store.list_donors()
    requests_list = store.list_requests()
    hospitals = store.list_hospitals()
    notifications = store.list_notifications()
    summary = {
        "total_donors": len(donors),
        "available_donors": sum(1 for d in donors if d.get("availability") == "Available"),
        "open_requests": sum(1 for r in requests_list if r.get("status") in ("Open", "Matched", "Accepted")),
        "critical_requests": sum(1 for r in requests_list if r.get("status") in ("Open", "Matched", "Accepted") and r.get("urgency") == "Critical"),
        "hospitals": len(hospitals),
        "notifications": len(notifications),
    }
    return render_template("admin.html", active_page="admin", summary=summary)


@app.route("/api/auth/me", methods=["GET"])
def api_auth_me():
    return jsonify(
        {
            "ok": True,
            "is_admin": is_admin_logged_in(),
            "username": session.get("admin_user", "") if is_admin_logged_in() else "",
            "csrf_token": get_csrf_token(),
            "auth_configured": ADMIN_AUTH_CONFIGURED,
        }
    )


# ---------------------------------------------------------------------------
# Health & Dashboard APIs
# ---------------------------------------------------------------------------
@app.route("/api/health", methods=["GET"])
def api_health():
    return jsonify(
        {
            "ok": True,
            "service": "BloodBridge",
            "mode": ACTIVE_MODE,
            "mode_label": "AWS Live Mode" if ACTIVE_MODE == "aws" else "Local Demo Mode",
            "mode_reason": MODE_REASON,
            "aws_region": CONFIG["aws_region"],
            "boto3_available": BOTO3_AVAILABLE,
            "tables": {
                "donors": CONFIG["donors_table"],
                "requests": CONFIG["requests_table"],
                "hospitals": CONFIG["hospitals_table"],
                "notifications": CONFIG["notifications_table"],
            },
            "sns_topic_arn": notifier.topic_arn,
            "local_db_path": str(LOCAL_DB_PATH) if ACTIVE_MODE == "local" else None,
            "timestamp": utc_now_iso(),
        }
    )


@app.route("/api/dashboard", methods=["GET"])
def api_dashboard():
    donors = store.list_donors()
    requests_list = store.list_requests()
    hospitals = store.list_hospitals()
    notifications = store.list_notifications()

    available_donors = [d for d in donors if d.get("availability") == "Available"]
    open_requests = [r for r in requests_list if r.get("status") in ("Open", "Matched", "Accepted")]
    critical_requests = [r for r in open_requests if r.get("urgency") == "Critical"]
    fulfilled_requests = [r for r in requests_list if r.get("status") == "Fulfilled"]
    total_units_fulfilled = sum(int(r.get("units_fulfilled") or r.get("units_needed") or 0) for r in fulfilled_requests)

    # Blood group summary: donors available + hospital stock
    blood_summary = []
    for bg in VALID_BLOOD_GROUPS:
        bg_total = sum(1 for d in donors if d.get("blood_group") == bg)
        bg_avail = sum(1 for d in available_donors if d.get("blood_group") == bg)
        bg_stock = sum(int((h.get("blood_stock") or {}).get(bg, 0)) for h in hospitals)
        bg_open_req = sum(1 for r in open_requests if r.get("blood_group") == bg)
        blood_summary.append(
            {
                "blood_group": bg,
                "donors_total": bg_total,
                "donors_available": bg_avail,
                "stock_units": bg_stock,
                "open_requests": bg_open_req,
                "stock_level": "critical" if bg_stock <= 6 else ("low" if bg_stock <= 14 else "healthy"),
            }
        )

    sorted_requests = sorted(
        requests_list,
        key=lambda r: (
            STATUS_PRIORITY.get(r.get("status", "Open"), 9),
            URGENCY_PRIORITY.get(r.get("urgency", "Standard"), 9),
            r.get("created_at", ""),
        ),
    )

    cities = sorted({d.get("city", "") for d in donors if d.get("city")} | {h.get("city", "") for h in hospitals if h.get("city")})

    return jsonify(
        {
            "ok": True,
            "mode": ACTIVE_MODE,
            "kpis": {
                "total_donors": len(donors),
                "available_donors": len(available_donors),
                "active_requests": len(open_requests),
                "critical_alerts": len(critical_requests),
                "fulfilled_requests": len(fulfilled_requests),
                "units_saved": total_units_fulfilled,
                "partner_hospitals": len(hospitals),
                "notifications_sent": len(notifications),
            },
            "blood_summary": blood_summary,
            "recent_requests": sorted_requests[:6],
            "recent_notifications": notifications[:5],
            "cities": cities,
            "compatibility": RECIPIENT_COMPATIBILITY,
        }
    )


# ---------------------------------------------------------------------------
# Donors CRUD & Emergency Search APIs
# ---------------------------------------------------------------------------
@app.route("/api/donors", methods=["GET"])
def api_list_donors():
    blood_group = normalize_str(request.args.get("blood_group", "")).upper()
    city = normalize_str(request.args.get("city", ""))
    availability = normalize_str(request.args.get("available", ""))
    include_compatible = request.args.get("include_compatible", "false").lower() in ("1", "true", "yes")
    search = normalize_str(request.args.get("search", "")).lower()

    donors = store.list_donors()

    if blood_group and blood_group in VALID_BLOOD_GROUPS:
        only_avail = availability.lower() in ("available", "true", "1")
        result = rank_compatible_donors(
            blood_group=blood_group,
            city=city,
            donors=donors,
            include_compatible=include_compatible,
            only_available=only_avail,
        )
        if availability and availability in VALID_AVAILABILITY:
            result = [d for d in result if d.get("availability") == availability]
    else:
        result = [enrich_donor(d) for d in donors]
        if city:
            result = [d for d in result if city.lower() in d.get("city", "").lower()]
        if availability and availability in VALID_AVAILABILITY:
            result = [d for d in result if d.get("availability") == availability]
        elif availability.lower() in ("true", "1"):
            result = [d for d in result if d.get("availability") == "Available"]
        result.sort(key=lambda d: (0 if d.get("availability") == "Available" else 1, d.get("full_name", "")))

    if search:
        result = [
            d
            for d in result
            if search in d.get("full_name", "").lower()
            or search in d.get("city", "").lower()
            or search in d.get("blood_group", "").lower()
            or search in d.get("donor_id", "").lower()
            or search in d.get("phone", "").lower()
        ]

    # When filtering by city AND blood group, allow showing all cities or strictly matched city
    strict_city = request.args.get("strict_city", "false").lower() in ("1", "true", "yes")
    if strict_city and city:
        result = [d for d in result if city.lower() in d.get("city", "").lower()]

    return jsonify({"ok": True, "count": len(result), "donors": result})


@app.route("/api/donors/<donor_id>", methods=["GET"])
def api_get_donor(donor_id: str):
    donor = store.get_donor(donor_id)
    if not donor:
        return jsonify({"ok": False, "error": f"Donor '{donor_id}' not found."}), 404
    return jsonify({"ok": True, "donor": enrich_donor(donor)})


def validate_donor_payload(payload: dict[str, Any], is_update: bool = False) -> tuple[dict[str, Any] | None, str | None]:
    errors = []
    full_name = normalize_str(payload.get("full_name"), 100)
    blood_group = normalize_str(payload.get("blood_group"), 5).upper()
    city = normalize_str(payload.get("city"), 60)
    state = normalize_str(payload.get("state"), 60)
    phone = normalize_str(payload.get("phone"), 30)
    email = normalize_str(payload.get("email"), 120)
    availability = normalize_str(payload.get("availability") or "Available", 20)
    last_donation_date = normalize_str(payload.get("last_donation_date"), 20)

    if not full_name or len(full_name) < 2:
        errors.append("Full name must be at least 2 characters.")
    if blood_group not in VALID_BLOOD_GROUPS:
        errors.append(f"Blood group must be one of: {', '.join(VALID_BLOOD_GROUPS)}.")
    if not city:
        errors.append("City is required.")
    if not is_valid_phone(phone):
        errors.append("Please provide a valid phone number.")
    if email and not is_valid_email(email):
        errors.append("Please provide a valid email address.")
    if availability not in VALID_AVAILABILITY:
        errors.append(f"Availability must be one of: {', '.join(VALID_AVAILABILITY)}.")

    try:
        age = int(payload.get("age", 25))
        if not (18 <= age <= 65):
            errors.append("Donor age must be between 18 and 65 years.")
    except (TypeError, ValueError):
        errors.append("Age must be a valid number.")
        age = 25

    try:
        weight_kg = int(payload.get("weight_kg", 60))
        if not (45 <= weight_kg <= 200):
            errors.append("Donor weight must be at least 45 kg.")
    except (TypeError, ValueError):
        errors.append("Weight must be a valid number.")
        weight_kg = 60

    try:
        donations_count = max(0, int(payload.get("donations_count", 0)))
    except (TypeError, ValueError):
        donations_count = 0

    if last_donation_date:
        try:
            date.fromisoformat(last_donation_date[:10])
            last_donation_date = last_donation_date[:10]
        except ValueError:
            errors.append("Last donation date must be in YYYY-MM-DD format.")

    if errors:
        return None, " ".join(errors)

    cleaned = {
        "full_name": full_name,
        "blood_group": blood_group,
        "city": city,
        "state": state,
        "phone": phone,
        "email": email,
        "age": age,
        "weight_kg": weight_kg,
        "availability": availability,
        "last_donation_date": last_donation_date,
        "donations_count": donations_count,
        "sns_subscribed": bool(payload.get("sns_subscribed", True)),
    }
    return cleaned, None


@app.route("/api/donors", methods=["POST"])
def api_create_donor():
    payload = request.get_json(silent=True) or {}
    cleaned, error = validate_donor_payload(payload)
    if error:
        return jsonify({"ok": False, "error": error}), 400

    now = utc_now_iso()
    donor = {
        "donor_id": generate_id("DNR"),
        **cleaned,
        "verified": True,
        "created_at": now,
        "updated_at": now,
    }
    saved = store.put_donor(donor)

    notif = None
    if saved.get("sns_subscribed"):
        notif = notifier.publish(
            event_type="DONOR_REGISTERED",
            subject=f"[BloodBridge] Welcome Donor {saved['full_name']} ({saved['blood_group']})",
            message=(
                f"{saved['full_name']} registered as a {saved['blood_group']} blood donor in {saved['city']}. "
                f"Availability: {saved['availability']}. You will be alerted for compatible emergency requests."
            ),
            donor_id=saved["donor_id"],
            blood_group=saved["blood_group"],
            city=saved["city"],
            recipients_count=1,
        )

    return jsonify({"ok": True, "donor": enrich_donor(saved), "notification": notif}), 201


@app.route("/api/donors/<donor_id>", methods=["PUT"])
@admin_required
def api_update_donor(donor_id: str):
    existing = store.get_donor(donor_id)
    if not existing:
        return jsonify({"ok": False, "error": f"Donor '{donor_id}' not found."}), 404

    payload = request.get_json(silent=True) or {}
    merged = {**existing, **payload}
    cleaned, error = validate_donor_payload(merged, is_update=True)
    if error:
        return jsonify({"ok": False, "error": error}), 400

    updated = {
        **existing,
        **cleaned,
        "donor_id": donor_id,
        "updated_at": utc_now_iso(),
    }
    saved = store.put_donor(updated)
    return jsonify({"ok": True, "donor": enrich_donor(saved)})


@app.route("/api/donors/<donor_id>/availability", methods=["PATCH"])
@admin_required
def api_update_donor_availability(donor_id: str):
    existing = store.get_donor(donor_id)
    if not existing:
        return jsonify({"ok": False, "error": f"Donor '{donor_id}' not found."}), 404

    payload = request.get_json(silent=True) or {}
    new_status = normalize_str(payload.get("availability"), 20)
    if new_status not in VALID_AVAILABILITY:
        return jsonify({"ok": False, "error": f"Availability must be one of: {', '.join(VALID_AVAILABILITY)}."}), 400

    existing["availability"] = new_status
    existing["updated_at"] = utc_now_iso()
    saved = store.put_donor(existing)
    return jsonify({"ok": True, "donor": enrich_donor(saved)})


@app.route("/api/donors/<donor_id>", methods=["DELETE"])
@admin_required
def api_delete_donor(donor_id: str):
    deleted = store.delete_donor(donor_id)
    if not deleted:
        return jsonify({"ok": False, "error": f"Donor '{donor_id}' not found."}), 404
    return jsonify({"ok": True, "deleted_id": donor_id})


# ---------------------------------------------------------------------------
# Blood Requests CRUD, Matching & Status Workflow APIs
# ---------------------------------------------------------------------------
@app.route("/api/requests", methods=["GET"])
def api_list_requests():
    status = normalize_str(request.args.get("status", ""))
    urgency = normalize_str(request.args.get("urgency", ""))
    blood_group = normalize_str(request.args.get("blood_group", "")).upper()
    city = normalize_str(request.args.get("city", "")).lower()
    search = normalize_str(request.args.get("search", "")).lower()

    items = store.list_requests()
    hospitals = store.list_hospitals()

    if status and status in VALID_REQUEST_STATUS:
        items = [r for r in items if r.get("status") == status]
    if urgency and urgency in VALID_URGENCY:
        items = [r for r in items if r.get("urgency") == urgency]
    if blood_group and blood_group in VALID_BLOOD_GROUPS:
        items = [r for r in items if r.get("blood_group") == blood_group]
    if city:
        items = [r for r in items if city in r.get("city", "").lower()]
    if search:
        items = [
            r
            for r in items
            if search in r.get("request_id", "").lower()
            or search in r.get("hospital_name", "").lower()
            or search in r.get("patient_ref", "").lower()
            or search in r.get("city", "").lower()
            or search in r.get("blood_group", "").lower()
            or search in r.get("requested_by", "").lower()
        ]

    enriched_items = []
    for r in items:
        bank_matches = rank_matching_hospitals(
            r.get("blood_group", ""),
            r.get("city", ""),
            int(r.get("units_needed", 1)),
            hospitals,
        )
        copy_r = copy.deepcopy(r)
        copy_r["best_bank_match"] = bank_matches[0] if bank_matches else None
        enriched_items.append(copy_r)

    enriched_items.sort(
        key=lambda r: (
            STATUS_PRIORITY.get(r.get("status", "Open"), 9),
            URGENCY_PRIORITY.get(r.get("urgency", "Standard"), 9),
            r.get("created_at", ""),
        )
    )
    return jsonify({"ok": True, "count": len(enriched_items), "requests": enriched_items})


@app.route("/api/requests/<request_id>", methods=["GET"])
def api_get_request(request_id: str):
    req = store.get_request(request_id)
    if not req:
        return jsonify({"ok": False, "error": f"Blood request '{request_id}' not found."}), 404

    all_donors = store.list_donors()
    compatible_donors = rank_compatible_donors(
        blood_group=req["blood_group"],
        city=req["city"],
        donors=all_donors,
        include_compatible=True,
        only_available=False,
    )
    matching_banks = rank_matching_hospitals(
        blood_group=req["blood_group"],
        city=req["city"],
        units_needed=int(req.get("units_needed", 1)),
        hospitals=store.list_hospitals(),
    )
    related_notifications = [n for n in store.list_notifications() if n.get("request_id") == request_id]

    return jsonify(
        {
            "ok": True,
            "request": req,
            "compatible_donors": compatible_donors,
            "matching_banks": matching_banks,
            "notifications": related_notifications,
            "compatible_groups": RECIPIENT_COMPATIBILITY.get(req["blood_group"], [req["blood_group"]]),
        }
    )


def validate_request_payload(payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    errors = []
    patient_ref = normalize_str(payload.get("patient_ref"), 120)
    hospital_id = normalize_str(payload.get("hospital_id"), 40)
    hospital_name = normalize_str(payload.get("hospital_name"), 140)
    requested_by = normalize_str(payload.get("requested_by"), 100)
    blood_group = normalize_str(payload.get("blood_group"), 5).upper()
    city = normalize_str(payload.get("city"), 60)
    urgency = normalize_str(payload.get("urgency") or "High", 20)
    required_by = normalize_str(payload.get("required_by"), 20)
    contact_phone = normalize_str(payload.get("contact_phone"), 30)
    notes = normalize_str(payload.get("notes"), 500)

    if not patient_ref:
        errors.append("Patient reference / ward detail is required.")
    if not hospital_name:
        errors.append("Hospital name is required.")
    if not requested_by:
        errors.append("Requester name is required.")
    if blood_group not in VALID_BLOOD_GROUPS:
        errors.append(f"Blood group must be one of: {', '.join(VALID_BLOOD_GROUPS)}.")
    if not city:
        errors.append("City is required.")
    if urgency not in VALID_URGENCY:
        errors.append(f"Urgency must be one of: {', '.join(VALID_URGENCY)}.")
    if not is_valid_phone(contact_phone):
        errors.append("Valid contact phone number is required.")

    try:
        units_needed = int(payload.get("units_needed", 1))
        if not (1 <= units_needed <= 20):
            errors.append("Units needed must be between 1 and 20.")
    except (TypeError, ValueError):
        errors.append("Units needed must be a valid integer.")
        units_needed = 1

    if required_by:
        try:
            date.fromisoformat(required_by[:10])
            required_by = required_by[:10]
        except ValueError:
            errors.append("Required-by date must be YYYY-MM-DD.")
    else:
        required_by = date.today().isoformat()

    if errors:
        return None, " ".join(errors)

    return {
        "patient_ref": patient_ref,
        "hospital_id": hospital_id,
        "hospital_name": hospital_name,
        "requested_by": requested_by,
        "blood_group": blood_group,
        "units_needed": units_needed,
        "city": city,
        "urgency": urgency,
        "required_by": required_by,
        "contact_phone": contact_phone,
        "notes": notes,
    }, None


@app.route("/api/requests", methods=["POST"])
def api_create_request():
    payload = request.get_json(silent=True) or {}
    cleaned, error = validate_request_payload(payload)
    if error:
        return jsonify({"ok": False, "error": error}), 400

    # Resolve hospital metadata if hospital_id provided
    if cleaned["hospital_id"]:
        hosp = store.get_hospital(cleaned["hospital_id"])
        if hosp and not payload.get("hospital_name"):
            cleaned["hospital_name"] = hosp["name"]

    # Auto-find compatible available donors
    compatible_available = rank_compatible_donors(
        blood_group=cleaned["blood_group"],
        city=cleaned["city"],
        donors=store.list_donors(),
        include_compatible=True,
        only_available=True,
    )
    matched_ids = [d["donor_id"] for d in compatible_available]
    same_city_count = sum(1 for d in compatible_available if d["same_city"])

    now = utc_now_iso()
    initial_status = "Matched" if matched_ids else "Open"
    history = [
        {
            "status": "Open",
            "note": f"{cleaned['urgency']} blood request registered by {cleaned['requested_by']}.",
            "timestamp": now,
        }
    ]
    if matched_ids:
        history.append(
            {
                "status": "Matched",
                "note": f"Auto-matched {len(matched_ids)} compatible available donor(s) ({same_city_count} in {cleaned['city']}).",
                "timestamp": now,
            }
        )

    req_record = {
        "request_id": generate_id("REQ"),
        **cleaned,
        "units_fulfilled": 0,
        "status": initial_status,
        "matched_donor_ids": matched_ids,
        "accepted_donor_id": "",
        "accepted_donor_name": "",
        "status_history": history,
        "created_at": now,
        "updated_at": now,
    }
    saved = store.put_request(req_record)

    # Publish SNS notification for request creation
    created_notif = notifier.publish(
        event_type="REQUEST_CREATED",
        subject=f"[BloodBridge {saved['urgency'].upper()}] {saved['blood_group']} Blood Needed in {saved['city']}",
        message=(
            f"Emergency request {saved['request_id']} at {saved['hospital_name']} needs "
            f"{saved['units_needed']} unit(s) of {saved['blood_group']} blood in {saved['city']} "
            f"by {saved['required_by']}. Contact: {saved['contact_phone']}."
        ),
        request_id=saved["request_id"],
        blood_group=saved["blood_group"],
        city=saved["city"],
        recipients_count=len(matched_ids),
    )

    match_notif = None
    if matched_ids:
        top_names = ", ".join(f"{d['full_name']} ({d['blood_group']}, {d['city']})" for d in compatible_available[:3])
        match_notif = notifier.publish(
            event_type="DONOR_MATCHED",
            subject=f"[BloodBridge] {len(matched_ids)} Compatible Donor(s) Found for {saved['request_id']}",
            message=(
                f"Matching donors identified for {saved['request_id']} ({saved['blood_group']}, {saved['city']}): "
                f"{top_names}."
            ),
            request_id=saved["request_id"],
            donor_id=matched_ids[0],
            blood_group=saved["blood_group"],
            city=saved["city"],
            recipients_count=len(matched_ids),
        )

    return (
        jsonify(
            {
                "ok": True,
                "request": saved,
                "matched_donors": compatible_available,
                "notifications": [n for n in (created_notif, match_notif) if n],
            }
        ),
        201,
    )


@app.route("/api/requests/<request_id>", methods=["PUT"])
@admin_required
def api_update_request(request_id: str):
    existing = store.get_request(request_id)
    if not existing:
        return jsonify({"ok": False, "error": f"Blood request '{request_id}' not found."}), 404

    payload = request.get_json(silent=True) or {}
    merged = {**existing, **payload}
    cleaned, error = validate_request_payload(merged)
    if error:
        return jsonify({"ok": False, "error": error}), 400

    updated = {
        **existing,
        **cleaned,
        "request_id": request_id,
        "updated_at": utc_now_iso(),
    }
    saved = store.put_request(updated)
    return jsonify({"ok": True, "request": saved})


@app.route("/api/requests/<request_id>/match", methods=["POST"])
@admin_required
def api_match_request(request_id: str):
    req = store.get_request(request_id)
    if not req:
        return jsonify({"ok": False, "error": f"Blood request '{request_id}' not found."}), 404

    compatible = rank_compatible_donors(
        blood_group=req["blood_group"],
        city=req["city"],
        donors=store.list_donors(),
        include_compatible=True,
        only_available=True,
    )
    matched_ids = [d["donor_id"] for d in compatible]
    same_city_count = sum(1 for d in compatible if d["same_city"])
    now = utc_now_iso()

    req["matched_donor_ids"] = matched_ids
    req["updated_at"] = now
    if matched_ids and req["status"] == "Open":
        req["status"] = "Matched"
        req.setdefault("status_history", []).append(
            {
                "status": "Matched",
                "note": f"Matched {len(matched_ids)} compatible available donor(s) ({same_city_count} in {req['city']}).",
                "timestamp": now,
            }
        )
    saved = store.put_request(req)

    notif = None
    if matched_ids:
        top_names = ", ".join(f"{d['full_name']} ({d['blood_group']}, {d['city']})" for d in compatible[:3])
        notif = notifier.publish(
            event_type="DONOR_MATCHED",
            subject=f"[BloodBridge] {len(matched_ids)} Matching Donor(s) Found for {request_id}",
            message=f"Compatible available donors for {req['blood_group']} request {request_id} in {req['city']}: {top_names}.",
            request_id=request_id,
            donor_id=matched_ids[0],
            blood_group=req["blood_group"],
            city=req["city"],
            recipients_count=len(matched_ids),
        )

    return jsonify({"ok": True, "request": saved, "matched_donors": compatible, "notification": notif})


@app.route("/api/requests/<request_id>/status", methods=["PATCH"])
@admin_required
def api_update_request_status(request_id: str):
    req = store.get_request(request_id)
    if not req:
        return jsonify({"ok": False, "error": f"Blood request '{request_id}' not found."}), 404

    payload = request.get_json(silent=True) or {}
    new_status = normalize_str(payload.get("status"), 20)
    note = normalize_str(payload.get("note"), 240)
    donor_id = normalize_str(payload.get("donor_id"), 40)
    donor_name = normalize_str(payload.get("donor_name"), 100)

    if new_status not in VALID_REQUEST_STATUS:
        return jsonify({"ok": False, "error": f"Status must be one of: {', '.join(VALID_REQUEST_STATUS)}."}), 400

    now = utc_now_iso()
    if donor_id:
        donor = store.get_donor(donor_id)
        if not donor:
            return jsonify({"ok": False, "error": f"Donor '{donor_id}' not found."}), 404
        req["accepted_donor_id"] = donor["donor_id"]
        req["accepted_donor_name"] = donor["full_name"]
        donor_name = donor["full_name"]
        if donor_id not in req.get("matched_donor_ids", []):
            req.setdefault("matched_donor_ids", []).append(donor_id)
    elif donor_name and new_status == "Accepted":
        req["accepted_donor_name"] = donor_name

    if new_status == "Fulfilled":
        try:
            units_fulfilled = int(payload.get("units_fulfilled", req["units_needed"]))
        except (TypeError, ValueError):
            units_fulfilled = req["units_needed"]
        req["units_fulfilled"] = max(1, units_fulfilled)

        # Update accepted donor's donation history & cooldown state
        accepted_id = req.get("accepted_donor_id")
        if accepted_id:
            donor = store.get_donor(accepted_id)
            if donor:
                donor["donations_count"] = int(donor.get("donations_count", 0)) + 1
                donor["last_donation_date"] = date.today().isoformat()
                donor["availability"] = "Cooldown"
                donor["updated_at"] = now
                store.put_donor(donor)

    default_notes = {
        "Open": "Request reopened for donor matching.",
        "Matched": "Request moved to Matched stage.",
        "Accepted": f"{donor_name or 'A compatible donor'} accepted this blood request.",
        "Fulfilled": f"{req.get('units_fulfilled') or req['units_needed']} unit(s) collected and verified.",
        "Cancelled": "Blood request was cancelled.",
    }
    req["status"] = new_status
    req["updated_at"] = now
    req.setdefault("status_history", []).append(
        {"status": new_status, "note": note or default_notes[new_status], "timestamp": now}
    )
    saved = store.put_request(req)

    # Trigger SNS notification for key lifecycle transitions
    notif = None
    if new_status == "Accepted":
        notif = notifier.publish(
            event_type="REQUEST_ACCEPTED",
            subject=f"[BloodBridge] Donor Accepted {request_id} ({req['blood_group']})",
            message=(
                f"{req.get('accepted_donor_name') or 'A donor'} has accepted emergency request {request_id} "
                f"for {req['hospital_name']} ({req['city']}). Contact coordinator: {req['contact_phone']}."
            ),
            request_id=request_id,
            donor_id=req.get("accepted_donor_id", ""),
            blood_group=req["blood_group"],
            city=req["city"],
            recipients_count=2,
        )
    elif new_status == "Fulfilled":
        notif = notifier.publish(
            event_type="REQUEST_FULFILLED",
            subject=f"[BloodBridge] Request {request_id} Fulfilled ({req['blood_group']})",
            message=(
                f"Blood request {request_id} ({req['units_fulfilled']} unit(s) {req['blood_group']}) at "
                f"{req['hospital_name']}, {req['city']} has been fulfilled. Thank you for saving lives!"
            ),
            request_id=request_id,
            donor_id=req.get("accepted_donor_id", ""),
            blood_group=req["blood_group"],
            city=req["city"],
            recipients_count=2,
        )
    elif new_status == "Cancelled":
        notif = notifier.publish(
            event_type="REQUEST_CANCELLED",
            subject=f"[BloodBridge] Request {request_id} Cancelled",
            message=f"Blood request {request_id} at {req['hospital_name']} ({req['city']}) has been cancelled. {note}".strip(),
            request_id=request_id,
            blood_group=req["blood_group"],
            city=req["city"],
            recipients_count=len(req.get("matched_donor_ids", [])),
        )

    return jsonify({"ok": True, "request": saved, "notification": notif})


@app.route("/api/requests/<request_id>/alert", methods=["POST"])
@admin_required
def api_alert_donors_for_request(request_id: str):
    req = store.get_request(request_id)
    if not req:
        return jsonify({"ok": False, "error": f"Blood request '{request_id}' not found."}), 404

    payload = request.get_json(silent=True) or {}
    donor_id = normalize_str(payload.get("donor_id"), 40)
    custom_message = normalize_str(payload.get("message"), 300)

    if donor_id:
        donor = store.get_donor(donor_id)
        if not donor:
            return jsonify({"ok": False, "error": f"Donor '{donor_id}' not found."}), 404
        subject = f"[BloodBridge URGENT ALERT] {req['blood_group']} Needed for {donor['full_name']}"
        msg = custom_message or (
            f"Urgent call for {donor['full_name']} ({donor['blood_group']}): "
            f"{req['hospital_name']} in {req['city']} needs {req['units_needed']} unit(s) of {req['blood_group']} "
            f"({req['urgency']} urgency) for request {request_id}. Please respond at {req['contact_phone']}."
        )
        notif = notifier.publish(
            event_type="DONOR_ALERT",
            subject=subject,
            message=msg,
            request_id=request_id,
            donor_id=donor_id,
            blood_group=req["blood_group"],
            city=req["city"],
            recipients_count=1,
        )
    else:
        compatible = rank_compatible_donors(req["blood_group"], req["city"], store.list_donors(), True, True)
        count = len(compatible)
        subject = f"[BloodBridge {req['urgency'].upper()}] Alert Sent to {count} Compatible Donor(s)"
        msg = custom_message or (
            f"Emergency broadcast for request {request_id}: {req['units_needed']} unit(s) of {req['blood_group']} "
            f"needed immediately at {req['hospital_name']}, {req['city']}. Contact: {req['contact_phone']}."
        )
        notif = notifier.publish(
            event_type="DONOR_ALERT",
            subject=subject,
            message=msg,
            request_id=request_id,
            blood_group=req["blood_group"],
            city=req["city"],
            recipients_count=count,
        )

    return jsonify({"ok": True, "notification": notif})


@app.route("/api/requests/<request_id>", methods=["DELETE"])
@admin_required
def api_delete_request(request_id: str):
    deleted = store.delete_request(request_id)
    if not deleted:
        return jsonify({"ok": False, "error": f"Blood request '{request_id}' not found."}), 404
    return jsonify({"ok": True, "deleted_id": request_id})


# ---------------------------------------------------------------------------
# Hospitals & Blood Inventory APIs
# ---------------------------------------------------------------------------
@app.route("/api/hospitals", methods=["GET"])
def api_list_hospitals():
    city = normalize_str(request.args.get("city", "")).lower()
    search = normalize_str(request.args.get("search", "")).lower()
    hospitals = store.list_hospitals()

    if city:
        hospitals = [h for h in hospitals if city in h.get("city", "").lower()]
    if search:
        hospitals = [
            h
            for h in hospitals
            if search in h.get("name", "").lower()
            or search in h.get("city", "").lower()
            or search in h.get("license_no", "").lower()
        ]
    hospitals.sort(key=lambda h: h.get("name", ""))
    return jsonify({"ok": True, "count": len(hospitals), "hospitals": hospitals})


@app.route("/api/hospitals/<hospital_id>", methods=["GET"])
def api_get_hospital(hospital_id: str):
    hosp = store.get_hospital(hospital_id)
    if not hosp:
        return jsonify({"ok": False, "error": f"Hospital '{hospital_id}' not found."}), 404
    return jsonify({"ok": True, "hospital": hosp})


@app.route("/api/hospitals", methods=["POST"])
@admin_required
def api_create_hospital():
    payload = request.get_json(silent=True) or {}
    name = normalize_str(payload.get("name"), 140)
    city = normalize_str(payload.get("city"), 60)
    state = normalize_str(payload.get("state"), 60)
    address = normalize_str(payload.get("address"), 220)
    phone = normalize_str(payload.get("phone"), 30)
    email = normalize_str(payload.get("email"), 120)
    license_no = normalize_str(payload.get("license_no"), 50)

    if not name or not city or not is_valid_phone(phone):
        return jsonify({"ok": False, "error": "Hospital name, city, and valid phone number are required."}), 400
    if email and not is_valid_email(email):
        return jsonify({"ok": False, "error": "Invalid email address."}), 400

    raw_stock = payload.get("blood_stock") or {}
    stock = {}
    for bg in VALID_BLOOD_GROUPS:
        try:
            stock[bg] = max(0, int(raw_stock.get(bg, 0)))
        except (TypeError, ValueError):
            stock[bg] = 0

    now = utc_now_iso()
    hosp = {
        "hospital_id": generate_id("HSP"),
        "name": name,
        "city": city,
        "state": state,
        "address": address,
        "phone": phone,
        "email": email,
        "license_no": license_no or f"BB-{uuid.uuid4().hex[:5].upper()}",
        "emergency_24x7": bool(payload.get("emergency_24x7", True)),
        "blood_stock": stock,
        "created_at": now,
        "updated_at": now,
    }
    saved = store.put_hospital(hosp)
    return jsonify({"ok": True, "hospital": saved}), 201


@app.route("/api/hospitals/<hospital_id>", methods=["PUT"])
@admin_required
def api_update_hospital(hospital_id: str):
    existing = store.get_hospital(hospital_id)
    if not existing:
        return jsonify({"ok": False, "error": f"Hospital '{hospital_id}' not found."}), 404

    payload = request.get_json(silent=True) or {}
    name = normalize_str(payload.get("name", existing["name"]), 140)
    city = normalize_str(payload.get("city", existing["city"]), 60)
    phone = normalize_str(payload.get("phone", existing["phone"]), 30)
    if not name or not city or not is_valid_phone(phone):
        return jsonify({"ok": False, "error": "Hospital name, city, and valid phone number are required."}), 400

    stock = copy.deepcopy(existing.get("blood_stock") or {})
    if isinstance(payload.get("blood_stock"), dict):
        for bg in VALID_BLOOD_GROUPS:
            if bg in payload["blood_stock"]:
                try:
                    stock[bg] = max(0, int(payload["blood_stock"][bg]))
                except (TypeError, ValueError):
                    pass

    updated = {
        **existing,
        "name": name,
        "city": city,
        "state": normalize_str(payload.get("state", existing.get("state", "")), 60),
        "address": normalize_str(payload.get("address", existing.get("address", "")), 220),
        "phone": phone,
        "email": normalize_str(payload.get("email", existing.get("email", "")), 120),
        "license_no": normalize_str(payload.get("license_no", existing.get("license_no", "")), 50),
        "emergency_24x7": bool(payload.get("emergency_24x7", existing.get("emergency_24x7", True))),
        "blood_stock": stock,
        "updated_at": utc_now_iso(),
    }
    saved = store.put_hospital(updated)
    return jsonify({"ok": True, "hospital": saved})


@app.route("/api/hospitals/<hospital_id>/stock", methods=["PATCH"])
@admin_required
def api_update_hospital_stock(hospital_id: str):
    existing = store.get_hospital(hospital_id)
    if not existing:
        return jsonify({"ok": False, "error": f"Hospital '{hospital_id}' not found."}), 404

    payload = request.get_json(silent=True) or {}
    blood_group = normalize_str(payload.get("blood_group"), 5).upper()
    if blood_group not in VALID_BLOOD_GROUPS:
        return jsonify({"ok": False, "error": f"Blood group must be one of: {', '.join(VALID_BLOOD_GROUPS)}."}), 400

    stock = copy.deepcopy(existing.get("blood_stock") or {bg: 0 for bg in VALID_BLOOD_GROUPS})
    if "delta" in payload:
        try:
            delta = int(payload["delta"])
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "delta must be an integer."}), 400
        stock[blood_group] = max(0, int(stock.get(blood_group, 0)) + delta)
    elif "units" in payload:
        try:
            units = int(payload["units"])
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "units must be an integer."}), 400
        stock[blood_group] = max(0, units)
    else:
        return jsonify({"ok": False, "error": "Provide either 'units' or 'delta'."}), 400

    existing["blood_stock"] = stock
    existing["updated_at"] = utc_now_iso()
    saved = store.put_hospital(existing)
    return jsonify({"ok": True, "hospital": saved})


@app.route("/api/hospitals/<hospital_id>", methods=["DELETE"])
@admin_required
def api_delete_hospital(hospital_id: str):
    deleted = store.delete_hospital(hospital_id)
    if not deleted:
        return jsonify({"ok": False, "error": f"Hospital '{hospital_id}' not found."}), 404
    return jsonify({"ok": True, "deleted_id": hospital_id})


# ---------------------------------------------------------------------------
# SNS Notifications APIs
# ---------------------------------------------------------------------------
@app.route("/api/notifications", methods=["GET"])
def api_list_notifications():
    event_type = normalize_str(request.args.get("event_type", "")).upper()
    request_id = normalize_str(request.args.get("request_id", ""))
    try:
        limit = min(200, max(1, int(request.args.get("limit", 100))))
    except ValueError:
        limit = 100

    items = store.list_notifications()
    if event_type:
        items = [n for n in items if n.get("event_type", "").upper() == event_type]
    if request_id:
        items = [n for n in items if n.get("request_id") == request_id]

    return jsonify(
        {
            "ok": True,
            "mode": ACTIVE_MODE,
            "topic_arn": notifier.topic_arn,
            "count": len(items),
            "notifications": items[:limit],
        }
    )


@app.route("/api/notifications/test", methods=["POST"])
@admin_required
def api_send_test_notification():
    payload = request.get_json(silent=True) or {}
    blood_group = normalize_str(payload.get("blood_group", "O-"), 5).upper()
    city = normalize_str(payload.get("city", "Mumbai"), 60) or "All Cities"
    subject = normalize_str(
        payload.get("subject") or f"[BloodBridge ALERT] Emergency {blood_group} Drive in {city}",
        120,
    )
    message = normalize_str(
        payload.get("message")
        or f"Urgent blood donation appeal for {blood_group} donors in {city}. Please respond via BloodBridge.",
        400,
    )

    matching = rank_compatible_donors(
        blood_group=blood_group if blood_group in VALID_BLOOD_GROUPS else "O-",
        city=city if city != "All Cities" else "",
        donors=store.list_donors(),
        include_compatible=True,
        only_available=True,
    )

    notif = notifier.publish(
        event_type="EMERGENCY_BROADCAST",
        subject=subject,
        message=message,
        blood_group=blood_group if blood_group in VALID_BLOOD_GROUPS else "ALL",
        city=city,
        recipients_count=len(matching),
    )
    return jsonify({"ok": True, "notification": notif, "matched_recipients": len(matching)}), 201


if __name__ == "__main__":
    logger.info("Starting BloodBridge on http://127.0.0.1:%d (Mode: %s)", CONFIG["port"], ACTIVE_MODE)
    app.run(host="127.0.0.1", port=CONFIG["port"], debug=CONFIG["debug"])
