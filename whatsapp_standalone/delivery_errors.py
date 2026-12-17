"""Track Meta WhatsApp delivery failure reasons and block Marketing resends during cooldown.

When Meta returns a `failed` status webhook with `errors[0]`, stores `failure_code`,
`failure_reason`, and `failed_at` on `WhatsApp Message` (and clears them on `delivered`
or `read`). For error code `131049` (per-user marketing template limit), blocks
re-sending Marketing templates to that number for `RESEND_WAIT_HOURS` unless the
customer messages in first.
"""

from datetime import UTC, datetime, timedelta

import frappe

from whatsapp_standalone.template_archive import get_message_template_field

MARKETING_LIMIT_CODE = "131049"
MARKETING_LIMIT_MESSAGE = (
	"Not delivered: Meta limits marketing messages to this person. "
	"Wait at least 24 hours, or ask them to message you first."
)
RESEND_WAIT_HOURS = 24
MARKETING_CATEGORY = "MARKETING"
OUTGOING_TYPE = "Outgoing"
INCOMING_TYPE = "Incoming"
MESSAGE_DOCTYPE = "WhatsApp Message"
CLEARING_STATUSES = frozenset({"delivered", "read"})


def format_failure_reason(error: dict) -> str:
	"""Format a Meta status `errors[0]` dict into a user-facing reason string."""
	code = str(error.get("code") or "").strip()
	if code == MARKETING_LIMIT_CODE:
		return MARKETING_LIMIT_MESSAGE

	title = (error.get("title") or "").strip()
	error_data = error.get("error_data") if isinstance(error.get("error_data"), dict) else {}
	details = (error_data.get("details") or error.get("message") or "").strip()

	parts = [p for p in (title, details) if p]
	text = ": ".join(parts)
	if code and text:
		return f"{text} (code {code})"
	if code:
		return f"Delivery failed (code {code})"
	return text


def record_status_error(status: dict) -> None:
	"""Store or clear `failure_code`, `failure_reason`, and `failed_at` from a Meta status."""
	if not isinstance(status, dict):
		return
	msg_id = status.get("id")
	status_name = status.get("status")
	if not msg_id or not status_name:
		return

	name = frappe.db.get_value(MESSAGE_DOCTYPE, {"message_id": msg_id}, "name")
	if not name:
		return

	if status_name == "failed":
		errors = status.get("errors")
		if not isinstance(errors, list) or not errors or not isinstance(errors[0], dict):
			return
		error = errors[0]
		frappe.db.set_value(
			MESSAGE_DOCTYPE,
			name,
			{
				"failure_code": str(error.get("code") or ""),
				"failure_reason": format_failure_reason(error),
				"failed_at": _parse_timestamp(status.get("timestamp")),
			},
			update_modified=False,
		)
	elif status_name in CLEARING_STATUSES:
		frappe.db.set_value(
			MESSAGE_DOCTYPE,
			name,
			{"failure_code": None, "failure_reason": None, "failed_at": None},
			update_modified=False,
		)


def check_marketing_resend_allowed(doc) -> None:
	"""Throw if sending a Marketing template to a number hit by `131049` within 24 hours."""
	if (
		doc.get("type") != OUTGOING_TYPE
		or not (doc.get("template") or doc.get("template_archive"))
		or not doc.get("to")
		or doc.get("message_id")
	):
		return

	category = get_message_template_field(doc, "category")
	if (category or "").upper() != MARKETING_CATEGORY:
		return

	to_digits = _digits(doc.get("to"))
	if not to_digits:
		return

	cutoff = frappe.utils.now_datetime() - timedelta(hours=RESEND_WAIT_HOURS)
	recent_failures = frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={
			"type": OUTGOING_TYPE,
			"failure_code": MARKETING_LIMIT_CODE,
			"failed_at": [">=", cutoff],
		},
		fields=["to", "failed_at"],
	)
	matching_failed_ats = [
		row["failed_at"]
		for row in recent_failures
		if _digits(row.get("to")) == to_digits and row.get("failed_at") is not None
	]
	if not matching_failed_ats:
		return

	latest_failed_at = max(matching_failed_ats)
	recent_incoming = frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={
			"type": INCOMING_TYPE,
			"creation": [">=", latest_failed_at],
		},
		fields=["from", "creation"],
	)
	if any(
		_digits(row.get("from")) == to_digits
		and row.get("creation") is not None
		and row.get("creation") >= latest_failed_at
		for row in recent_incoming
	):
		return

	frappe.throw(MARKETING_LIMIT_MESSAGE)


def _parse_timestamp(raw_ts) -> datetime:
	"""Convert a Unix epoch timestamp string/int to naive system-timezone datetime."""
	if raw_ts:
		try:
			dt = datetime.fromtimestamp(int(raw_ts), UTC).replace(tzinfo=None)
			return frappe.utils.convert_utc_to_system_timezone(dt).replace(tzinfo=None)
		except (TypeError, ValueError, OSError):
			pass
	return frappe.utils.now_datetime()


def _digits(value) -> str:
	"""Extract ASCII digits from a phone number string."""
	if not isinstance(value, str):
		return ""
	return "".join(ch for ch in value if ch.isdigit())
