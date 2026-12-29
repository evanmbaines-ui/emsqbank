#!/usr/bin/env python3
"""EMSqbank practice and community review server."""

from __future__ import annotations

from . import community

import base64
import hashlib
import hmac
import json
import mimetypes
import os
import secrets
import smtplib
import threading
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse


BETA_WEB = Path(__file__).resolve().parent
WEB_ROOT = BETA_WEB.parent
PROJECT_ROOT = WEB_ROOT.parent
DATA_ROOT = Path(os.environ.get("EMS_QBANK_DATA_ROOT", str(WEB_ROOT / "server_data"))).expanduser()
if not DATA_ROOT.is_absolute():
    DATA_ROOT = PROJECT_ROOT / DATA_ROOT
DATA_ROOT = DATA_ROOT / "learner-beta"
DEFAULT_SOURCE = (
    PROJECT_ROOT
    / "outputs"
    / "ems_locked_priority_superset_100_20260704"
    / "ems_locked_priority_superset_100_items.json"
)
SEED_QUESTION_BANK_FILE = WEB_ROOT / "seed_data" / "question_bank.json"
CORE_CONTENT_OUTLINE_FILE = WEB_ROOT / "seed_data" / "core_content_outline.json"
QUESTION_CONTENT_MIGRATION_DIR = WEB_ROOT / "migrations"

USERS_FILE = DATA_ROOT / "users.json"
SESSIONS_FILE = DATA_ROOT / "sessions.json"
QUESTION_BANK_FILE = DATA_ROOT / "question_bank.json"
COMMUNITY_FILE = DATA_ROOT / "community_votes.json"
REVIEWS_FILE = DATA_ROOT / "reviews.json"
LEARNER_FILE = DATA_ROOT / "learner_progress.json"
LEARNER_FLAGS_FILE = DATA_ROOT / "learner_flags.json"
PASSWORD_RESETS_FILE = DATA_ROOT / "password_resets.json"
SECRET_FILE = DATA_ROOT / "server_secret.txt"
ADMIN_TOKEN_FILE = DATA_ROOT / "admin_token.txt"
RUNTIME_CONFIG_FILE = DATA_ROOT / "runtime_config.json"
CONTENT_MIGRATION_LEDGER_FILE = DATA_ROOT / "content_migrations.json"
AUDIT_LOG_FILE = DATA_ROOT / "lifecycle_audit_log.jsonl"
INTAKE_MANIFEST_DIR = DATA_ROOT / "intake_manifests"

VALID_POOL_STATES = {"voting", "accepted", "rejected", "paused", "retired"}
CLOSED_POOL_STATES = {"accepted", "rejected", "retired"}
VALID_EVALUATION_MODES = {"sandbox", "beta", "live"}
LIVE_EVALUATION_ENVS = {"live", "production", "prod"}
BETA_EVALUATION_ENVS = {"beta", "beta_test", "beta-test", "betatest", "staging", "prelive", "pre-live", "pilot"}
EVALUATION_ENV = "beta"


def evaluation_mode_for_env(environment: str) -> str:
    environment = str(environment or "").strip().lower()
    if environment in LIVE_EVALUATION_ENVS:
        return "live"
    if environment in BETA_EVALUATION_ENVS:
        return "beta"
    return "sandbox"


EVALUATION_MODE = evaluation_mode_for_env(EVALUATION_ENV)
LIVE_EVALUATION = EVALUATION_MODE == "live"
BETA_EVALUATION = EVALUATION_MODE == "beta"
PASSWORD_RESET_MINUTES = int(os.environ.get("EMS_QBANK_PASSWORD_RESET_MINUTES", "30"))

# The host supplies the invitation codes, without exposing them in client files.
ACCESS_CODES = frozenset()

TOPIC_GROUP_LABELS = {
    "1.1": "Medical Oversight",
    "1.2": "EMS Systems",
    "1.3": "EMS Personnel",
    "1.4": "EMS System Management",
    "1.5": "Crisis and Emergency Risk Communication",
    "2.1": "Resuscitation",
    "2.2": "Trauma",
    "2.3": "Medical Emergencies",
    "2.4": "Special Clinical Considerations",
    "3.1": "Quality Management",
    "3.2": "Research",
    "4.1": "Disaster Management",
    "4.2": "Mass Gathering",
    "4.3": "Fireground Operations",
    "4.4": "Tactical",
    "4.5": "Technical Rescue and Urban Search and Rescue",
    "4.6": "Wilderness",
    "4.7": "Mobile Integrated Healthcare / Community Paramedicine",
}

DATA_LOCK = threading.RLock()
_CORE_CONTENT_OUTLINE: dict[str, str] | None = None


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def ensure_data_root() -> None:
    DATA_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    INTAKE_MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
    if not SECRET_FILE.exists():
        SECRET_FILE.write_text(secrets.token_urlsafe(48) + "\n")


def secret() -> str:
    ensure_data_root()
    return SECRET_FILE.read_text().strip()


def admin_token() -> str:
    ensure_data_root()
    # Only used by isolated tests and standalone batch tools. Mounted requests
    # delegate the check to the existing site's administrator authenticator.
    if not ADMIN_TOKEN_FILE.exists():
        ADMIN_TOKEN_FILE.write_text(secrets.token_urlsafe(24) + "\n")
    return ADMIN_TOKEN_FILE.read_text().strip()


def load_json(path: Path, fallback):
    if not path.exists():
        return fallback
    # Never replace a malformed existing data file with a new empty store.
    return json.loads(path.read_text())


def save_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def evaluation_env_for_mode(mode: str) -> str:
    mode = str(mode or "").strip().lower()
    if mode == "live":
        return "production"
    if mode == "beta":
        return "beta"
    return "sandbox"


def runtime_config() -> dict:
    ensure_data_root()
    return load_json(RUNTIME_CONFIG_FILE, {})


def current_evaluation_environment() -> tuple[str, str, str]:
    config = runtime_config()
    mode = str(config.get("evaluation_mode", "")).strip().lower()
    if mode in VALID_EVALUATION_MODES:
        return evaluation_env_for_mode(mode), mode, "admin_config"
    return EVALUATION_ENV, EVALUATION_MODE, "environment"


def current_evaluation_payload() -> dict:
    evaluation_env, evaluation_mode, source = current_evaluation_environment()
    live_evaluation = evaluation_mode == "live"
    notes = {mode: f"Community votes and review decisions are separate in each mode. Current mode is {mode}."
             for mode in VALID_EVALUATION_MODES}
    return {
        "community_votes_isolated_by_mode": True,
        "evaluation_env": evaluation_env,
        "evaluation_mode": evaluation_mode,
        "evaluation_source": source,
        "live_evaluation": live_evaluation,
        "beta_evaluation": evaluation_mode == "beta",
        "legacy_counts_toward_decision": live_evaluation,
        "password_reset_email_configured": smtp_configured(),
        "decision_note": notes[evaluation_mode],
    }


def set_runtime_evaluation_mode(mode: str, actor: str = "admin") -> dict:
    mode = str(mode or "").strip().lower()
    if mode not in VALID_EVALUATION_MODES:
        raise ValueError("Invalid evaluation mode.")
    before = current_evaluation_payload()
    save_json(
        RUNTIME_CONFIG_FILE,
        {
            "evaluation_mode": mode,
            "evaluation_env": evaluation_env_for_mode(mode),
            "updated_at": utc_now(),
            "updated_by": actor,
        },
    )
    after = current_evaluation_payload()
    append_audit_event(
        "evaluation_mode_changed",
        actor=actor,
        previous_mode=before.get("evaluation_mode"),
        previous_env=before.get("evaluation_env"),
        new_mode=after.get("evaluation_mode"),
        new_env=after.get("evaluation_env"),
        community_votes_isolated_by_mode=True,
    )
    return after


def relative_project_path(path: Path) -> str:
    resolved = path.resolve()
    if PROJECT_ROOT in resolved.parents or resolved == PROJECT_ROOT:
        return str(resolved.relative_to(PROJECT_ROOT))
    return str(resolved)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def slugify(value: str) -> str:
    cleaned = "".join(char.lower() if char.isalnum() else "_" for char in str(value or "batch"))
    return "_".join(part for part in cleaned.split("_") if part) or "batch"


def append_audit_event(event_type: str, **fields) -> dict:
    ensure_data_root()
    event = {
        "event_id": secrets.token_hex(8),
        "event_type": event_type,
        "event_at": utc_now(),
        **fields,
    }
    with AUDIT_LOG_FILE.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, sort_keys=True) + "\n")
    return event


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def email_digest(email: str) -> str:
    return hmac.new(secret().encode("utf-8"), normalize_email(email).encode("utf-8"), hashlib.sha256).hexdigest()


def password_hash(password: str, salt: str) -> str:
    material = (secret() + "\n" + password).encode("utf-8")
    digest = hashlib.pbkdf2_hmac("sha256", material, bytes.fromhex(salt), 220_000)
    return digest.hex()


def token_digest(token: str) -> str:
    return hmac.new(secret().encode("utf-8"), str(token or "").strip().encode("utf-8"), hashlib.sha256).hexdigest()


def contact_email_keystream(nonce: bytes, length: int) -> bytes:
    chunks = []
    counter = 0
    key = secret().encode("utf-8")
    while sum(len(chunk) for chunk in chunks) < length:
        chunks.append(hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest())
        counter += 1
    return b"".join(chunks)[:length]


def encrypt_contact_email(email: str) -> str:
    normalized = normalize_email(email)
    if not normalized:
        return ""
    nonce = secrets.token_bytes(16)
    data = normalized.encode("utf-8")
    stream = contact_email_keystream(nonce, len(data))
    encrypted = bytes(left ^ right for left, right in zip(data, stream))
    return f"v1:{nonce.hex()}:{base64.urlsafe_b64encode(encrypted).decode('ascii')}"


def decrypt_contact_email(value: str) -> str:
    value = str(value or "")
    if not value:
        return ""
    if value.startswith("plain:"):
        return normalize_email(value.removeprefix("plain:"))
    try:
        version, nonce_hex, encoded = value.split(":", 2)
        if version != "v1":
            return ""
        nonce = bytes.fromhex(nonce_hex)
        encrypted = base64.urlsafe_b64decode(encoded.encode("ascii"))
        stream = contact_email_keystream(nonce, len(encrypted))
        return normalize_email(bytes(left ^ right for left, right in zip(encrypted, stream)).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return ""


def set_user_contact_email(user: dict, email: str) -> bool:
    email = normalize_email(email)
    if not email or "@" not in email:
        return False
    if decrypt_contact_email(user.get("contact_email_encrypted", "")) == email:
        return False
    user["contact_email_encrypted"] = encrypt_contact_email(email)
    user["contact_email_updated_at"] = utc_now()
    return True


def contact_email_for_user(user: dict) -> str:
    return decrypt_contact_email(user.get("contact_email_encrypted", ""))


def parse_utc(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def password_reset_expires_at() -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=PASSWORD_RESET_MINUTES)).replace(microsecond=0).isoformat()


def prune_password_resets(resets: dict) -> bool:
    changed = False
    now = datetime.now(timezone.utc)
    reset_map = resets.setdefault("resets", {})
    for digest, record in list(reset_map.items()):
        expires = parse_utc(record.get("expires_at", ""))
        if record.get("used_at") or (expires and expires < now):
            reset_map.pop(digest, None)
            changed = True
    return changed


def smtp_configured() -> bool:
    return bool(os.environ.get("EMS_QBANK_SMTP_HOST") and os.environ.get("EMS_QBANK_MAIL_FROM"))


def password_reset_base_url() -> str:
    parsed = urlparse(os.environ.get("EMS_QBANK_PASSWORD_RESET_BASE_URL") or "https://emsqbank.com/")
    return parsed._replace(path="/beta/", query="", params="", fragment="").geturl()


def password_reset_link(reset_code: str) -> str:
    base_url = password_reset_base_url()
    separator = "&" if "#" in base_url else "#"
    return f"{base_url}{separator}reset_code={quote(reset_code, safe='')}"


def send_email_message(message: EmailMessage) -> bool:
    host = os.environ["EMS_QBANK_SMTP_HOST"]
    port = int(os.environ.get("EMS_QBANK_SMTP_PORT", "587"))
    username = os.environ.get("EMS_QBANK_SMTP_USER", "")
    password = os.environ.get("EMS_QBANK_SMTP_PASSWORD", "")
    use_ssl = os.environ.get("EMS_QBANK_SMTP_SSL", "").strip().lower() in {"1", "true", "yes"} or port == 465
    default_starttls = "0" if use_ssl else "1"
    use_starttls = os.environ.get("EMS_QBANK_SMTP_STARTTLS", default_starttls).strip().lower() not in {"0", "false", "no"}
    timeout = int(os.environ.get("EMS_QBANK_SMTP_TIMEOUT", "20"))
    smtp_class = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
    with smtp_class(host, port, timeout=timeout) as smtp:
        if use_starttls and not use_ssl:
            smtp.starttls()
        if username:
            smtp.login(username, password)
        smtp.send_message(message)
    return True


def send_password_reset_email(email: str, reset_code: str) -> bool:
    if not smtp_configured():
        return False
    reset_url = password_reset_link(reset_code)
    message = EmailMessage()
    message["From"] = os.environ["EMS_QBANK_MAIL_FROM"]
    message["To"] = email
    message["Subject"] = "EMSqbank beta password reset code"
    reply_to = os.environ.get("EMS_QBANK_MAIL_REPLY_TO", "").strip()
    if reply_to:
        message["Reply-To"] = reply_to
    message.set_content(
        "\n".join(
            [
                "A password reset was requested for your EMSqbank beta account.",
                "",
                f"Reset code: {reset_code}",
                f"This code expires in {PASSWORD_RESET_MINUTES} minutes.",
                "",
                "Use this link to set a new password:",
                reset_url,
                "",
                "You can also enter the code on the EMSqbank beta password reset page.",
                "",
                "If you did not request this, you can ignore this message.",
            ]
        )
    )
    return send_email_message(message)


def new_anonymous_id(users: dict) -> str:
    existing = {user.get("anonymous_user_id") for user in users.get("users", {}).values()}
    while True:
        candidate = "ANON-" + secrets.token_hex(5).upper()
        if candidate not in existing:
            return candidate


def question_content_hash(item: dict) -> str:
    payload = {
        "stem": item.get("stem", ""),
        "options": item.get("options", {}),
        "answer": item.get("answer", ""),
        "rationale": item.get("rationale", ""),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def topic_group_code_for_question(question: dict) -> str:
    code = str(question.get("content_id") or question.get("core_content_code") or "").strip()
    parts = [part for part in code.split(".") if part]
    if len(parts) >= 2:
        return ".".join(parts[:2])
    if parts:
        return parts[0]
    return ""


def topic_group_for_question(question: dict) -> str:
    code = topic_group_code_for_question(question)
    if code in TOPIC_GROUP_LABELS:
        return TOPIC_GROUP_LABELS[code]
    existing = str(question.get("topic_group") or "").strip()
    if existing in TOPIC_GROUP_LABELS:
        return TOPIC_GROUP_LABELS[existing]
    if existing and existing != code:
        return existing
    return str(question.get("domain") or "Unassigned")


def core_content_outline() -> dict[str, str]:
    global _CORE_CONTENT_OUTLINE
    if _CORE_CONTENT_OUTLINE is None:
        data = load_json(CORE_CONTENT_OUTLINE_FILE, {"rows": []})
        _CORE_CONTENT_OUTLINE = {
            str(row.get("code", "")).strip(): str(row.get("title", "")).strip()
            for row in data.get("rows", [])
            if str(row.get("code", "")).strip() and str(row.get("title", "")).strip()
        }
    return _CORE_CONTENT_OUTLINE


def core_content_path_for_question(question: dict) -> list[dict]:
    code = str(question.get("content_id") or question.get("core_content_code") or "").strip()
    parts = [part for part in code.split(".") if part]
    if not parts:
        return []

    candidate_codes: list[str] = []
    if len(parts) >= 1:
        candidate_codes.append(f"{parts[0]}.0")
    for depth in range(2, len(parts) + 1):
        candidate_codes.append(".".join(parts[:depth]))

    fallback_titles = {
        f"{parts[0]}.0": str(question.get("domain") or "").strip(),
        topic_group_code_for_question(question): topic_group_for_question(question),
        code: str(question.get("topic") or "").strip(),
    }
    outline = core_content_outline()
    path = []
    seen = set()
    for candidate_code in candidate_codes:
        if candidate_code in seen:
            continue
        seen.add(candidate_code)
        title = outline.get(candidate_code) or fallback_titles.get(candidate_code, "")
        if title:
            path.append({"code": candidate_code, "title": title})
    return path


def concept_key_for_question(question: dict) -> str:
    """Stable production key for the tested concept behind a question record."""
    for field in ("concept_key", "job_id", "map_row_id", "question_id"):
        value = str(question.get(field, "") or "").strip()
        if value:
            return value
    code = str(question.get("content_id") or question.get("core_content_code") or "").strip()
    title = slugify(question.get("title", ""))
    if code and title:
        return f"{code}::{title}"
    return str(question.get("record_id") or "").strip()


def normalize_question(item: dict, index: int, source_label: str) -> dict:
    base_id = (
        item.get("question_id")
        or item.get("superset_id")
        or item.get("pilot_id")
        or f"{source_label}-{index + 1}"
    )
    number = (
        item.get("superset_question_number")
        or item.get("question_number")
        or item.get("pilot_question_number")
        or index + 1
    )
    options = item.get("options") or {}
    return {
        "record_id": str(base_id),
        "question_id": item.get("question_id") or str(base_id),
        "concept_key": concept_key_for_question(item),
        "map_row_id": item.get("map_row_id", ""),
        "source_label": source_label,
        "source_question_number": number,
        "job_id": item.get("job_id", ""),
        "content_id": item.get("content_id", ""),
        "core_content_code": item.get("core_content_code", ""),
        "domain": item.get("domain", "Unassigned"),
        "topic": item.get("topic", ""),
        "topic_group_code": topic_group_code_for_question(item),
        "topic_group": topic_group_for_question(item),
        "answer": item.get("answer", ""),
        "title": item.get("title", f"Question {number}"),
        "stem": item.get("stem", ""),
        "options": {key: options.get(key, "") for key in sorted(options.keys())},
        "rationale": item.get("rationale", ""),
        "citation": item.get("citation", ""),
        "coverage_tags": item.get("coverage_tags", {}) if isinstance(item.get("coverage_tags", {}), dict) else {},
        "content_hash": question_content_hash(item),
        "pool_state": "voting",
        "decision_reason": "",
        "added_at": utc_now(),
        "closed_at": "",
    }


def validate_question_item(item: dict, index: int) -> list[str]:
    prefix = f"item {index + 1}"
    errors = []
    if not isinstance(item, dict):
        return [f"{prefix}: item must be an object"]
    if not str(item.get("stem", "")).strip():
        errors.append(f"{prefix}: missing stem")
    options = item.get("options")
    if not isinstance(options, dict) or len(options) < 2:
        errors.append(f"{prefix}: options must be an object with at least 2 options")
    else:
        answer = str(item.get("answer", ""))
        if not answer:
            errors.append(f"{prefix}: missing answer")
        elif answer not in {str(key) for key in options.keys()}:
            errors.append(f"{prefix}: answer {answer!r} is not one of the option keys")
    if not (item.get("question_id") or item.get("superset_id") or item.get("pilot_id")):
        errors.append(f"{prefix}: missing stable question_id/superset_id/pilot_id")
    if not (item.get("content_id") or item.get("core_content_code")):
        errors.append(f"{prefix}: missing content_id/core_content_code")
    if item.get("coverage_tags") is not None and not isinstance(item.get("coverage_tags"), dict):
        errors.append(f"{prefix}: coverage_tags must be an object when present")
    return errors


def state_history_entry(
    event_type: str,
    old_state: str,
    new_state: str,
    reason: str,
    actor: str,
    event_at: str | None = None,
    metadata: dict | None = None,
) -> dict:
    return {
        "event_type": event_type,
        "event_at": event_at or utc_now(),
        "actor": actor,
        "from_state": old_state,
        "to_state": new_state,
        "reason": reason,
        "metadata": metadata or {},
    }


def apply_question_state(question: dict, new_state: str, reason: str, actor: str, metadata: dict | None = None) -> dict:
    if new_state not in VALID_POOL_STATES:
        raise ValueError(f"Invalid pool state: {new_state}")
    old_state = str(question.get("pool_state", ""))
    changed_at = utc_now()
    question["pool_state"] = new_state
    question["decision_reason"] = reason
    question["closed_at"] = changed_at if new_state in CLOSED_POOL_STATES else ""
    question.setdefault("state_history", []).append(
        state_history_entry("state_changed", old_state, new_state, reason, actor, changed_at, metadata)
    )
    append_audit_event(
        "question_state_changed",
        actor=actor,
        record_id=question.get("record_id", ""),
        question_id=question.get("question_id", ""),
        from_state=old_state,
        to_state=new_state,
        reason=reason,
        metadata=metadata or {},
    )
    return question


def import_questions_from_file(
    source_path: Path,
    source_label: str,
    activate: bool = True,
    batch_id: str = "",
    notes: str = "",
    actor: str = "cli",
) -> dict:
    resolved = source_path.resolve()
    if PROJECT_ROOT not in resolved.parents and resolved != PROJECT_ROOT:
        raise ValueError("Question source must be inside the project folder.")
    raw = json.loads(resolved.read_text())
    return import_question_rows(
        raw, source_label, activate, batch_id, notes, actor,
        source_hash=file_sha256(resolved), source_rel=relative_project_path(resolved),
    )


def import_question_rows(
    raw: list, source_label: str, activate: bool, batch_id: str, notes: str, actor: str,
    *, source_hash: str, source_rel: str,
) -> dict:
    if not isinstance(raw, list):
        raise ValueError("Question source must be a JSON list.")
    validation_errors = []
    for index, item in enumerate(raw):
        validation_errors.extend(validate_question_item(item, index))
    if validation_errors:
        raise ValueError("Question source failed validation: " + "; ".join(validation_errors[:20]))

    bank = load_json(QUESTION_BANK_FILE, {"questions": {}, "sources": []})
    bank.setdefault("questions", {})
    bank.setdefault("sources", [])
    added = 0
    skipped = 0
    revised = 0
    imported_at = utc_now()
    batch_id = slugify(batch_id or f"{source_label}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
    target_state = "voting" if activate else "paused"
    records = []
    existing_by_content_hash: dict[str, list[str]] = {}
    existing_by_concept_key: dict[str, list[str]] = {}
    for existing_record_id, existing_question in bank["questions"].items():
        existing_hash = str(existing_question.get("content_hash", "") or "")
        if existing_hash:
            existing_by_content_hash.setdefault(existing_hash, []).append(existing_record_id)
        existing_concept_key = concept_key_for_question(existing_question)
        if existing_concept_key:
            existing_by_concept_key.setdefault(existing_concept_key, []).append(existing_record_id)

    for index, item in enumerate(raw):
        question = normalize_question(item, index, source_label)
        question["concept_key"] = concept_key_for_question(question)
        question["added_at"] = imported_at
        question["intake_batch_id"] = batch_id
        question["intake_source_path"] = source_rel
        question["intake_source_sha256"] = source_hash
        question["intake_notes"] = notes
        question["pool_state"] = target_state
        question["state_history"] = [
            state_history_entry(
                "imported",
                "",
                target_state,
                "intake_import",
                actor,
                imported_at,
                {"batch_id": batch_id, "source_label": source_label, "source_path": source_rel},
            )
        ]
        if not activate:
            question["pool_state"] = "paused"
        record_id = question["record_id"]
        existing = bank["questions"].get(record_id)
        duplicate_warnings = []
        matching_hash_records = [
            existing_record_id
            for existing_record_id in existing_by_content_hash.get(question["content_hash"], [])
            if existing_record_id != record_id
        ]
        if matching_hash_records:
            duplicate_warnings.append(
                {
                    "type": "duplicate_content_hash",
                    "existing_record_ids": matching_hash_records,
                    "message": "Another website record already has identical stem/options/answer/rationale content.",
                }
            )
        matching_concept_records = [
            existing_record_id
            for existing_record_id in existing_by_concept_key.get(question["concept_key"], [])
            if existing_record_id != record_id
        ]
        if matching_concept_records:
            duplicate_warnings.append(
                {
                    "type": "concept_already_present",
                    "concept_key": question["concept_key"],
                    "existing_record_ids": matching_concept_records,
                    "message": "This mapped concept already has a website record; treat as revision/lineage unless deliberate.",
                }
            )
        question["duplicate_warnings"] = duplicate_warnings
        if existing and community.version(existing) == community.version(question):
            skipped += 1
            records.append(
                {
                    "action": "skipped_duplicate_hash",
                    "record_id": record_id,
                    "question_id": question["question_id"],
                    "concept_key": question["concept_key"],
                    "content_hash": question["content_hash"],
                    "source_question_number": question.get("source_question_number", ""),
                    "duplicate_warnings": duplicate_warnings,
                }
            )
            continue
        if existing:
            parent_record_id = record_id
            record_id = f"{record_id}__{question['content_hash']}"
            revised_existing = bank["questions"].get(record_id)
            if (existing.get("content_hash") == question["content_hash"]
                    or revised_existing and community.version(revised_existing) != community.version(question)):
                # Legacy hashes intentionally ignore citations. A source-only change
                # still needs its own record and must not overwrite a previous revision.
                record_id = f"{parent_record_id}__{community.version(question)}"
                revised_existing = bank["questions"].get(record_id)
            if revised_existing and community.version(revised_existing) == community.version(question):
                skipped += 1
                records.append(
                    {
                        "action": "skipped_duplicate_revised_hash",
                        "record_id": record_id,
                        "question_id": question["question_id"],
                        "concept_key": question["concept_key"],
                        "content_hash": question["content_hash"],
                        "source_question_number": question.get("source_question_number", ""),
                        "lineage_parent_record_id": parent_record_id,
                        "duplicate_warnings": duplicate_warnings,
                    }
                )
                continue
            if revised_existing:
                raise ValueError("Revision ID already exists with different content.")
            question["record_id"] = record_id
            question["lineage_parent_record_id"] = parent_record_id
            question["lineage_parent_content_hash"] = existing.get("content_hash", "")
            question["lineage_reason"] = ("source_correction" if existing.get("content_hash") == question["content_hash"]
                                          else "same_question_id_new_content_hash")
            revised += 1
            action = "revised_as_new_record"
        else:
            action = "added"
        bank["questions"][record_id] = question
        added += 1
        records.append(
            {
                "action": action,
                "record_id": record_id,
                "question_id": question["question_id"],
                "concept_key": question["concept_key"],
                "content_hash": question["content_hash"],
                "source_question_number": question.get("source_question_number", ""),
                "pool_state": question["pool_state"],
                "lineage_parent_record_id": question.get("lineage_parent_record_id", ""),
                "duplicate_warnings": duplicate_warnings,
            }
        )
        existing_by_content_hash.setdefault(question["content_hash"], []).append(record_id)
        existing_by_concept_key.setdefault(question["concept_key"], []).append(record_id)

    manifest = {
        "batch_id": batch_id,
        "source_label": source_label,
        "source_path": source_rel,
        "source_sha256": source_hash,
        "imported_at": imported_at,
        "actor": actor,
        "notes": notes,
        "item_count": len(raw),
        "added": added,
        "skipped": skipped,
        "revised_as_new_records": revised,
        "activated": activate,
        "target_state": target_state,
        "records": records,
    }

    bank["sources"].append(manifest)
    save_json(QUESTION_BANK_FILE, bank)
    manifest_path = INTAKE_MANIFEST_DIR / f"{batch_id}.json"
    save_json(manifest_path, manifest)
    append_audit_event(
        "question_batch_imported",
        actor=actor,
        batch_id=batch_id,
        source_label=source_label,
        source_path=source_rel,
        source_sha256=source_hash,
        added=added,
        skipped=skipped,
        revised_as_new_records=revised,
        activated=activate,
        notes=notes,
        manifest_path=relative_project_path(manifest_path),
    )
    for record in records:
        append_audit_event("question_import_record", actor=actor, batch_id=batch_id, **record)
    return {
        "batch_id": batch_id,
        "manifest_path": relative_project_path(manifest_path),
        "source_sha256": source_hash,
        "added": added,
        "skipped": skipped,
        "revised_as_new_records": revised,
        "records": records,
    }


def backfill_lifecycle_metadata(actor: str = "system") -> dict:
    ensure_data_root()
    bank = load_json(QUESTION_BANK_FILE, {"questions": {}, "sources": []})
    if bank.get("lifecycle_schema_version") == 1:
        return {"updated_questions": 0, "updated_sources": 0, "already_current": True}

    sources = bank.setdefault("sources", [])
    source_by_label = {source.get("source_label", ""): source for source in sources}
    source_updates = 0
    question_updates = 0
    backfilled_at = utc_now()

    for source in sources:
        if source.get("batch_id"):
            continue
        label = source.get("source_label", "legacy_source")
        source["batch_id"] = f"legacy_{slugify(label)}"
        source["target_state"] = "voting" if source.get("activated", True) else "paused"
        source_updates += 1

    for record_id, question in bank.get("questions", {}).items():
        label = question.get("source_label", "legacy_source")
        source = source_by_label.get(label, {})
        batch_id = source.get("batch_id") or f"legacy_{slugify(label)}"
        source_path = source.get("source_path", "")
        source_sha = ""
        if source_path:
            candidate = PROJECT_ROOT / source_path
            if candidate.exists() and candidate.is_file():
                source_sha = file_sha256(candidate)
        changed = False
        for key, value in {
            "intake_batch_id": batch_id,
            "intake_source_path": source_path,
            "intake_source_sha256": source_sha,
            "intake_notes": "Backfilled from existing website question bank when lifecycle tracking was standardized.",
            "concept_key": concept_key_for_question(question),
        }.items():
            if not question.get(key) and value:
                question[key] = value
                changed = True
        if not question.get("state_history"):
            state = question.get("pool_state", "voting")
            question["state_history"] = [
                state_history_entry(
                    "legacy_backfill",
                    "",
                    state,
                    "baseline_existing_question_bank",
                    actor,
                    question.get("added_at") or backfilled_at,
                    {"batch_id": batch_id, "source_label": label, "source_path": source_path},
                )
            ]
            changed = True
        if changed:
            question_updates += 1
            bank["questions"][record_id] = question

    bank["lifecycle_schema_version"] = 1
    save_json(QUESTION_BANK_FILE, bank)
    append_audit_event(
        "lifecycle_metadata_backfilled",
        actor=actor,
        updated_questions=question_updates,
        updated_sources=source_updates,
        reason="baseline_existing_question_bank",
    )
    return {"updated_questions": question_updates, "updated_sources": source_updates, "already_current": False}


def content_migration_files() -> list[Path]:
    if not QUESTION_CONTENT_MIGRATION_DIR.exists():
        return []
    return sorted(QUESTION_CONTENT_MIGRATION_DIR.glob("*.json"))


def target_record_for_content_update(bank: dict, update: dict) -> tuple[str, str]:
    requested_record_id = str(update.get("record_id", "") or "").strip()
    if requested_record_id and requested_record_id in bank.get("questions", {}):
        return requested_record_id, ""
    question_id = str(update.get("question_id", "") or "").strip()
    if not question_id:
        return "", "missing_question_id"
    if question_id in bank.get("questions", {}):
        return question_id, ""
    candidates = [
        (record_id, question)
        for record_id, question in bank.get("questions", {}).items()
        if str(question.get("question_id", "") or "") == question_id
    ]
    if not candidates:
        return "", "not_found"
    active_candidates = [
        (record_id, question)
        for record_id, question in candidates
        if question.get("pool_state", "voting") in {"voting", "accepted", "paused"}
    ]
    candidates = active_candidates or candidates
    if len(candidates) > 1:
        return "", "ambiguous"
    return candidates[0][0], ""


def migration_content_hash(fields: dict) -> str:
    return question_content_hash(
        {
            "stem": fields.get("stem", ""),
            "options": fields.get("options", {}),
            "answer": fields.get("answer", ""),
            "rationale": fields.get("rationale", ""),
        }
    )


def apply_question_content_migrations(bank: dict) -> dict:
    ledger = load_json(CONTENT_MIGRATION_LEDGER_FILE, {"migrations": {}})
    ledger.setdefault("migrations", {})
    summary = {"applied": 0, "already_current": 0, "missing": 0, "ambiguous": 0}
    bank_changed = False
    ledger_changed = False

    for migration_path in content_migration_files():
        migration = load_json(migration_path, {})
        migration_id = str(migration.get("migration_id", migration_path.stem)).strip() or migration_path.stem
        source_sha = file_sha256(migration_path)
        previous_entry = ledger["migrations"].get(migration_id, {})
        if previous_entry.get("complete") and previous_entry.get("source_sha256") == source_sha:
            continue
        migration_entry = ledger["migrations"].setdefault(
            migration_id,
            {
                "source_path": relative_project_path(migration_path),
                "applied_records": {},
                "pending_questions": [],
                "last_checked_at": "",
            },
        )
        migration_entry["source_path"] = relative_project_path(migration_path)
        migration_entry["source_sha256"] = source_sha
        applied_records = migration_entry.setdefault("applied_records", {})
        pending_questions = []

        for update in migration.get("updates", []):
            record_id, target_error = target_record_for_content_update(bank, update)
            question_id = str(update.get("question_id", "") or "")
            if target_error:
                pending_questions.append({"question_id": question_id, "reason": target_error})
                summary["ambiguous" if target_error == "ambiguous" else "missing"] += 1
                continue

            question = bank["questions"][record_id]
            fields = dict(update.get("fields", {}))
            new_hash = migration_content_hash({**question, **fields})
            applied_record = applied_records.get(record_id, {})
            if applied_record.get("content_hash") == new_hash and question.get("content_hash") == new_hash:
                summary["already_current"] += 1
                continue

            old_hash = question.get("content_hash", "")
            changed_fields = []
            for field, value in fields.items():
                if question.get(field) != value:
                    question[field] = value
                    changed_fields.append(field)
            if not changed_fields and old_hash == new_hash:
                applied_records[record_id] = {
                    "question_id": question.get("question_id", question_id),
                    "content_hash": new_hash,
                    "applied_at": applied_record.get("applied_at") or utc_now(),
                    "changed_fields": [],
                }
                summary["already_current"] += 1
                ledger_changed = True
                continue

            applied_at = utc_now()
            question["content_hash"] = new_hash
            question["topic_group_code"] = topic_group_code_for_question(question)
            question["topic_group"] = topic_group_for_question(question)
            revision_entry = {
                "event": "content_migrated",
                "migration_id": migration_id,
                "applied_at": applied_at,
                "reason": update.get("reason", migration.get("description", "")),
                "source_path": relative_project_path(migration_path),
                "previous_content_hash": old_hash,
                "new_content_hash": new_hash,
                "changed_fields": changed_fields,
            }
            question.setdefault("content_revision_history", []).append(revision_entry)
            applied_records[record_id] = {
                "question_id": question.get("question_id", question_id),
                "content_hash": new_hash,
                "applied_at": applied_at,
                "changed_fields": changed_fields,
            }
            append_audit_event(
                "question_content_migrated",
                actor="system",
                migration_id=migration_id,
                record_id=record_id,
                question_id=question.get("question_id", question_id),
                previous_content_hash=old_hash,
                new_content_hash=new_hash,
                changed_fields=changed_fields,
                source_path=relative_project_path(migration_path),
            )
            summary["applied"] += 1
            bank_changed = True
            ledger_changed = True

        migration_entry["pending_questions"] = pending_questions
        migration_entry["last_checked_at"] = utc_now()
        migration_entry["complete"] = not pending_questions
        ledger_changed = True

    if bank_changed:
        save_json(QUESTION_BANK_FILE, bank)
    if ledger_changed:
        save_json(CONTENT_MIGRATION_LEDGER_FILE, ledger)
    return summary


def ensure_question_bank() -> None:
    ensure_data_root()
    with DATA_LOCK:
        bank = load_json(QUESTION_BANK_FILE, {"questions": {}, "sources": []})
        if not bank.get("questions"):
            if QUESTION_BANK_FILE.exists():
                raise ValueError("The existing bank has no questions. Check the data directory before seeding.")
            if SEED_QUESTION_BANK_FILE.exists():
                bank = load_json(SEED_QUESTION_BANK_FILE, {"questions": {}, "sources": []})
                save_json(QUESTION_BANK_FILE, bank)
                append_audit_event(
                    "question_bank_seeded",
                    actor="system",
                    seed_source=relative_project_path(SEED_QUESTION_BANK_FILE),
                    question_count=len(bank.get("questions", {})),
                )
            elif DEFAULT_SOURCE.exists():
                import_questions_from_file(DEFAULT_SOURCE, "locked_priority_superset_100", activate=True)
                bank = load_json(QUESTION_BANK_FILE, {"questions": {}, "sources": []})
            else:
                save_json(QUESTION_BANK_FILE, bank)
        migration_summary = apply_question_content_migrations(bank)
        if migration_summary.get("applied"):
            append_audit_event(
                "question_content_migrations_checked",
                actor="system",
                **migration_summary,
            )


def user_from_token(token: str | None) -> tuple[str, dict] | tuple[None, None]:
    if not token:
        return None, None
    sessions = load_json(SESSIONS_FILE, {"tokens": {}})
    session = sessions.get("tokens", {}).get(token)
    if not session:
        return None, None
    users = load_json(USERS_FILE, {"users": {}})
    email_hash = session.get("email_hash")
    user = users.get("users", {}).get(email_hash)
    if not user:
        return None, None
    return email_hash, user


def profile_training_status(profile: dict | None) -> str:
    if not isinstance(profile, dict):
        return ""
    return str(profile.get("trainingStatus", "")).strip().lower()


def profile_is_qualified_voter(profile: dict | None) -> bool:
    if not isinstance(profile, dict):
        return False
    if profile_training_status(profile) == "other":
        return False
    return profile.get("previousBoard") == "yes"


def safe_user(user: dict) -> dict:
    profile = user.get("profile", {})
    return {
        "anonymousUserId": user.get("anonymous_user_id", ""),
        "profile": profile,
        "createdAt": user.get("created_at", ""),
    }


def qualified_reviewer_ids() -> set[str]:
    users = load_json(USERS_FILE, {"users": {}})
    qualified = set()
    for user in users.get("users", {}).values():
        if profile_is_qualified_voter(user.get("profile", {})):
            qualified.add(user.get("anonymous_user_id"))
    return qualified


def review_qualified_at_submission(anonymous_id: str, review: dict, qualified_ids: set[str]) -> bool:
    profile = review.get("profileAtSubmission")
    if isinstance(profile, dict) and "previousBoard" in profile:
        return profile_is_qualified_voter(profile)
    if "qualifiedAtSubmission" in review:
        return bool(review.get("qualifiedAtSubmission"))
    return anonymous_id in qualified_ids


def review_evaluation_mode(review: dict) -> str:
    mode = str(review.get("evaluationMode", "")).strip().lower()
    if mode in {"sandbox", "beta", "live"}:
        return mode
    return evaluation_mode_for_env(review.get("evaluationEnvironment", "legacy_sandbox"))


def review_counts_toward_decision(review: dict) -> bool:
    if "countsTowardDecision" in review:
        return bool(review.get("countsTowardDecision"))
    return review_evaluation_mode(review) == "live"


def review_owner_id(storage_key: str, review: dict) -> str:
    owner = str(review.get("anonymousUserId", "") or "").strip()
    if owner:
        return owner
    for suffix in ("__sandbox", "__beta"):
        if str(storage_key).endswith(suffix):
            return str(storage_key)[: -len(suffix)]
    return str(storage_key)


def review_matches_mode(review: dict, mode: str) -> bool:
    return review_evaluation_mode(review) == str(mode or "").strip().lower()


def active_review_filter(review: dict) -> bool:
    return review_matches_mode(review, evaluation_environment_payload().get("evaluation_mode", "sandbox"))


def evaluation_environment_payload() -> dict:
    return current_evaluation_payload()


def vote_bucket_for_review(review: dict) -> str:
    verdict = str(review.get("verdict", ""))
    if verdict in {"accept", "reject"}:
        return verdict
    disposition = str(review.get("disposition", ""))
    if disposition in {"accept_as_is", "accept_with_revisions"}:
        return "accept"
    if disposition in {"major_revisions_needed", "reject"}:
        return "reject"
    return ""


def normalize_disposition(value: str) -> str:
    value = str(value or "")
    if value in {"accept_as_is", "accept_with_revisions", "major_revisions_needed", "reject"}:
        return value
    if value == "accept":
        return "accept_as_is"
    return value


def tally_for_question(
    record_id: str,
    reviews: dict | None = None,
    qualified_ids: set[str] | None = None,
    include_review=None,
) -> dict:
    """Historical evaluator data for exports only. Never used to grant or block practice."""
    reviews = reviews or load_json(REVIEWS_FILE, {"reviews": {}})
    if qualified_ids is None:
        qualified_ids = qualified_reviewer_ids()
    question_reviews = reviews.get("reviews", {}).get(record_id, {})
    qualified_accept = 0
    qualified_reject = 0
    qualified_total = 0
    nonqualified_total = 0
    total_reviews = 0
    decision_eligible_reviews = 0
    sandbox_reviews = 0
    beta_reviews = 0
    nondecision_reviews = 0

    for storage_key, review in question_reviews.items():
        if include_review and not include_review(review):
            continue
        anonymous_id = review_owner_id(storage_key, review)
        verdict = vote_bucket_for_review(review)
        if verdict not in {"accept", "reject"}:
            continue
        total_reviews += 1
        if not review_counts_toward_decision(review):
            nondecision_reviews += 1
            mode = review_evaluation_mode(review)
            if mode == "beta":
                beta_reviews += 1
            elif mode == "sandbox":
                sandbox_reviews += 1
            continue

        decision_eligible_reviews += 1
        if review_qualified_at_submission(anonymous_id, review, qualified_ids):
            qualified_total += 1
            if verdict == "accept":
                qualified_accept += 1
            elif verdict == "reject":
                qualified_reject += 1
        else:
            nonqualified_total += 1

    needed = ""
    if qualified_accept >= 2:
        needed = "accepted"
    elif qualified_reject >= 2:
        needed = "rejected"
    review_stage = "complete" if needed else "tiebreaker" if qualified_accept >= 1 and qualified_reject >= 1 else "open"

    return {
        "qualifiedAccept": qualified_accept,
        "qualifiedReject": qualified_reject,
        "qualifiedTotal": qualified_total,
        "nonQualifiedVotes": nonqualified_total,
        "totalReviews": total_reviews,
        "decisionEligibleReviews": decision_eligible_reviews,
        "nonDecisionReviews": nondecision_reviews,
        "sandboxReviews": sandbox_reviews,
        "betaReviews": beta_reviews,
        "decision": needed,
        "reviewStage": review_stage,
        "votesNeededForDecision": 0 if needed else max(0, 2 - max(qualified_accept, qualified_reject)),
    }


def feedback_snapshot():
    bank = load_json(QUESTION_BANK_FILE, {"questions": {}, "sources": []})
    ledger = community.read(COMMUNITY_FILE)
    mode = current_evaluation_environment()[1]
    return bank, ledger, mode


def community_export():
    bank, ledger, mode = feedback_snapshot()
    return {"exported_at": utc_now(), **community.export(ledger, mode, bank)}


def reporting_bank():
    # Reports see effective holds. Do not save this projection to question_bank.json.
    bank, ledger, mode = feedback_snapshot()
    for q in bank["questions"].values():
        row = community.current(ledger, mode, q)
        q["community"] = community.summary(row)
        q["original_pool_state"] = q.get("pool_state", "voting")
        q["pool_state"] = community.state(q, row)
        if q["pool_state"] != q["original_pool_state"]:
            q["decision_reason"] = "community_" + q["pool_state"]
    return bank


def study_payload(account):
    bank, ledger, mode = feedback_snapshot()
    progress = load_json(LEARNER_FILE, {})
    mine = progress.get("progress", {}).get(account, {})
    questions, counts = [], {"in_review": 0, "votes": 0}
    for rid, q in bank["questions"].items():
        row = community.current(ledger, mode, q)
        status = community.state(q, row)
        counts["votes"] += len(row["votes"])
        if status == "under_review":
            counts["in_review"] += 1
        if status not in community.ACTIVE:
            continue
        item = {k: q.get(k, "") for k in (
            "record_id", "question_id", "content_id", "domain", "topic", "title", "stem", "options")}
        item.update(topic_group=topic_group_for_question(q), round=row["round"],
                    shuffle=community.can_shuffle(q))
        if rid in mine and mine[rid].get("version", row["version"]) == row["version"]:
            item.update(answer=q["answer"], rationale=q.get("rationale"), citation=q.get("citation"))
        questions.append(item)
    # Prioritize questions awaiting a second independent opinion without revealing
    # which way anyone voted. Shuffle ties separately for each learner.
    def priority(item):
        rid = item["record_id"]
        votes = len(community.current(ledger, mode, bank["questions"][rid])["votes"])
        return (votes != 1, votes, hashlib.sha256(f"{account}:{rid}".encode()).digest())
    return {"questions": sorted(questions, key=priority), "counts": counts, "mode": mode,
            "progress": mine, "sessions": progress.get("sessions", {}).get(account, {}),
            "contributions": community.history(ledger, mode, bank, account),
            "reason_labels": community.REASONS}


def record_ballot(account, payload):
    bank, ledger, mode = feedback_snapshot()
    rid = str(payload.get("recordId", ""))
    question = bank["questions"].get(rid)
    if account is None:
        row = community.resolve(ledger, mode, question, payload, utc_now())
        event = "community_review_resolved"
    else:
        progress = learner_for_user(account).get(rid, {})
        row = community.vote(ledger, mode, question, account, progress, payload, utc_now())
        event = "community_vote_saved"
    save_json(COMMUNITY_FILE, ledger)
    append_audit_event(event, record_id=rid, mode=mode, round=row["round"], status=row["status"],
                       actor="admin" if account is None else "learner", **community.tally(row))
    return {"ok": True, "status": row["status"]}


def int_or_text(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return str(value)


def profile_from_payload(payload: dict) -> dict:
    return {
        "trainingStatus": str(payload.get("trainingStatus", "")),
        "previousBoard": str(payload.get("previousBoard", "")),
        "trainingState": str(payload.get("trainingState", "")),
        "practiceState": str(payload.get("practiceState", "")),
    }


def reviews_for_user(anonymous_id: str, mode: str | None = None) -> dict:
    reviews = load_json(REVIEWS_FILE, {"reviews": {}})
    mode = mode or evaluation_environment_payload().get("evaluation_mode", "sandbox")
    mine = {}
    for record_id, review_map in reviews.get("reviews", {}).items():
        matching_reviews = [
            review
            for storage_key, review in review_map.items()
            if review_owner_id(storage_key, review) == anonymous_id and review_matches_mode(review, mode)
        ]
        if matching_reviews:
            mine[record_id] = sorted(matching_reviews, key=lambda review: review.get("updatedAt", ""))[-1]
    return mine


def learner_for_user(anonymous_id: str) -> dict:
    progress = load_json(LEARNER_FILE, {"progress": {}})
    return progress.get("progress", {}).get(anonymous_id, {})


def learner_sessions_for_user(anonymous_id: str) -> dict:
    progress = load_json(LEARNER_FILE, {"progress": {}, "sessions": {}})
    sessions = progress.get("sessions", {}).get(anonymous_id, {})
    return sessions if isinstance(sessions, dict) else {}


def empty_learner_answer_tally(question: dict) -> dict:
    options = question.get("options", {}) if isinstance(question.get("options"), dict) else {}
    answer = str(question.get("answer", ""))
    option_rows = {
        str(letter): {
            "text": str(text),
            "selected": 0,
            "ignored": 0,
            "is_correct": str(letter) == answer,
        }
        for letter, text in sorted(options.items())
    }
    distractors = {
        letter: {
            "text": row["text"],
            "selected": 0,
            "ignored": 0,
        }
        for letter, row in option_rows.items()
        if not row["is_correct"]
    }
    return {
        "learner_count": 0,
        "total_attempts": 0,
        "correct_attempts": 0,
        "incorrect_attempts": 0,
        "latest_correct_learners": 0,
        "latest_incorrect_learners": 0,
        "answer": answer,
        "option_selection_counts": {letter: 0 for letter in option_rows},
        "options": option_rows,
        "distractors": distractors,
    }


def learner_answer_tallies(bank: dict | None = None, progress: dict | None = None) -> dict[str, dict]:
    bank = bank or load_json(QUESTION_BANK_FILE, {"questions": {}, "sources": []})
    progress = progress or load_json(LEARNER_FILE, {"progress": {}})
    tallies = {
        record_id: empty_learner_answer_tally(question)
        for record_id, question in bank.get("questions", {}).items()
    }

    for user_progress in progress.get("progress", {}).values():
        if not isinstance(user_progress, dict):
            continue
        for record_id, record in user_progress.items():
            question = bank.get("questions", {}).get(record_id, {})
            tally = tallies.setdefault(record_id, empty_learner_answer_tally(question))
            if not isinstance(record, dict):
                continue
            history = record.get("history")
            if not isinstance(history, list) or not history:
                history = [{"selected": record.get("selected", ""), "correct": record.get("correct", False)}]
            valid_attempts = 0
            latest_selected = ""
            for attempt in history:
                if not isinstance(attempt, dict):
                    continue
                selected = str(attempt.get("selected", ""))
                if not selected:
                    continue
                valid_attempts += 1
                latest_selected = selected
                if selected not in tally["options"]:
                    tally["options"][selected] = {"text": "", "selected": 0, "ignored": 0, "is_correct": False}
                    tally["option_selection_counts"][selected] = 0
                    tally["distractors"].setdefault(selected, {"text": "", "selected": 0, "ignored": 0})
                tally["total_attempts"] += 1
                tally["option_selection_counts"][selected] = tally["option_selection_counts"].get(selected, 0) + 1
                tally["options"][selected]["selected"] += 1
                if selected == tally["answer"]:
                    tally["correct_attempts"] += 1
                else:
                    tally["incorrect_attempts"] += 1
            if valid_attempts:
                tally["learner_count"] += 1
                latest_selected = str(record.get("selected", "") or latest_selected)
                if latest_selected == tally["answer"]:
                    tally["latest_correct_learners"] += 1
                else:
                    tally["latest_incorrect_learners"] += 1

    for tally in tallies.values():
        total = tally["total_attempts"]
        for letter, row in tally["options"].items():
            row["ignored"] = max(0, total - int(row.get("selected", 0)))
        for letter, row in tally["distractors"].items():
            selected = int(tally["option_selection_counts"].get(letter, 0))
            row["selected"] = selected
            row["ignored"] = max(0, total - selected)
    return tallies


def learner_flags_for_user(anonymous_id: str) -> dict:
    flags = load_json(LEARNER_FLAGS_FILE, {"flags": {}})
    mine = {}
    for record_id, flag_map in flags.get("flags", {}).items():
        if anonymous_id in flag_map:
            mine[record_id] = flag_map[anonymous_id]
    return mine


def learner_flag_feedback_for_question(record_id: str, flag_data: dict | None = None) -> tuple[list[dict], dict[str, int]]:
    flag_data = flag_data or load_json(LEARNER_FLAGS_FILE, {"flags": {}})
    feedback = []
    issue_counts: dict[str, int] = {}
    for anonymous_id, flag in flag_data.get("flags", {}).get(record_id, {}).items():
        for issue in flag.get("generationIssueFlags", []):
            issue_counts[issue] = issue_counts.get(issue, 0) + 1
        feedback.append(
            {
                "anonymous_user_id": anonymous_id,
                "generation_issue_flags": flag.get("generationIssueFlags", []),
                "comments": flag.get("comments", ""),
                "profile_at_submission": flag.get("profileAtSubmission", {}),
                "qualified_at_submission": bool(flag.get("qualifiedAtSubmission")),
                "status": flag.get("status", "open"),
                "updated_at": flag.get("updatedAt", ""),
            }
        )
    return sorted(feedback, key=lambda row: row.get("updated_at", "")), issue_counts


def learner_flag_rollup(bank: dict) -> dict:
    flag_data = load_json(LEARNER_FLAGS_FILE, {"flags": {}})
    rows = []
    total = 0
    open_total = 0
    for record_id, flag_map in flag_data.get("flags", {}).items():
        question = bank.get("questions", {}).get(record_id, {})
        issue_counts: dict[str, int] = {}
        comments_count = 0
        latest_at = ""
        open_flags = 0
        for flag in flag_map.values():
            total += 1
            if flag.get("status", "open") != "resolved":
                open_total += 1
                open_flags += 1
            latest_at = max(latest_at, str(flag.get("updatedAt", "")))
            comments = str(flag.get("comments", "")).strip()
            if comments:
                comments_count += 1
            for issue in flag.get("generationIssueFlags", []):
                issue_counts[issue] = issue_counts.get(issue, 0) + 1
        rows.append(
            {
                "record_id": record_id,
                "question_id": question.get("question_id", ""),
                "source_question_number": question.get("source_question_number", ""),
                "pool_state": question.get("pool_state", ""),
                "topic_group": topic_group_for_question(question) if question else "",
                "topic": question.get("topic", ""),
                "total_flags": len(flag_map),
                "open_flags": open_flags,
                "latest_at": latest_at,
                "comments_count": comments_count,
                "issue_counts": issue_counts,
            }
        )
    return {
        "total": total,
        "open": open_total,
        "questions": sorted(rows, key=lambda row: (-row["open_flags"], row["latest_at"], row["record_id"])),
    }


def response_scope_counts(rows: list[dict]) -> dict:
    qualified = sum(1 for row in rows if row.get("qualified_vote"))
    total = len(rows)
    return {
        "response_scope": "qualified_and_nonqualified",
        "total_responses": total,
        "qualified_responses": qualified,
        "nonqualified_responses": total - qualified,
    }


def feedback_scope_counts(feedback: list[dict]) -> dict:
    return response_scope_counts(feedback)


def generation_feedback_export() -> dict:
    bank = load_json(QUESTION_BANK_FILE, {"questions": {}, "sources": []})
    reviews = load_json(REVIEWS_FILE, {"reviews": {}})
    qualified_ids = qualified_reviewer_ids()
    rows = []
    for record_id, review_map in reviews.get("reviews", {}).items():
        question = bank.get("questions", {}).get(record_id, {})
        tally = tally_for_question(record_id, reviews, qualified_ids)
        for storage_key, review in review_map.items():
            anonymous_id = review_owner_id(storage_key, review)
            profile_at_submission = review.get("profileAtSubmission") if isinstance(review.get("profileAtSubmission"), dict) else {}
            rows.append(
                {
                    "anonymous_user_id": anonymous_id,
                    "qualified_vote": review_qualified_at_submission(anonymous_id, review, qualified_ids),
                    "counts_toward_decision": review_counts_toward_decision(review),
                    "late_after_decision": bool(review.get("lateAfterDecision")),
                    "pool_state_at_submission": review.get("poolStateAtSubmission", ""),
                    "evaluation_environment": review.get("evaluationEnvironment", "legacy_sandbox"),
                    "evaluation_mode": review_evaluation_mode(review),
                    "training_status_at_submission": profile_at_submission.get("trainingStatus", ""),
                    "previous_board_at_submission": profile_at_submission.get("previousBoard", ""),
                    "training_state_at_submission": profile_at_submission.get("trainingState", ""),
                    "practice_state_at_submission": profile_at_submission.get("practiceState", ""),
                    "profile_last_updated_at_submission": review.get("profileLastUpdatedAtSubmission", ""),
                    "record_id": record_id,
                    "question_id": question.get("question_id", ""),
                    "content_hash": question.get("content_hash", ""),
                    "intake_batch_id": question.get("intake_batch_id", ""),
                    "intake_source_path": question.get("intake_source_path", ""),
                    "lineage_parent_record_id": question.get("lineage_parent_record_id", ""),
                    "concept_key": question.get("concept_key") or concept_key_for_question(question),
                    "job_id": question.get("job_id", ""),
                    "content_id": question.get("content_id", ""),
                    "core_content_code": question.get("core_content_code", ""),
                    "domain": question.get("domain", ""),
                    "topic_group_code": question.get("topic_group_code") or topic_group_code_for_question(question),
                    "topic_group": topic_group_for_question(question),
                    "topic": question.get("topic", ""),
                    "pool_state": question.get("pool_state", ""),
                    "qualified_accept": tally["qualifiedAccept"],
                    "qualified_reject": tally["qualifiedReject"],
                    "decision_eligible_reviews": tally["decisionEligibleReviews"],
                    "sandbox_reviews": tally["sandboxReviews"],
                    "beta_reviews": tally["betaReviews"],
                    "disposition": normalize_disposition(review.get("disposition") or review.get("verdict", "")),
                    "vote_bucket": vote_bucket_for_review(review),
                    "difficulty": review.get("difficulty", ""),
                    "quality": review.get("quality", ""),
                    "confidence": review.get("confidence", ""),
                    "generation_issue_flags": ";".join(review.get("generationIssueFlags", [])),
                    "comments": review.get("comments", ""),
                    "updated_at": review.get("updatedAt", ""),
                }
            )
    return {
        "exported_at": utc_now(),
        "schema": "ems_qbank_generation_feedback_v3",
        "community": community_export(),
        **response_scope_counts(rows),
        "rows": rows,
    }


def increment_count(counts: dict, key: str, amount: int = 1):
    key = str(key or "Unspecified")
    counts[key] = counts.get(key, 0) + amount


def publication_response_rows() -> list[dict]:
    bank = load_json(QUESTION_BANK_FILE, {"questions": {}, "sources": []})
    reviews = load_json(REVIEWS_FILE, {"reviews": {}})
    qualified_ids = qualified_reviewer_ids()
    rows = []
    for record_id, review_map in reviews.get("reviews", {}).items():
        question = bank.get("questions", {}).get(record_id, {})
        for storage_key, review in review_map.items():
            anonymous_id = review_owner_id(storage_key, review)
            profile_at_submission = review.get("profileAtSubmission") if isinstance(review.get("profileAtSubmission"), dict) else {}
            rows.append(
                {
                    "anonymous_user_id": anonymous_id,
                    "qualified_vote": review_qualified_at_submission(anonymous_id, review, qualified_ids),
                    "counts_toward_decision": review_counts_toward_decision(review),
                    "late_after_decision": bool(review.get("lateAfterDecision")),
                    "pool_state_at_submission": review.get("poolStateAtSubmission", ""),
                    "evaluation_mode": review_evaluation_mode(review),
                    "training_status_at_submission": profile_at_submission.get("trainingStatus", ""),
                    "previous_board_at_submission": profile_at_submission.get("previousBoard", ""),
                    "training_state_at_submission": profile_at_submission.get("trainingState", ""),
                    "practice_state_at_submission": profile_at_submission.get("practiceState", ""),
                    "record_id": record_id,
                    "question_id": question.get("question_id", ""),
                    "concept_key": question.get("concept_key") or concept_key_for_question(question),
                    "domain": question.get("domain", ""),
                    "topic_group": topic_group_for_question(question),
                    "topic": question.get("topic", ""),
                    "pool_state": question.get("pool_state", ""),
                    "vote_bucket": vote_bucket_for_review(review),
                    "disposition": normalize_disposition(review.get("disposition") or review.get("verdict", "")),
                    "difficulty": review.get("difficulty", ""),
                    "quality": review.get("quality", ""),
                    "confidence": review.get("confidence", ""),
                    "generation_issue_flags": review.get("generationIssueFlags", []),
                    "has_comments": bool(str(review.get("comments", "")).strip()),
                    "updated_at": review.get("updatedAt", ""),
                }
            )
    return sorted(
        rows,
        key=lambda row: (
            row["evaluation_mode"],
            row["practice_state_at_submission"],
            row["training_state_at_submission"],
            row["record_id"],
            row["anonymous_user_id"],
        ),
    )


def publication_group_rows(rows: list[dict], group_fields: list[str]) -> list[dict]:
    groups: dict[str, dict] = {}
    for row in rows:
        values = {field: str(row.get(field, "") or "Unspecified") for field in group_fields}
        group_key = " | ".join(values.values())
        group = groups.setdefault(
            group_key,
            {
                "group_key": group_key,
                "group_fields": values,
                "total_responses": 0,
                "unique_reviewers": 0,
                "_reviewer_ids": set(),
                "qualified_responses": 0,
                "nonqualified_responses": 0,
                "decision_eligible_responses": 0,
                "evaluation_mode_counts": {},
                "vote_bucket_counts": {},
                "disposition_counts": {},
                "difficulty_counts": {},
                "quality_counts": {},
                "confidence_counts": {},
                "issue_counts": {},
                "responses_with_comments": 0,
            },
        )
        group["total_responses"] += 1
        group["_reviewer_ids"].add(row.get("anonymous_user_id", ""))
        if row.get("qualified_vote"):
            group["qualified_responses"] += 1
        else:
            group["nonqualified_responses"] += 1
        if row.get("counts_toward_decision"):
            group["decision_eligible_responses"] += 1
        if row.get("has_comments"):
            group["responses_with_comments"] += 1
        increment_count(group["evaluation_mode_counts"], row.get("evaluation_mode", ""))
        increment_count(group["vote_bucket_counts"], row.get("vote_bucket", ""))
        increment_count(group["disposition_counts"], row.get("disposition", ""))
        increment_count(group["difficulty_counts"], row.get("difficulty", ""))
        increment_count(group["quality_counts"], row.get("quality", ""))
        increment_count(group["confidence_counts"], row.get("confidence", ""))
        for flag in row.get("generation_issue_flags", []) or []:
            increment_count(group["issue_counts"], flag)

    output = []
    for group in groups.values():
        group["unique_reviewers"] = len({reviewer for reviewer in group.pop("_reviewer_ids") if reviewer})
        output.append(group)
    return sorted(output, key=lambda row: (-row["total_responses"], row["group_key"]))


def publication_state_export() -> dict:
    rows = publication_response_rows()
    return {
        "exported_at": utc_now(),
        "schema": "ems_qbank_publication_state_analysis_v1",
        "environment": evaluation_environment_payload(),
        "privacy_note": "This export is de-identified. It includes anonymous reviewer IDs and submission-time profile states, but never raw email addresses. Small state-level cells should be suppressed or combined before publication when needed.",
        "instructions": "Use evaluation_mode and counts_toward_decision to separate beta/sandbox testing from live decision-eligible responses. Use practice_state_at_submission and training_state_at_submission for geographic subgroup analyses.",
        **response_scope_counts(rows),
        "state_patterns": {
            "by_practice_state": publication_group_rows(rows, ["practice_state_at_submission"]),
            "by_training_state": publication_group_rows(rows, ["training_state_at_submission"]),
            "by_training_and_practice_state": publication_group_rows(rows, ["training_state_at_submission", "practice_state_at_submission"]),
            "by_practice_state_and_question": publication_group_rows(rows, ["practice_state_at_submission", "question_id"]),
            "by_practice_state_and_topic_group": publication_group_rows(rows, ["practice_state_at_submission", "topic_group"]),
        },
        "response_rows": rows,
    }


def concept_lifecycle_status(state_counts: dict[str, int]) -> str:
    if state_counts.get("voting", 0) or state_counts.get("accepted", 0):
        return "in_practice"
    if state_counts.get("under_review", 0):
        return "under_review"
    if state_counts.get("paused", 0):
        return "pushed_paused"
    if state_counts.get("rejected", 0):
        return "rejected_rework_needed"
    if state_counts.get("retired", 0):
        return "retired"
    return "not_classified"


def concept_registry_summary(
    bank: dict | None = None,
    reviews: dict | None = None,
    learner_tallies: dict | None = None,
    qualified_ids: set[str] | None = None,
) -> dict:
    bank = bank if bank is not None else reporting_bank()
    reviews = reviews if reviews is not None else load_json(REVIEWS_FILE, {"reviews": {}})
    learner_tallies = learner_tallies if learner_tallies is not None else learner_answer_tallies(bank)
    qualified_ids = qualified_ids if qualified_ids is not None else qualified_reviewer_ids()
    groups: dict[str, dict] = {}

    for record_id, question in bank.get("questions", {}).items():
        concept_key = concept_key_for_question(question)
        row = groups.setdefault(
            concept_key,
            {
                "concept_key": concept_key,
                "content_id": question.get("content_id", ""),
                "core_content_code": question.get("core_content_code", ""),
                "domain": question.get("domain", ""),
                "topic_group_code": question.get("topic_group_code") or topic_group_code_for_question(question),
                "topic_group": topic_group_for_question(question),
                "topic": question.get("topic", ""),
                "record_ids": [],
                "question_ids": [],
                "content_hashes": [],
                "active_content_hashes": [],
                "intake_batch_ids": [],
                "state_counts": {state: 0 for state in sorted(VALID_POOL_STATES)},
                "qualified_accept": 0,
                "qualified_reject": 0,
                "total_reviews": 0,
                "learner_attempts": 0,
                "duplicate_warning_count": 0,
                "duplicate_warning_types": {},
                "active_duplicate_warning_count": 0,
                "active_duplicate_warning_types": {},
                "coverage_tags": [],
            },
        )
        pool_state = question.get("pool_state", "voting")
        active_state = pool_state in {"voting", "accepted", "paused", "under_review"}
        row["state_counts"][pool_state] = row["state_counts"].get(pool_state, 0) + 1
        row["record_ids"].append(record_id)
        row["question_ids"].append(question.get("question_id", ""))
        row["content_hashes"].append(question.get("content_hash", ""))
        if active_state:
            row["active_content_hashes"].append(question.get("content_hash", ""))
        coverage_tags = question.get("coverage_tags", {})
        if isinstance(coverage_tags, dict) and coverage_tags:
            row["coverage_tags"].append(
                {
                    "record_id": record_id,
                    "question_id": question.get("question_id", ""),
                    "tags": coverage_tags,
                }
            )
        if question.get("intake_batch_id"):
            row["intake_batch_ids"].append(question.get("intake_batch_id", ""))
        tally = tally_for_question(record_id, reviews, qualified_ids)
        row["qualified_accept"] += tally.get("qualifiedAccept", 0)
        row["qualified_reject"] += tally.get("qualifiedReject", 0)
        row["total_reviews"] += tally.get("totalReviews", 0)
        row["learner_attempts"] += learner_tallies.get(record_id, {}).get("total_attempts", 0)
        for warning in question.get("duplicate_warnings", []) or []:
            warning_type = warning.get("type", "duplicate_warning")
            row["duplicate_warning_count"] += 1
            row["duplicate_warning_types"][warning_type] = row["duplicate_warning_types"].get(warning_type, 0) + 1
            if active_state:
                row["active_duplicate_warning_count"] += 1
                row["active_duplicate_warning_types"][warning_type] = row["active_duplicate_warning_types"].get(warning_type, 0) + 1

    rows = []
    counts_by_status: dict[str, int] = {}
    for row in groups.values():
        row["record_count"] = len(row["record_ids"])
        row["question_count"] = len(set(row["question_ids"]))
        row["content_hash_count"] = len(set(filter(None, row["content_hashes"])))
        row["active_content_hash_count"] = len(set(filter(None, row["active_content_hashes"])))
        row["intake_batch_ids"] = sorted(set(filter(None, row["intake_batch_ids"])))
        row["status"] = concept_lifecycle_status(row["state_counts"])
        row["active_record_count"] = sum(row["state_counts"].get(state, 0) for state in ("voting", "accepted", "paused", "under_review"))
        row["duplicate_risk"] = (
            row["active_record_count"] > 1
            or row["active_content_hash_count"] > 1
            or row["active_duplicate_warning_count"] > 0
        )
        counts_by_status[row["status"]] = counts_by_status.get(row["status"], 0) + 1
        rows.append(row)

    duplicate_rows = [row for row in rows if row["duplicate_risk"]]
    return {
        "schema": "ems_qbank_concept_lifecycle_registry_v2",
        "generated_at": utc_now(),
        "counts": {
            "total_concepts_on_site": len(rows),
            "duplicate_risk_concepts": len(duplicate_rows),
            **counts_by_status,
        },
        "duplicate_risk_rows": sorted(
            duplicate_rows,
            key=lambda row: (-row["active_record_count"], -row["content_hash_count"], row["concept_key"]),
        ),
        "rows": sorted(rows, key=lambda row: (row["status"], row["core_content_code"], row["concept_key"])),
    }


def admin_summary() -> dict:
    bank = reporting_bank()
    reviews = load_json(REVIEWS_FILE, {"reviews": {}})
    users = load_json(USERS_FILE, {"users": {}})
    progress = load_json(LEARNER_FILE, {"progress": {}})
    learner_tallies = learner_answer_tallies(bank, progress)
    qualified_ids = qualified_reviewer_ids()
    concept_registry = concept_registry_summary(bank, reviews, learner_tallies, qualified_ids)
    include_active_review = active_review_filter

    pool_counts = {key: 0 for key in sorted(VALID_POOL_STATES | {"under_review"})}
    issue_counts: dict[str, int] = {}
    disposition_counts: dict[str, int] = {}
    rows = []

    for record_id, question in bank.get("questions", {}).items():
        tally = tally_for_question(record_id, reviews, qualified_ids, include_active_review)
        pool_state = question.get("pool_state", "voting")
        pool_counts[pool_state] = pool_counts.get(pool_state, 0) + 1
        question_issue_counts: dict[str, int] = {}
        question_disposition_counts: dict[str, int] = {}
        for review in reviews.get("reviews", {}).get(record_id, {}).values():
            if not include_active_review(review):
                continue
            for flag in review.get("generationIssueFlags", []):
                issue_counts[flag] = issue_counts.get(flag, 0) + 1
                question_issue_counts[flag] = question_issue_counts.get(flag, 0) + 1
            disposition = normalize_disposition(review.get("disposition") or review.get("verdict", ""))
            if disposition:
                disposition_counts[disposition] = disposition_counts.get(disposition, 0) + 1
                question_disposition_counts[disposition] = question_disposition_counts.get(disposition, 0) + 1

        rows.append(
            {
                "record_id": record_id,
                "question_id": question.get("question_id", ""),
                "content_hash": question.get("content_hash", ""),
                "source_question_number": question.get("source_question_number", ""),
                "intake_batch_id": question.get("intake_batch_id", ""),
                "lineage_parent_record_id": question.get("lineage_parent_record_id", ""),
                "concept_key": question.get("concept_key") or concept_key_for_question(question),
                "duplicate_warnings": question.get("duplicate_warnings", []),
                "content_id": question.get("content_id", ""),
                "core_content_code": question.get("core_content_code", ""),
                "domain": question.get("domain", ""),
                "topic_group_code": question.get("topic_group_code") or topic_group_code_for_question(question),
                "topic_group": topic_group_for_question(question),
                "topic": question.get("topic", ""),
                "coverage_tags": question.get("coverage_tags", {}),
                "pool_state": pool_state,
                "legacy_review_stage": tally["reviewStage"],
                "community": question["community"],
                "original_pool_state": question["original_pool_state"],
                "qualified_accept": tally["qualifiedAccept"],
                "qualified_reject": tally["qualifiedReject"],
                "qualified_total": tally["qualifiedTotal"],
                "nonqualified_votes": tally["nonQualifiedVotes"],
                "total_reviews": tally["totalReviews"],
                "decision_eligible_reviews": tally["decisionEligibleReviews"],
                "nondecision_reviews": tally["nonDecisionReviews"],
                "sandbox_reviews": tally["sandboxReviews"],
                "beta_reviews": tally["betaReviews"],
                "learner_tally": learner_tallies.get(record_id, empty_learner_answer_tally(question)),
                "issue_counts": question_issue_counts,
                "disposition_counts": question_disposition_counts,
            }
        )

    reviewer_count = len(users.get("users", {}))
    learner_total_attempts = sum(tally.get("total_attempts", 0) for tally in learner_tallies.values())
    learner_answered_questions = sum(1 for tally in learner_tallies.values() if tally.get("total_attempts", 0))
    learner_correct_attempts = sum(tally.get("correct_attempts", 0) for tally in learner_tallies.values())
    learner_incorrect_attempts = sum(tally.get("incorrect_attempts", 0) for tally in learner_tallies.values())
    total_reviews = sum(
        1
        for review_map in reviews.get("reviews", {}).values()
        for review in review_map.values()
        if include_active_review(review)
    )

    return {
        "generated_at": utc_now(),
        "environment": evaluation_environment_payload(),
        "pool_counts": pool_counts,
        "accounts": reviewer_count,
        "community": community_export(),
        "activity": {
            "total_reviews": total_reviews,
            "learner_answered_questions": learner_answered_questions,
            "learner_total_attempts": learner_total_attempts,
            "learner_correct_attempts": learner_correct_attempts,
            "learner_incorrect_attempts": learner_incorrect_attempts,
        },
        "issue_counts": issue_counts,
        "disposition_counts": disposition_counts,
        "learner_flags": learner_flag_rollup(bank),
        "concept_counts": concept_registry["counts"],
        "concept_duplicates": concept_registry["duplicate_risk_rows"],
        "questions": sorted(rows, key=lambda row: (row["pool_state"], row["record_id"])),
    }


def load_audit_events() -> list[dict]:
    if not AUDIT_LOG_FILE.exists():
        return []
    events = []
    for line in AUDIT_LOG_FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            events.append({"event_type": "unreadable_audit_log_line", "raw": line})
    return events


def lifecycle_registry_export() -> dict:
    bank = reporting_bank()
    reviews = load_json(REVIEWS_FILE, {"reviews": {}})
    progress = load_json(LEARNER_FILE, {"progress": {}})
    learner_tallies = learner_answer_tallies(bank, progress)
    qualified_ids = qualified_reviewer_ids()
    concept_registry = concept_registry_summary(bank, reviews, learner_tallies, qualified_ids)
    rows = []
    for record_id, question in bank.get("questions", {}).items():
        tally = tally_for_question(record_id, reviews, qualified_ids)
        rows.append(
            {
                "record_id": record_id,
                "question_id": question.get("question_id", ""),
                "content_hash": question.get("content_hash", ""),
                "source_label": question.get("source_label", ""),
                "source_question_number": question.get("source_question_number", ""),
                "intake_batch_id": question.get("intake_batch_id", ""),
                "intake_source_path": question.get("intake_source_path", ""),
                "intake_source_sha256": question.get("intake_source_sha256", ""),
                "lineage_parent_record_id": question.get("lineage_parent_record_id", ""),
                "lineage_parent_content_hash": question.get("lineage_parent_content_hash", ""),
                "concept_key": question.get("concept_key") or concept_key_for_question(question),
                "duplicate_warnings": question.get("duplicate_warnings", []),
                "pool_state": question.get("pool_state", "voting"),
                "decision_reason": question.get("decision_reason", ""),
                "added_at": question.get("added_at", ""),
                "closed_at": question.get("closed_at", ""),
                "content_id": question.get("content_id", ""),
                "core_content_code": question.get("core_content_code", ""),
                "domain": question.get("domain", ""),
                "topic_group_code": question.get("topic_group_code") or topic_group_code_for_question(question),
                "topic_group": topic_group_for_question(question),
                "topic": question.get("topic", ""),
                "coverage_tags": question.get("coverage_tags", {}),
                "legacy_review_stage": tally["reviewStage"],
                "community": question["community"],
                "original_pool_state": question["original_pool_state"],
                "qualified_accept": tally["qualifiedAccept"],
                "qualified_reject": tally["qualifiedReject"],
                "qualified_total": tally["qualifiedTotal"],
                "nonqualified_votes": tally["nonQualifiedVotes"],
                "total_reviews": tally["totalReviews"],
                "decision_eligible_reviews": tally["decisionEligibleReviews"],
                "nondecision_reviews": tally["nonDecisionReviews"],
                "sandbox_reviews": tally["sandboxReviews"],
                "beta_reviews": tally["betaReviews"],
                "learner_tally": learner_tallies.get(record_id, empty_learner_answer_tally(question)),
                "state_history": question.get("state_history", []),
            }
        )
    return {
        "exported_at": utc_now(),
        "schema": "ems_qbank_lifecycle_registry_v2",
        "environment": evaluation_environment_payload(),
        "pool_counts": admin_summary()["pool_counts"],
        "sources": bank.get("sources", []),
        "concept_registry": concept_registry,
        "questions": sorted(rows, key=lambda row: (row["pool_state"], row["intake_batch_id"], row["record_id"])),
        "audit_log": load_audit_events(),
    }


def llm_action_for_question(question: dict) -> str:
    return {"under_review": "check_learner_reasons_and_sources", "retired": "retired_do_not_reuse",
            "rejected": "rejected_rework_needed", "paused": "paused"}.get(question["pool_state"], "in_practice")


def llm_feedback_export() -> dict:
    bank = reporting_bank()
    reviews = load_json(REVIEWS_FILE, {"reviews": {}})
    progress = load_json(LEARNER_FILE, {"progress": {}})
    learner_tallies = learner_answer_tallies(bank, progress)
    learner_flags = load_json(LEARNER_FLAGS_FILE, {"flags": {}})
    qualified_ids = qualified_reviewer_ids()
    items = []
    for record_id, question in bank.get("questions", {}).items():
        tally = tally_for_question(record_id, reviews, qualified_ids)
        disposition_counts: dict[str, int] = {}
        issue_counts: dict[str, int] = {}
        feedback = []
        learner_feedback, learner_issue_counts = learner_flag_feedback_for_question(record_id, learner_flags)
        for storage_key, review in reviews.get("reviews", {}).get(record_id, {}).items():
            anonymous_id = review_owner_id(storage_key, review)
            disposition = normalize_disposition(review.get("disposition") or review.get("verdict", ""))
            if disposition:
                disposition_counts[disposition] = disposition_counts.get(disposition, 0) + 1
            for flag in review.get("generationIssueFlags", []):
                issue_counts[flag] = issue_counts.get(flag, 0) + 1
            profile_at_submission = review.get("profileAtSubmission") if isinstance(review.get("profileAtSubmission"), dict) else {}
            feedback.append(
                {
                    "anonymous_user_id": anonymous_id,
                    "qualified_vote": review_qualified_at_submission(anonymous_id, review, qualified_ids),
                    "counts_toward_decision": review_counts_toward_decision(review),
                    "late_after_decision": bool(review.get("lateAfterDecision")),
                    "pool_state_at_submission": review.get("poolStateAtSubmission", ""),
                    "evaluation_environment": review.get("evaluationEnvironment", "legacy_sandbox"),
                    "evaluation_mode": review_evaluation_mode(review),
                    "disposition": disposition,
                    "vote_bucket": vote_bucket_for_review(review),
                    "difficulty": review.get("difficulty", ""),
                    "quality": review.get("quality", ""),
                    "confidence": review.get("confidence", ""),
                    "generation_issue_flags": review.get("generationIssueFlags", []),
                    "comments": review.get("comments", ""),
                    "profile_at_submission": profile_at_submission,
                    "updated_at": review.get("updatedAt", ""),
                }
            )
        feedback_counts = feedback_scope_counts(feedback)
        items.append(
            {
                "record_id": record_id,
                "question_id": question.get("question_id", ""),
                "content_hash": question.get("content_hash", ""),
                "intake_batch_id": question.get("intake_batch_id", ""),
                "lineage_parent_record_id": question.get("lineage_parent_record_id", ""),
                "concept_key": question.get("concept_key") or concept_key_for_question(question),
                "pool_state": question.get("pool_state", "voting"),
                "llm_action": llm_action_for_question(question),
                "community": question["community"],
                "original_pool_state": question["original_pool_state"],
                "decision_reason": question.get("decision_reason", ""),
                "content_id": question.get("content_id", ""),
                "core_content_code": question.get("core_content_code", ""),
                "domain": question.get("domain", ""),
                "topic_group": topic_group_for_question(question),
                "topic": question.get("topic", ""),
                "coverage_tags": question.get("coverage_tags", {}),
                "stem": question.get("stem", ""),
                "options": question.get("options", {}),
                "answer": question.get("answer", ""),
                "rationale": question.get("rationale", ""),
                "citation": question.get("citation", ""),
                "tally": tally,
                "learner_tally": learner_tallies.get(record_id, empty_learner_answer_tally(question)),
                "disposition_counts": disposition_counts,
                "issue_counts": issue_counts,
                "learner_issue_counts": learner_issue_counts,
                "learner_flags_total": len(learner_feedback),
                "learner_flags": learner_feedback,
                **feedback_counts,
                "feedback": feedback,
            }
        )
    all_feedback = [row for item in items for row in item.get("feedback", [])]
    return {
        "exported_at": utc_now(),
        "schema": "ems_qbank_llm_feedback_v3",
        "community": community_export(),
        **response_scope_counts(all_feedback),
        "learner_flags_total": sum(item.get("learner_flags_total", 0) for item in items),
        "instructions": "Use community.rounds to review learner votes and reasons by version. Old evaluator counts and flags are historical only. Check claims against sources. Import revisions as new records.",
        "items": sorted(items, key=lambda row: (row["pool_state"], row["intake_batch_id"], row["record_id"])),
    }


def dispatch(http, method, codes):
    parsed = urlparse(http.path)
    if parsed.path == "/beta":
        http.send_response(308)
        http.send_header("Location", "/beta/" + ("?" + parsed.query if parsed.query else ""))
        http.send_header("Content-Length", "0")
        http.end_headers()
        return
    req = RequestHandler(http, codes)
    if method == "GET":
        req.do_GET()
    else:
        req.do_POST()


class RequestHandler:
    """Use the host response stream with a separate beta request context."""

    def __init__(self, http, codes):
        self.http = http
        self.path = http.path.removeprefix("/beta")
        self.access_codes = codes
        self.require_admin = http.require_admin

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "http"), name)

    def end_headers(self):
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.http.end_headers()

    server_version = "EMSQuestionBank/0.3"

    def do_GET(self):
        try:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                self.handle_api_get(parsed.path, parse_qs(parsed.query))
            else:
                self.serve_static(parsed.path)
        except community.Problem as exc:
            self.send_json({"error": str(exc)}, status=exc.status)
        except Exception as exc:  # noqa: BLE001
            self.log_error("Request failed (%s)", type(exc).__name__)
            self.send_json({"error": "Request failed. Please refresh and try again."}, status=500)

    def do_POST(self):
        try:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                self.handle_api_post(parsed.path)
            else:
                self.send_json({"error": "Not found"}, status=404)
        except community.Problem as exc:
            self.send_json({"error": str(exc)}, status=exc.status)
        except Exception as exc:  # noqa: BLE001
            self.log_error("Request failed (%s)", type(exc).__name__)
            self.send_json({"error": "Request failed. Please refresh and try again."}, status=500)

    def handle_api_get(self, path: str, query: dict):
        if path == "/api/health":
            ready = QUESTION_BANK_FILE.is_file() and SECRET_FILE.is_file()
            self.send_json({"ok": ready, "site": "beta", "time": utc_now()}, status=200 if ready else 503)
            return

        if path == "/api/admin/export-community":
            if self.require_admin():
                self.send_json(community_export())
            return
        if path == "/api/admin/export-generation-feedback":
            if not self.require_admin():
                return
            self.send_json(generation_feedback_export())
            return
        if path == "/api/admin/export-publication":
            if not self.require_admin():
                return
            self.send_json(publication_state_export())
            return
        if path == "/api/admin/export-concepts":
            if not self.require_admin():
                return
            self.send_json(concept_registry_summary())
            return
        if path == "/api/admin/export-llm-feedback":
            if not self.require_admin():
                return
            self.send_json(llm_feedback_export())
            return
        if path == "/api/admin/export-lifecycle":
            if not self.require_admin():
                return
            self.send_json(lifecycle_registry_export())
            return
        if path == "/api/admin/summary":
            if not self.require_admin():
                return
            self.send_json(admin_summary())
            return

        email_hash, user = self.require_user()
        if not user:
            return

        if path == "/api/me":
            self.send_json({"user": safe_user(user)})
            return
        if path == "/api/questions":
            with DATA_LOCK:
                data = study_payload(user["anonymous_user_id"])
            self.send_json(data)
            return
        if path == "/api/my-reviews":
            self.send_json({"reviews": reviews_for_user(user["anonymous_user_id"])})
            return
        if path == "/api/my-progress":
            self.send_json({"progress": learner_for_user(user["anonymous_user_id"])})
            return
        if path == "/api/my-learner-sessions":
            self.send_json({"sessions": learner_sessions_for_user(user["anonymous_user_id"])})
            return
        if path == "/api/my-learner-flags":
            self.send_json({"learnerFlags": learner_flags_for_user(user["anonymous_user_id"])})
            return

        self.send_json({"error": "Not found"}, status=404)

    def handle_api_post(self, path: str):
        payload = self.read_json_body()

        if path == "/api/register":
            self.register(payload)
            return
        if path == "/api/login":
            with DATA_LOCK:
                self.login(payload)
            return
        if path == "/api/request-password-reset":
            with DATA_LOCK:
                self.request_password_reset(payload)
            return
        if path == "/api/reset-password":
            self.reset_password(payload)
            return

        if path == "/api/admin/import-questions":
            if not self.require_admin():
                return
            if "questions" in payload:
                # Keep unpublished assessment material off the public source tree.
                rows = payload["questions"]
                label = str(payload.get("sourceLabel", "")).strip()
                batch_id = str(payload.get("batchId", "")).strip()
                activate = payload.get("activate", False)
                if (not isinstance(rows, list) or not 1 <= len(rows) <= 500
                        or not all(isinstance(q, dict) for q in rows)
                        or not label or not batch_id or "sourcePath" in payload
                        or not isinstance(activate, bool)):
                    self.send_json({"error": "Invalid inline question batch."}, status=400)
                    return
                digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
                try:
                    with DATA_LOCK:
                        result = import_question_rows(
                            rows, label, activate, batch_id, str(payload.get("notes", "")).strip(),
                            "admin", source_hash=digest, source_rel=f"admin-upload/{digest}.json",
                        )
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, status=400)
                    return
                self.send_json({"ok": True, **result})
                return
            self.send_json({"error": "Use an uploaded question batch."}, status=400)
            return

        if path == "/api/admin/resolve":
            if self.require_admin():
                with DATA_LOCK:
                    result = record_ballot(None, payload)
                self.send_json(result)
            return

        if path == "/api/admin/set-question-state":
            if not self.require_admin():
                return
            record_id = str(payload.get("recordId", ""))
            pool_state = str(payload.get("poolState", ""))
            if pool_state not in VALID_POOL_STATES:
                self.send_json({"error": "Invalid pool state."}, status=400)
                return
            reason = str(payload.get("reason", "")).strip() or "admin_set_state"
            with DATA_LOCK:
                bank = load_json(QUESTION_BANK_FILE, {"questions": {}, "sources": []})
                question = bank.get("questions", {}).get(record_id)
                if not question:
                    self.send_json({"error": "Question not found."}, status=404)
                    return
                apply_question_state(question, pool_state, reason, "admin", {})
                bank["questions"][record_id] = question
                save_json(QUESTION_BANK_FILE, bank)
            self.send_json({"ok": True, "question": question})
            return

        email_hash, user = self.require_user()
        if not user:
            return

        if path == "/api/profile":
            self.save_profile(email_hash, user, payload)
            return
        if path == "/api/vote":
            with DATA_LOCK:
                result = record_ballot(user["anonymous_user_id"], payload)
            self.send_json(result)
            return
        if path == "/api/learner-answer":
            self.save_learner_answer(user, payload)
            return
        if path == "/api/learner-session":
            self.save_learner_session(user, payload)
            return
        self.send_json({"error": "Not found"}, status=404)

    def register(self, payload: dict):
        email = normalize_email(str(payload.get("email", "")))
        password = str(payload.get("password", ""))
        access_code = str(payload.get("accessCode", "")).strip().upper()
        if not email or "@" not in email:
            self.send_json({"error": "A valid email is required."}, status=400)
            return
        if len(password) < 8:
            self.send_json({"error": "Password must be at least 8 characters."}, status=400)
            return
        if access_code not in getattr(self, "access_codes", ACCESS_CODES):
            self.send_json({"error": "Access code not recognized."}, status=403)
            return
        with DATA_LOCK:
            users = load_json(USERS_FILE, {"users": {}})
            digest = email_digest(email)
            if digest in users["users"]:
                self.send_json({"error": "An account already exists for that email."}, status=409)
                return
            salt = secrets.token_hex(16)
            user = {
                "anonymous_user_id": new_anonymous_id(users),
                "password_salt": salt,
                "password_hash": password_hash(password, salt),
                "profile": profile_from_payload(payload),
                "created_at": utc_now(),
            }
            set_user_contact_email(user, email)
            users["users"][digest] = user
            save_json(USERS_FILE, users)
            token = self.create_session(digest)
        self.send_json({"token": token, "user": safe_user(user)})

    def login(self, payload: dict):
        email = normalize_email(str(payload.get("email", "")))
        password = str(payload.get("password", ""))
        digest = email_digest(email)
        users = load_json(USERS_FILE, {"users": {}})
        user = users.get("users", {}).get(digest)
        if not user:
            self.send_json({"error": "Email or password did not match."}, status=401)
            return
        if password_hash(password, user["password_salt"]) != user["password_hash"]:
            self.send_json({"error": "Email or password did not match."}, status=401)
            return
        if set_user_contact_email(user, email):
            users["users"][digest] = user
            save_json(USERS_FILE, users)
        token = self.create_session(digest)
        self.send_json({"token": token, "user": safe_user(user)})

    def request_password_reset(self, payload: dict):
        email = normalize_email(str(payload.get("email", "")))
        if not email or "@" not in email:
            self.send_json({"error": "A valid email is required."}, status=400)
            return
        environment = evaluation_environment_payload()
        evaluation_mode = environment.get("evaluation_mode", "sandbox")
        if evaluation_mode != "sandbox" and not smtp_configured():
            self.send_json({"error": "Password reset email delivery is not configured yet."}, status=503)
            return

        digest = email_digest(email)
        users = load_json(USERS_FILE, {"users": {}})
        user = users.get("users", {}).get(digest)
        response = {
            "ok": True,
            "message": "If an account exists for that email, a password reset code has been sent.",
        }
        if not user:
            append_audit_event("password_reset_requested", actor="public", account_found=False)
            self.send_json(response)
            return
        if set_user_contact_email(user, email):
            users["users"][digest] = user
            save_json(USERS_FILE, users)

        reset_code = secrets.token_urlsafe(18)
        reset_hash = token_digest(reset_code)
        delivery = "email"
        if evaluation_mode == "sandbox":
            delivery = "inline_sandbox"
            response["resetCode"] = reset_code
            response["message"] = "Sandbox reset code generated. Use it to set a new password."
        else:
            try:
                send_password_reset_email(email, reset_code)
            except Exception as exc:  # noqa: BLE001
                append_audit_event(
                    "password_reset_delivery_failed",
                    actor="system",
                    anonymous_user_id=user.get("anonymous_user_id", ""),
                    delivery="email",
                    error=str(exc),
                )
                self.send_json({"error": "Password reset email could not be sent. Please try again later."}, status=503)
                return

        with DATA_LOCK:
            resets = load_json(PASSWORD_RESETS_FILE, {"resets": {}})
            prune_password_resets(resets)
            resets.setdefault("resets", {})[reset_hash] = {
                "email_hash": digest,
                "anonymous_user_id": user.get("anonymous_user_id", ""),
                "created_at": utc_now(),
                "expires_at": password_reset_expires_at(),
                "used_at": "",
                "delivery": delivery,
                "evaluation_environment": environment.get("evaluation_env", "sandbox"),
                "evaluation_mode": evaluation_mode,
            }
            save_json(PASSWORD_RESETS_FILE, resets)
        append_audit_event(
            "password_reset_requested",
            actor="public",
            anonymous_user_id=user.get("anonymous_user_id", ""),
            account_found=True,
            delivery=delivery,
            evaluation_mode=evaluation_mode,
        )
        self.send_json(response)

    def reset_password(self, payload: dict):
        reset_code = str(payload.get("resetCode", "")).strip()
        new_password = str(payload.get("password", ""))
        if not reset_code:
            self.send_json({"error": "Reset code is required."}, status=400)
            return
        if len(new_password) < 8:
            self.send_json({"error": "Password must be at least 8 characters."}, status=400)
            return

        reset_hash = token_digest(reset_code)
        with DATA_LOCK:
            resets = load_json(PASSWORD_RESETS_FILE, {"resets": {}})
            changed = prune_password_resets(resets)
            record = resets.get("resets", {}).get(reset_hash)
            expires = parse_utc(record.get("expires_at", "")) if record else None
            if not record or record.get("used_at") or not expires or expires < datetime.now(timezone.utc):
                if changed:
                    save_json(PASSWORD_RESETS_FILE, resets)
                self.send_json({"error": "Reset code is invalid or expired."}, status=400)
                return

            users = load_json(USERS_FILE, {"users": {}})
            email_hash = record.get("email_hash", "")
            user = users.get("users", {}).get(email_hash)
            if not user:
                self.send_json({"error": "Reset code is invalid or expired."}, status=400)
                return

            salt = secrets.token_hex(16)
            user["password_salt"] = salt
            user["password_hash"] = password_hash(new_password, salt)
            user["password_reset_at"] = utc_now()
            users["users"][email_hash] = user
            for reset_record in resets.get("resets", {}).values():
                if reset_record.get("email_hash") == email_hash and not reset_record.get("used_at"):
                    reset_record["used_at"] = user["password_reset_at"]
            sessions = load_json(SESSIONS_FILE, {"tokens": {}})
            sessions["tokens"] = {
                token: session
                for token, session in sessions.get("tokens", {}).items()
                if session.get("email_hash") != email_hash
            }
            session_token = secrets.token_urlsafe(32)
            sessions.setdefault("tokens", {})[session_token] = {"email_hash": email_hash, "created_at": utc_now()}
            save_json(USERS_FILE, users)
            save_json(PASSWORD_RESETS_FILE, resets)
            save_json(SESSIONS_FILE, sessions)
        append_audit_event(
            "password_reset_completed",
            actor="public",
            anonymous_user_id=user.get("anonymous_user_id", ""),
            evaluation_mode=evaluation_environment_payload().get("evaluation_mode"),
        )
        self.send_json({"token": session_token, "user": safe_user(user)})

    def create_session(self, email_hash: str) -> str:
        sessions = load_json(SESSIONS_FILE, {"tokens": {}})
        token = secrets.token_urlsafe(32)
        sessions["tokens"][token] = {"email_hash": email_hash, "created_at": utc_now()}
        save_json(SESSIONS_FILE, sessions)
        return token

    def save_profile(self, email_hash: str, user: dict, payload: dict):
        with DATA_LOCK:
            users = load_json(USERS_FILE, {"users": {}})
            stored = users["users"].get(email_hash)
            if not stored:
                self.send_json({"error": "User not found."}, status=404)
                return
            stored["profile"] = profile_from_payload(payload)
            stored["profile_updated_at"] = utc_now()
            users["users"][email_hash] = stored
            save_json(USERS_FILE, users)
        self.send_json({"user": safe_user(stored)})

    def save_learner_session(self, user: dict, payload: dict):
        action = str(payload.get("action", "")).strip().lower()
        if action not in {"create", "pause", "resume", "finish"}:
            self.send_json({"error": "Quiz session action must be create, pause, resume, or finish."}, status=400)
            return
        session_payload = payload.get("session", {})
        if not isinstance(session_payload, dict):
            session_payload = {}
        session_id = str(
            payload.get("quizSessionId")
            or session_payload.get("quizSessionId")
            or session_payload.get("id")
            or ""
        ).strip()
        if not session_id:
            self.send_json({"error": "Quiz session ID is required."}, status=400)
            return

        with DATA_LOCK:
            progress = load_json(LEARNER_FILE, {"progress": {}, "sessions": {}})
            anonymous_id = user["anonymous_user_id"]
            user_sessions = progress.setdefault("sessions", {}).setdefault(anonymous_id, {})
            now = utc_now()

            if action == "create":
                raw_question_ids = session_payload.get("questionIds", [])
                if not isinstance(raw_question_ids, list):
                    self.send_json({"error": "Quiz session question list is invalid."}, status=400)
                    return
                question_ids = [str(record_id).strip() for record_id in raw_question_ids if str(record_id).strip()]
                if not question_ids:
                    self.send_json({"error": "Quiz session must include at least one question."}, status=400)
                    return
                if session_id in user_sessions or len(set(question_ids)) != len(question_ids):
                    raise community.Problem("Use a new quiz ID and distinct questions.", 409)
                bank, ledger, mode = feedback_snapshot()
                answer_orders, session_rounds = {}, {}

                raw_answer_orders = session_payload.get("answerOrders", {})
                if not isinstance(raw_answer_orders, dict):
                    raw_answer_orders = {}
                for record_id in question_ids:
                    question = bank.get("questions", {}).get(record_id)
                    if not question:
                        self.send_json({"error": f"Question not found: {record_id}."}, status=404)
                        return
                    row = community.current(ledger, mode, question)
                    if community.state(question, row) not in community.ACTIVE:
                        raise community.Problem("A question was withdrawn. Refresh to choose a new set.", 409)
                    session_rounds[record_id] = row["round"]
                    raw_order = raw_answer_orders.get(record_id, [])
                    if raw_order:
                        order = [str(letter).strip() for letter in raw_order if str(letter).strip()]
                        option_letters = set(question.get("options", {}).keys())
                        if set(order) != option_letters or len(order) != len(option_letters):
                            self.send_json({"error": f"Answer order is invalid for {record_id}."}, status=400)
                            return
                        answer_orders[record_id] = order
                criteria = {
                    "requestedCount": int(session_payload.get("requestedCount") or len(question_ids)),
                    "filter": str(session_payload.get("filter", "all")),
                    "domain": str(session_payload.get("domain", "all")),
                    "topicGroup": str(session_payload.get("topicGroup", "all")),
                    "topic": str(session_payload.get("topic", "all")),
                }
                session = {
                    "quizSessionId": session_id,
                    "createdAt": now,
                    "updatedAt": now,
                    "status": "active",
                    "requestedCount": criteria["requestedCount"],
                    "criteria": criteria,
                    "questionIds": question_ids,
                    "answerOrders": answer_orders,
                    "rounds": session_rounds,
                    "answers": {},
                }
                user_sessions[session_id] = session
            else:
                session = user_sessions.get(session_id)
                if not isinstance(session, dict):
                    self.send_json({"error": "Quiz session not found."}, status=404)
                    return
                if session.get("status") == "finished" and action != "finish":
                    raise community.Problem("This quiz is already complete.", 409)
                status_by_action = {"pause": "paused", "resume": "active", "finish": "finished"}
                session["status"] = status_by_action[action]
                session["updatedAt"] = now

            answers = [answer for answer in session.get("answers", {}).values() if isinstance(answer, dict)]
            session["answeredCount"] = len(answers)
            session["correctCount"] = sum(1 for answer in answers if answer.get("correct"))
            session["incorrectCount"] = session["answeredCount"] - session["correctCount"]
            session["unansweredCount"] = max(0, len(session.get("questionIds", [])) - session["answeredCount"])
            save_json(LEARNER_FILE, progress)

        self.send_json({"ok": True, "session": session})

    def save_learner_answer(self, user: dict, payload: dict):
        record_id = str(payload.get("recordId", ""))
        selected = str(payload.get("selected", ""))
        quiz_session_id = str(payload.get("quizSessionId", "")).strip()
        with DATA_LOCK:
            bank, ledger, mode = feedback_snapshot()
            question = bank["questions"].get(record_id)
            row = community.checked(ledger, mode, question, payload)
            if community.state(question, row) not in community.ACTIVE:
                raise community.Problem("Another learner’s vote moved this item out of practice.", 409)
            progress = load_json(LEARNER_FILE, {"progress": {}, "sessions": {}})
            anonymous_id = user["anonymous_user_id"]
            session = progress.get("sessions", {}).get(anonymous_id, {}).get(quiz_session_id)
            if not session or session.get("status") != "active" or record_id not in session["questionIds"]:
                raise community.Problem("Resume the quiz to answer this question.", 409)
            if session.get("rounds", {}).get(record_id, row["round"]) != row["round"]:
                raise community.Problem("This question has changed since you started.", 409)
            if record_id in session.get("answers", {}):
                raise community.Problem("This answer has already been saved.", 409)
            display_order = session.get("answerOrders", {}).get(record_id) or sorted(question["options"])
            option_letters = set(question.get("options", {}).keys())
            if selected not in option_letters:
                self.send_json({"error": "Selected answer is invalid."}, status=400)
                return
            if display_order and (set(display_order) != option_letters or len(display_order) != len(option_letters)):
                self.send_json({"error": "Displayed answer order does not match this question."}, status=400)
                return
            user_progress = progress.setdefault("progress", {}).setdefault(anonymous_id, {})
            previous = user_progress.get(record_id, {})
            answered_at = utc_now()
            key = question["answer"]
            correct = selected == key
            attempt = {
                "selected": selected, "correct": correct, "answeredAt": answered_at,
                "round": row["round"], "version": row["version"],
                "quizSessionId": quiz_session_id, "displayOrder": display_order,
                "displaySelected": chr(65 + display_order.index(selected)),
                "displayCorrect": chr(65 + display_order.index(key)),
            }
            user_progress[record_id] = {
                "selected": selected, "correctAnswer": key, "correct": correct,
                "version": row["version"], "attempts": int(previous.get("attempts", 0)) + 1,
                "answeredAt": answered_at, "history": (previous.get("history") or []) + [attempt],
            }
            answers = session.setdefault("answers", {})
            answers[record_id] = attempt
            session.update(updatedAt=answered_at, answeredCount=len(answers),
                           correctCount=sum(1 for a in answers.values() if a["correct"]),
                           unansweredCount=len(session["questionIds"]) - len(answers))
            session["incorrectCount"] = len(answers) - session["correctCount"]
            save_json(LEARNER_FILE, progress)
        self.send_json({"ok": True, "record": user_progress[record_id], "session": session,
                        "answer": key, "rationale": question.get("rationale"), "citation": question.get("citation")})

    def require_user(self) -> tuple[str, dict] | tuple[None, None]:
        auth = self.headers.get("Authorization", "")
        token = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
        email_hash, user = user_from_token(token)
        if not user:
            self.send_json({"error": "Authentication required."}, status=401)
            return None, None
        return email_hash, user

    def require_admin(self) -> bool:
        supplied = self.headers.get("X-Admin-Token", "")
        if not supplied or not hmac.compare_digest(supplied, admin_token()):
            self.send_json({"error": "Admin token required."}, status=401)
            return False
        return True

    def read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length == 0:
            return {}
        if length < 0 or length > 16 * 1024 * 1024:
            raise community.Problem("Invalid request size.", 413)
        try:
            obj = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise community.Problem("Invalid JSON.")
        if not isinstance(obj, dict):
            raise community.Problem("Expected a JSON object.")
        return obj

    def send_json(self, payload, status: int = 200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def serve_static(self, path: str):
        if path in {"", "/"}:
            path = "/index.html"
        if path in {"/index.html", "/app.js", "/styles.css"}:
            resolved = BETA_WEB / path[1:]
        elif path in {"/assets/bamc-fellowship-logo.png", "/assets/emsqbank-logo.png",
                      "/assets/landing-ambulance-hero.png"}:
            resolved = WEB_ROOT / path[1:]
        else:
            self.send_error(404)
            return
        content_type = mimetypes.guess_type(str(resolved))[0] or "application/octet-stream"
        data = resolved.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if resolved.suffix in {".html", ".js", ".css"}:
            self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)
