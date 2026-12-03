"""Webhook adapter for `frappe_whatsapp.utils.webhook.webhook`.

Meta can send multiple entries, changes, messages or statuses in one webhook POST,
and can send message types (`contacts`, `location`, `unsupported`) or sender shapes
(`from_user_id` without `from`, `reaction` without `emoji`) that upstream
`frappe_whatsapp` crashes on or drops.

This adapter splits each webhook into single-item payloads, normalises unsupported
message shapes into text/reaction shapes upstream understands, deduplicates retried
messages by `message_id`, ignores status callbacks for unknown `message_id`s after
logging them, and isolates each item in a database savepoint.
"""

import json

import frappe
from frappe_whatsapp.utils import webhook as upstream_webhook

from whatsapp_standalone.delivery_errors import record_status_error

SAVE_POINT = "whatsapp_webhook_item"
MESSAGE_DOCTYPE = "WhatsApp Message"
LOG_DOCTYPE = "WhatsApp Notification Log"
LOG_TEMPLATE = "Webhook"
MESSAGES_FIELD = "messages"
PASSTHROUGH_MESSAGE_TYPES = frozenset(
	{
		"text",
		"reaction",
		"interactive",
		"order",
		"image",
		"audio",
		"video",
		"document",
		"button",
	}
)
MAPS_BASE_URL = "https://maps.google.com/?q="
ERROR_TITLE = "WhatsApp webhook item failed"


@frappe.whitelist(allow_guest=True)
def webhook():
	"""Handle Meta GET verification and POST webhook events via `override_whitelisted_methods`."""
	if frappe.request.method == "GET":
		return upstream_webhook.get()

	data = frappe.local.form_dict
	items = split_payload(data)
	if not items:
		_log_payload(data)
		return

	original_form_dict = frappe.local.form_dict
	try:
		for item in items:
			_process_item(item)
	finally:
		frappe.local.form_dict = original_form_dict


def split_payload(data: dict) -> list[dict]:
	"""Split a Meta webhook payload into single-message or single-change payloads."""
	if not isinstance(data, dict) or not isinstance(data.get("entry"), list):
		return []

	items = []
	base = {k: v for k, v in data.items() if k != "entry"}
	for entry in data["entry"]:
		if not isinstance(entry, dict) or not isinstance(entry.get("changes"), list):
			continue
		entry_base = {k: v for k, v in entry.items() if k != "changes"}
		for change in entry["changes"]:
			if not isinstance(change, dict):
				continue
			items.extend(_split_change(base, entry_base, change))
	return items


def normalise_message(message: dict) -> dict:
	"""Normalise a Meta message dict into a shape upstream `frappe_whatsapp` accepts."""
	msg = dict(message)
	if not msg.get("from") and msg.get("from_user_id"):
		msg["from"] = msg["from_user_id"]

	msg_type = msg.get("type")
	if msg_type == "reaction":
		reaction = dict(msg.get("reaction") or {})
		reaction.setdefault("emoji", "")
		msg["reaction"] = reaction
	elif msg_type == "contacts":
		msg["type"] = "text"
		msg["text"] = {"body": _format_contacts(msg.get("contacts"))}
	elif msg_type == "location":
		msg["type"] = "text"
		msg["text"] = {"body": _format_location(msg.get("location"))}
	elif msg_type not in PASSTHROUGH_MESSAGE_TYPES:
		msg["type"] = "text"
		msg["text"] = {"body": f"[Unsupported message type: {msg_type or 'unknown'}]"}

	return msg


def _split_change(base: dict, entry_base: dict, change: dict) -> list[dict]:
	"""Split one `change` object into single-item payloads."""
	field = change.get("field")
	value = change.get("value")
	if field != MESSAGES_FIELD or not isinstance(value, dict):
		return [_wrap_change(base, entry_base, change)]

	messages = value.get("messages")
	statuses = value.get("statuses")
	items = []

	if isinstance(messages, list):
		msg_value_base = {k: v for k, v in value.items() if k != "statuses"}
		for message in messages:
			if not isinstance(message, dict):
				continue
			single_value = {**msg_value_base, "messages": [normalise_message(message)]}
			items.append(_wrap_change(base, entry_base, {**change, "value": single_value}))

	if isinstance(statuses, list):
		status_value_base = {k: v for k, v in value.items() if k != "messages"}
		for status in statuses:
			if not isinstance(status, dict):
				continue
			single_value = {**status_value_base, "statuses": [status]}
			items.append(_wrap_change(base, entry_base, {**change, "value": single_value}))

	if not items:
		items.append(_wrap_change(base, entry_base, change))
	return items


def _wrap_change(base: dict, entry_base: dict, change: dict) -> dict:
	"""Wrap a single change back into a full Meta webhook envelope."""
	return {**base, "entry": [{**entry_base, "changes": [change]}]}


def _process_item(item: dict) -> None:
	"""Dispatch one split payload item to upstream `post()` inside a savepoint."""
	change = item["entry"][0]["changes"][0]
	value = change.get("value") if isinstance(change.get("value"), dict) else {}

	status_payload = None
	if change.get("field") == MESSAGES_FIELD:
		messages = value.get("messages")
		if isinstance(messages, list) and messages:
			msg_id = messages[0].get("id")
			if msg_id and frappe.db.exists(MESSAGE_DOCTYPE, {"message_id": msg_id}):
				return

		statuses = value.get("statuses")
		if isinstance(statuses, list) and statuses:
			status_payload = statuses[0]
			status_id = status_payload.get("id")
			if not status_id or not frappe.db.exists(MESSAGE_DOCTYPE, {"message_id": status_id}):
				_log_payload(item)
				return

	frappe.db.savepoint(SAVE_POINT)
	try:
		frappe.local.form_dict = item
		upstream_webhook.post()
		if status_payload:
			record_status_error(status_payload)
	except Exception:
		frappe.db.rollback(save_point=SAVE_POINT)
		traceback_text = frappe.get_traceback()
		payload_json = json.dumps(item, default=str)
		try:
			_log_payload(item)
		except Exception:
			pass
		frappe.log_error(
			title=ERROR_TITLE,
			message=f"{traceback_text}\n\nPayload:\n{payload_json}",
		)


def _log_payload(data) -> None:
	"""Insert a `WhatsApp Notification Log` entry for a webhook payload."""
	frappe.get_doc(
		{
			"doctype": LOG_DOCTYPE,
			"template": LOG_TEMPLATE,
			"meta_data": json.dumps(data, default=str),
		}
	).insert(ignore_permissions=True)


def _format_contacts(contacts) -> str:
	"""Format a Meta `contacts` list into readable plain text."""
	if not isinstance(contacts, list) or not contacts:
		return "Shared contact"

	lines = []
	for contact in contacts:
		if not isinstance(contact, dict):
			continue
		name_obj = contact.get("name") or {}
		name = name_obj.get("formatted_name") or name_obj.get("first_name") or ""
		phones = [
			p.get("phone") or p.get("wa_id")
			for p in (contact.get("phones") or [])
			if isinstance(p, dict) and (p.get("phone") or p.get("wa_id"))
		]
		if name and phones:
			lines.append(f"{name}: {', '.join(phones)}")
		elif name:
			lines.append(name)
		elif phones:
			lines.append(", ".join(phones))

	return "\n".join(lines) if lines else "Shared contact"


def _format_location(location) -> str:
	"""Format a Meta `location` object into readable plain text with a map link."""
	if not isinstance(location, dict):
		return "Shared location"

	parts = [p for p in (location.get("name"), location.get("address")) if p]
	lat = location.get("latitude")
	lng = location.get("longitude")
	if lat is not None and lng is not None:
		parts.append(f"{MAPS_BASE_URL}{lat},{lng}")

	return "\n".join(parts) if parts else "Shared location"
