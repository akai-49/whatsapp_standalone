"""Sync messages sent from the WhatsApp Business mobile app into `WhatsApp Message`.

In Coexistence mode Meta reports each message typed in the Business app as an
`smb_message_echoes` webhook. `frappe_whatsapp` logs that webhook but does not save it.
"""

import json
from datetime import UTC, datetime

import frappe
import requests

ECHO_FIELD = "smb_message_echoes"
WEBHOOK_LOG_TEMPLATE = "Webhook"
ECHO_STATUS = "sent"
SAVE_POINT = "whatsapp_echo"
MEDIA_ECHO_TYPES = frozenset({"image", "video", "audio", "document", "sticker"})
DEFAULT_FILE_EXTENSION = "bin"
REQUEST_TIMEOUT_SECONDS = 30
MEDIA_DOWNLOAD_ERROR_TITLE = "WhatsApp echo media download failed"
MAPS_BASE_URL = "https://maps.google.com/?q="


def sync_message_echoes(doc, method=None):
	"""Save the Business-app echoes in a webhook log as outgoing WhatsApp messages.

	`after_insert` hook of `WhatsApp Notification Log`.

	Args:
		doc: the `WhatsApp Notification Log` that holds the raw webhook in `meta_data`.
		method: the doc event name; not used.

	Side effects: inserts `WhatsApp Message` documents. Never raises: a failure is rolled
	back to a savepoint and written to the Error Log, so the webhook itself still succeeds.
	"""
	if doc.template != WEBHOOK_LOG_TEMPLATE:
		return
	for echo, phone_id in _get_echoes(doc.meta_data):
		frappe.db.savepoint(SAVE_POINT)
		try:
			_save_echo(echo, phone_id)
		except Exception:
			frappe.db.rollback(save_point=SAVE_POINT)
			frappe.log_error(title="WhatsApp echo sync failed", message=frappe.get_traceback())


def _get_echoes(meta_data):
	"""Return `(echo, phone_number_id)` pairs from a raw webhook payload; empty if it has none."""
	try:
		payload = json.loads(meta_data)
		changes = [change for entry in payload["entry"] for change in entry["changes"]]
	except (TypeError, ValueError, KeyError):
		return []
	pairs = []
	for change in changes:
		if not isinstance(change, dict) or change.get("field") != ECHO_FIELD:
			continue
		value = change.get("value")
		if not isinstance(value, dict):
			continue
		metadata = value.get("metadata")
		phone_id = metadata.get("phone_number_id") if isinstance(metadata, dict) else None
		for echo in value.get("message_echoes") or []:
			pairs.append((echo, phone_id))
	return pairs


def _save_echo(echo, phone_id):
	"""Insert one echo as an outgoing message, unless it is unsupported or already saved.

	Side effects: one `WhatsApp Message` insert; CRM's hooks link it to the lead or deal.
	"""
	values = _get_message_values(echo)
	if not values or frappe.db.exists("WhatsApp Message", {"message_id": values["message_id"]}):
		return
	account = phone_id and frappe.db.get_value("WhatsApp Account", {"phone_id": phone_id}, "name")
	if account:
		values["whatsapp_account"] = account

	message = frappe.get_doc(values)
	# The message is already delivered. Without this, frappe_whatsapp sends every new
	# outgoing message to Meta and the customer would get it twice.
	message.send_outgoing = lambda: None
	message.insert(ignore_permissions=True)
	sent_at = _parse_echo_timestamp(echo.get("timestamp"))
	if sent_at is not None:
		local_sent_at = frappe.utils.convert_utc_to_system_timezone(sent_at).replace(tzinfo=None)
		message.db_set("creation", local_sent_at, update_modified=False)

	if echo.get("type") in MEDIA_ECHO_TYPES and account:
		_attach_echo_media(message, echo, account)


def _parse_echo_timestamp(raw_timestamp) -> datetime | None:
	"""Convert a Unix epoch timestamp to a naive UTC datetime, or None if invalid."""
	if not raw_timestamp:
		return None
	try:
		return datetime.fromtimestamp(int(raw_timestamp), UTC).replace(tzinfo=None)
	except (TypeError, ValueError, OverflowError, OSError):
		return None


def _attach_echo_media(message, echo: dict, account: str) -> None:
	"""Download echo media from Graph API and attach it to the saved `WhatsApp Message`."""
	echo_type = echo["type"]
	media_obj = echo.get(echo_type) or {}
	media_id = media_obj.get("id")
	if not media_id:
		return

	try:
		account_doc = frappe.get_doc("WhatsApp Account", account)
		token = account_doc.get_password("token")
		base_url = f"{account_doc.url}/{account_doc.version}/"
		headers = {"Authorization": f"Bearer {token}"}

		meta_resp = requests.get(f"{base_url}{media_id}/", headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
		if meta_resp.status_code != 200:
			return
		media_data = meta_resp.json()
		media_url = media_data.get("url")
		if not media_url:
			return

		media_resp = requests.get(media_url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
		if media_resp.status_code != 200:
			return

		mime_type = media_data.get("mime_type") or ""
		ext = _extension_from_mime(mime_type)
		file_name = media_obj.get("filename") or f"{frappe.generate_hash(length=10)}.{ext}"
		file_doc = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": file_name,
				"attached_to_doctype": "WhatsApp Message",
				"attached_to_name": message.name,
				"content": media_resp.content,
				"attached_to_field": "attach",
				"is_private": 1,
			}
		).save(ignore_permissions=True)

		message.attach = file_doc.file_url
		message.save(ignore_permissions=True)
	except Exception:
		frappe.log_error(title=MEDIA_DOWNLOAD_ERROR_TITLE, message=frappe.get_traceback())


def _get_message_values(echo):
	"""Map an echo to `WhatsApp Message` field values, or None if it cannot be saved."""
	echo_type = echo.get("type")
	recipient = echo.get("to") or echo.get("to_user_id")
	if not (echo.get("id") and recipient):
		return None

	if echo_type == "text":
		body = echo.get("text", {}).get("body")
		if not body:
			return None
		content = {"message": body, "content_type": "text"}
	elif echo_type == "reaction":
		reaction = echo.get("reaction", {})
		content = {
			"message": reaction.get("emoji") or "",
			"content_type": "reaction",
			"reply_to_message_id": reaction.get("message_id"),
		}
	elif echo_type in MEDIA_ECHO_TYPES:
		media_obj = echo.get(echo_type) or {}
		content = {
			"message": media_obj.get("caption") or "",
			"content_type": "image" if echo_type == "sticker" else echo_type,
		}
	elif echo_type == "contacts":
		content = {
			"message": format_contacts(echo.get("contacts")),
			"content_type": "text",
		}
	elif echo_type == "location":
		content = {
			"message": format_location(echo.get("location")),
			"content_type": "text",
		}
	else:
		return None

	values = {
		"doctype": "WhatsApp Message",
		"type": "Outgoing",
		"to": recipient,
		"message_id": echo["id"],
		"status": ECHO_STATUS,
		**content,
	}
	context = echo.get("context")
	if isinstance(context, dict) and context.get("id") and "forwarded" not in context:
		values["is_reply"] = 1
		values["reply_to_message_id"] = context["id"]
	return values


def _extension_from_mime(mime_type: str) -> str:
	"""Extract file extension from a MIME type, stripping `; parameters` such as `; codecs=opus`."""
	base_mime = mime_type.split(";", 1)[0].strip()
	if "/" in base_mime:
		subtype = base_mime.split("/", 1)[1].strip()
		if subtype:
			return subtype
	return DEFAULT_FILE_EXTENSION


def format_contacts(contacts) -> str:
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

	# CRM's chat view turns "- " anywhere in a message into a bullet.
	return "\n".join(lines).replace("- ", "\u2013 ") if lines else "Shared contact"


def format_location(location) -> str:
	"""Format a Meta `location` object into readable plain text with a map link."""
	if not isinstance(location, dict):
		return "Shared location"

	parts = [p for p in (location.get("name"), location.get("address")) if p]
	lat = location.get("latitude")
	lng = location.get("longitude")
	if lat is not None and lng is not None:
		parts.append(f"{MAPS_BASE_URL}{lat},{lng}")

	# CRM's chat view turns "- " anywhere in a message into a bullet.
	return "\n".join(parts).replace("- ", "\u2013 ") if parts else "Shared location"
