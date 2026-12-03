"""Decorate CRM's WhatsApp chat view and publish realtime updates after commit.

Wraps `crm.api.whatsapp.get_whatsapp_messages` via `override_whitelisted_methods`:
1. Calls CRM's original method first so CRM's permission check always applies.
2. Prepends template header media (image, video, or safe document link) above template body.
3. Resolves cross-record reactions and reply quotes for the same customer phone number.
4. Publishes the `whatsapp_message` realtime event with `after_commit=True` on `on_update`.
"""

import html
import os
from urllib.parse import unquote, urlparse

import frappe

CRM_GET_MESSAGES_METHOD = "crm.api.whatsapp.get_whatsapp_messages"
MESSAGE_DOCTYPE = "WhatsApp Message"
TEMPLATE_DOCTYPE = "WhatsApp Templates"
FILE_DOCTYPE = "File"
MEDIA_CONTENT_TYPES = frozenset({"image", "video", "document"})
SAFE_URL_PREFIXES = ("/", "http://", "https://")
REALTIME_EVENT = "whatsapp_message"
ERROR_TITLE = "WhatsApp chat view decoration failed"

# Characters interpreted by CRM's `formatWhatsAppMessage` regexes in WhatsAppArea.vue.
_FORMATTER_ENTITIES = (
	("_", "&#95;"),
	("*", "&#42;"),
	("~", "&#126;"),
	("`", "&#96;"),
	("-", "&#45;"),
	(".", "&#46;"),
)


@frappe.whitelist()
def get_whatsapp_messages(reference_doctype: str, reference_name: str) -> list:
	"""Return CRM's WhatsApp messages decorated with template media and cross-record links."""
	messages = frappe.get_attr(CRM_GET_MESSAGES_METHOD)(reference_doctype, reference_name)
	if not isinstance(messages, list) or not messages:
		return messages

	try:
		_decorate_template_media(messages)
		_decorate_failure_reasons(messages)
		_apply_cross_record_reactions(messages)
		_apply_cross_record_replies(messages)
	except Exception:
		frappe.log_error(title=ERROR_TITLE, message=frappe.get_traceback())

	return messages


def publish_after_commit(doc, method=None) -> None:
	"""Emit `whatsapp_message` realtime event after DB commit so CRM reloads see new rows."""
	ref_doctype = doc.get("reference_doctype")
	ref_name = doc.get("reference_name")
	if not ref_doctype or not ref_name:
		return

	frappe.publish_realtime(
		REALTIME_EVENT,
		{"reference_doctype": ref_doctype, "reference_name": ref_name},
		doctype=ref_doctype,
		docname=ref_name,
		after_commit=True,
	)


def _decorate_template_media(messages: list[dict]) -> None:
	"""Prepend template header media HTML above `message['template']` when `attach` is set."""
	for msg in messages:
		if not isinstance(msg, dict) or msg.get("message_type") != "Template":
			continue
		attach = msg.get("attach")
		if not attach or not _is_safe_url(attach):
			continue

		media_type = _resolve_template_media_type(msg)
		if media_type not in MEDIA_CONTENT_TYPES:
			continue

		header_html = _build_media_header_html(media_type, attach)
		if not header_html:
			continue

		body = msg.get("template") or ""
		msg["template"] = f"{header_html}{body}"


def _resolve_template_media_type(msg: dict) -> str:
	"""Return lowercased media type (`image`, `video`, `document`) for a template message."""
	content_type = (msg.get("content_type") or "").lower()
	if content_type in MEDIA_CONTENT_TYPES:
		return content_type

	template_name = msg.get("template_name")
	if template_name:
		header_type = frappe.db.get_value(
			TEMPLATE_DOCTYPE,
			{"template_name": template_name},
			"header_type",
		)
		if header_type:
			return header_type.lower()
	return ""


def _build_media_header_html(media_type: str, url: str) -> str:
	"""Build sanitized, formatter-safe HTML for a template media header."""
	safe_url = _encode_for_whatsapp_formatter(html.escape(url, quote=True))
	if media_type == "image":
		return f'<img src="{safe_url}" class="h-40 rounded-5 mb-2" />'
	if media_type == "video":
		return f'<video src="{safe_url}" controls class="h-40 rounded-5 mb-2"></video>'
	if media_type == "document":
		file_name = _resolve_document_name(url)
		safe_name = _encode_for_whatsapp_formatter(html.escape(file_name, quote=True))
		return (
			f'<a href="{safe_url}" target="&#95;blank" rel="noopener noreferrer" class="underline">'
			f"{safe_name}</a><br>"
		)
	return ""


def _resolve_document_name(url: str) -> str:
	"""Return `File.file_name` for `url`, falling back to its decoded basename."""
	decoded = unquote(url)
	candidates = [decoded, url] if decoded != url else [url]
	for candidate in candidates:
		file_name = frappe.db.get_value(FILE_DOCTYPE, {"file_url": candidate}, "file_name")
		if file_name:
			return file_name

	basename = os.path.basename(urlparse(decoded).path)
	return basename or "Document"


def _is_safe_url(url: str) -> bool:
	"""Return True only for relative `/...` (non-protocol-relative) or http(s) URLs."""
	if not isinstance(url, str):
		return False
	stripped = url.strip()
	if stripped.startswith("//"):
		return False
	return stripped.startswith(SAFE_URL_PREFIXES)


def _encode_for_whatsapp_formatter(text: str) -> str:
	"""Encode characters matched by CRM's `formatWhatsAppMessage` regexes as HTML entities."""
	for char, entity in _FORMATTER_ENTITIES:
		text = text.replace(char, entity)
	return text


def _decorate_failure_reasons(messages: list[dict]) -> None:
	"""Append `failure_reason` under failed messages, escaped for `formatWhatsAppMessage`."""
	failed_names = [
		m["name"]
		for m in messages
		if isinstance(m, dict) and m.get("status") == "failed" and m.get("name")
	]
	if not failed_names:
		return

	rows = frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={"name": ["in", failed_names]},
		fields=["name", "failure_reason"],
	)
	reasons = {row["name"]: row["failure_reason"] for row in rows if row.get("failure_reason")}
	if not reasons:
		return

	for msg in messages:
		if not isinstance(msg, dict):
			continue
		reason = reasons.get(msg.get("name"))
		if not reason:
			continue
		safe_reason = _encode_for_whatsapp_formatter(html.escape(reason, quote=True))
		note_html = f'<div class="mt-1 text-xs text-ink-red-3">{safe_reason}</div>'
		if msg.get("message_type") == "Template":
			msg["template"] = f"{msg.get('template') or ''}{note_html}"
		else:
			msg["message"] = f"{msg.get('message') or ''}{note_html}"


def _apply_cross_record_reactions(messages: list[dict]) -> None:
	"""Apply reactions from other records when the customer phone number matches."""
	by_id = {}
	for msg in messages:
		if isinstance(msg, dict) and msg.get("message_id"):
			by_id[msg["message_id"]] = msg

	if not by_id:
		return

	reactions = frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={
			"content_type": "reaction",
			"reply_to_message_id": ["in", list(by_id.keys())],
		},
		fields=["content_type", "reply_to_message_id", "message", "type", "from", "to", "creation"],
		order_by="creation asc",
	)

	for reaction in reactions:
		target = by_id.get(reaction.get("reply_to_message_id"))
		if not target:
			continue
		if not _numbers_match(target, reaction):
			continue
		target["reaction"] = reaction.get("message") or ""


def _apply_cross_record_replies(messages: list[dict]) -> None:
	"""Populate reply quote fields for replies whose target is on another record of the same number."""
	missing_replies = [
		msg
		for msg in messages
		if isinstance(msg, dict)
		and msg.get("is_reply")
		and msg.get("reply_to_message_id")
		and not msg.get("reply_to")
	]
	if not missing_replies:
		return

	target_ids = list({m["reply_to_message_id"] for m in missing_replies})
	targets = frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={"message_id": ["in", target_ids]},
		fields=["name", "message_id", "type", "from", "to", "message", "message_type", "template", "profile_name"],
	)
	targets_by_id = {t["message_id"]: t for t in targets if t.get("message_id")}

	for reply_msg in missing_replies:
		target = targets_by_id.get(reply_msg["reply_to_message_id"])
		if not target or not _numbers_match(reply_msg, target):
			continue

		quote = target.get("message")
		if target.get("message_type") == "Template":
			quote = target.get("template")
		reply_msg["reply_message"] = quote
		reply_msg["reply_to"] = target.get("name")
		reply_msg["reply_to_type"] = target.get("type")
		reply_msg["reply_to_from"] = (
			target.get("profile_name") or target.get("from") if target.get("from") else None
		)


def _numbers_match(msg_a: dict, msg_b: dict) -> bool:
	"""Return True if both messages belong to the same non-empty customer phone number."""
	num_a = _customer_number(msg_a)
	num_b = _customer_number(msg_b)
	return bool(num_a and num_b and num_a == num_b)


def _customer_number(msg: dict) -> str:
	"""Extract digits of the customer number (`from` for Incoming, `to` for Outgoing)."""
	raw = msg.get("from") if msg.get("type") == "Incoming" else msg.get("to")
	if not isinstance(raw, str):
		return ""
	return "".join(ch for ch in raw if ch.isdigit())
