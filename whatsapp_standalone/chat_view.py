"""Decorate CRM's WhatsApp chat view and publish realtime updates after commit.

Wraps `crm.api.whatsapp.get_whatsapp_messages` via `override_whitelisted_methods`:
1. Calls CRM's original method first so CRM's permission check always applies.
2. Prepends template header media (image, video, or safe document link) above template body.
3. Resolves cross-record reactions and reply quotes for the same customer phone number.
4. Publishes the `whatsapp_message` realtime event with `after_commit=True` on `on_update`.
"""

import html
import json
import os
import re
from urllib.parse import unquote, urlparse

import frappe
import frappe.permissions

from whatsapp_standalone.echoes import MAPS_BASE_URL
from whatsapp_standalone.template_archive import (
	ARCHIVE_DOCTYPE,
	SNAPSHOT_FIELD,
	get_message_template_field,
	parse_archive_snapshot,
)

CRM_GET_MESSAGES_METHOD = "crm.api.whatsapp.get_whatsapp_messages"
MESSAGE_DOCTYPE = "WhatsApp Message"
TEMPLATE_DOCTYPE = "WhatsApp Templates"
TEMPLATE_MESSAGE_TYPE = "Template"
FILE_DOCTYPE = "File"
MEDIA_CONTENT_TYPES = frozenset({"image", "video", "document"})
MEDIA_CAPTION_TYPES = frozenset({"image", "video"})
ATTACH_PATH_PREFIXES = ("/files/", "/private/files/")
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

_LOCATION_URL_RE = re.compile(
	rf"(?<!\S)({re.escape(MAPS_BASE_URL)}-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?)(?!\S)"
)


@frappe.whitelist()
def get_whatsapp_messages(reference_doctype: str, reference_name: str) -> list:
	"""Return CRM's WhatsApp messages decorated with template media and cross-record links."""
	messages = frappe.get_attr(CRM_GET_MESSAGES_METHOD)(reference_doctype, reference_name)
	if not isinstance(messages, list) or not messages:
		return messages

	try:
		perm_cache: dict[tuple[str, str], bool] = {}
		_restore_archived_templates(messages)
		_decorate_template_media(messages)
		_decorate_location_links(messages)
		_decorate_failure_reasons(messages)
		_apply_cross_record_reactions(messages, perm_cache)
		_apply_cross_record_replies(messages, perm_cache)
	except Exception:
		frappe.log_error(title=ERROR_TITLE, message=frappe.get_traceback())

	_sanitize_null_strings(messages)
	return messages


def _sanitize_null_strings(messages: list[dict]) -> None:
	"""Convert None to empty string for text fields expected by CRM's WhatsAppArea.vue."""
	for msg in messages:
		if not isinstance(msg, dict):
			continue
		if "message" in msg and msg["message"] is None:
			msg["message"] = ""
		if msg.get("is_reply") and "reply_message" in msg and msg["reply_message"] is None:
			msg["reply_message"] = ""
		if msg.get("message_type") == TEMPLATE_MESSAGE_TYPE and "template" in msg and msg["template"] is None:
			msg["template"] = ""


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


def _restore_archived_templates(messages: list[dict]) -> None:
	"""Fill template text, header, and footer from `WhatsApp Template Archive` when `template` is empty.

	Args:
		messages: list of message dicts returned by CRM's `get_whatsapp_messages`.

	Side effects:
		Mutates archived Template message dicts in place (`template`, `template_name`,
		`header`, `footer`, and `template_archive`). Leaves fields empty on missing or bad JSON.
	"""
	candidates = [
		msg
		for msg in messages
		if isinstance(msg, dict)
		and msg.get("message_type") == TEMPLATE_MESSAGE_TYPE
		and not msg.get("template")
		and msg.get("name")
	]
	if not candidates:
		return

	msg_rows = frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={"name": ["in", [msg["name"] for msg in candidates]]},
		fields=["name", "template_archive"],
	)
	archive_by_msg = {
		row["name"]: row["template_archive"]
		for row in msg_rows
		if isinstance(row, dict) and row.get("name") and row.get("template_archive")
	}
	if not archive_by_msg:
		return

	archive_names = list(dict.fromkeys(archive_by_msg.values()))
	archive_rows = frappe.get_all(
		ARCHIVE_DOCTYPE,
		filters={"name": ["in", archive_names]},
		fields=["name", SNAPSHOT_FIELD],
	)
	snapshots_by_archive = {
		row["name"]: parse_archive_snapshot(row.get(SNAPSHOT_FIELD))
		for row in archive_rows
		if isinstance(row, dict) and row.get("name")
	}

	for msg in candidates:
		archive_name = archive_by_msg.get(msg["name"])
		snapshot = snapshots_by_archive.get(archive_name) if archive_name else None
		if not snapshot:
			continue

		msg["template_archive"] = archive_name
		msg["template_name"] = snapshot.get("template_name") or ""
		msg["template"] = _apply_template_parameters(
			snapshot.get("template"),
			msg.get("template_parameters"),
		)
		msg["header"] = _apply_template_parameters(
			snapshot.get("header"),
			msg.get("template_header_parameters"),
		)
		msg["footer"] = snapshot.get("footer") or ""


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

	if msg.get("template_archive"):
		header_type = get_message_template_field(
			{"template_archive": msg["template_archive"]},
			"header_type",
		)
		if header_type:
			return header_type.lower()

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


def _decorate_location_links(messages: list[dict]) -> None:
	"""Turn standalone Google Maps coordinate URLs in non-template text messages into links."""
	for msg in messages:
		if (
			not isinstance(msg, dict)
			or msg.get("message_type") == TEMPLATE_MESSAGE_TYPE
			or msg.get("content_type") != "text"
		):
			continue
		body = msg.get("message")
		if not isinstance(body, str) or MAPS_BASE_URL not in body:
			continue
		msg["message"] = _LOCATION_URL_RE.sub(
			lambda m: (
				f'<a href="{m.group(1)}" rel="noopener noreferrer" '
				f'style="text-decoration:underline">{m.group(1)}</a>'
			),
			body,
		)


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
		elif (
			msg.get("content_type") in MEDIA_CAPTION_TYPES
			and isinstance(msg.get("message"), str)
			and msg["message"].startswith(ATTACH_PATH_PREFIXES)
		):
			msg["message"] = note_html
		else:
			msg["message"] = f"{msg.get('message') or ''}{note_html}"


def _has_reference_read_permission(row: dict, cache: dict[tuple[str, str], bool]) -> bool:
	"""Return True if `row` has no reference document or the user can read it."""
	ref_dt = row.get("reference_doctype")
	ref_dn = row.get("reference_name")
	if not ref_dt or not ref_dn:
		return True

	key = (ref_dt, ref_dn)
	if key not in cache:
		# Loading a deleted document would tell the user its name, so look for it first.
		cache[key] = bool(
			frappe.db.exists(ref_dt, ref_dn)
			and frappe.permissions.has_permission(ref_dt, ptype="read", doc=ref_dn, print_logs=False)
		)
	return cache[key]


def _parse_template_parameters(text: str, parameters: list) -> str:
	"""Substitute `{{1}}`, `{{2}}`, ... placeholders in `text` matching CRM's formatter."""
	for idx, param in enumerate(parameters, start=1):
		text = text.replace("{{" + str(idx) + "}}", str(param))
	return text


def _apply_template_parameters(text: str | None, raw_params) -> str:
	"""Substitute JSON-encoded or list `raw_params` into `text`, returning `""` when `text` is empty."""
	if not text:
		return ""
	if raw_params:
		try:
			params = json.loads(raw_params) if isinstance(raw_params, str) else raw_params
			if isinstance(params, list):
				return _parse_template_parameters(text, params)
		except (TypeError, ValueError):
			pass
	return text


def _render_template_quote(target: dict) -> str:
	"""Render a Template message body with its parameters; never return the template record name."""
	template_body = get_message_template_field(target, "template")
	if not template_body:
		return ""
	return _apply_template_parameters(template_body, target.get("template_parameters"))


def _resolve_reply_quote(target: dict) -> str:
	"""Return a non-None string quote for `target`, falling back to `[<content_type>]` or `""`."""
	if target.get("message_type") == "Template":
		return _render_template_quote(target)

	quote = target.get("message") or ""
	if not quote:
		content_type = target.get("content_type")
		return f"[{content_type}]" if content_type else ""
	return str(quote)


def _apply_cross_record_reactions(
	messages: list[dict],
	perm_cache: dict[tuple[str, str], bool] | None = None,
) -> None:
	"""Apply reactions from other records when phone numbers match and user has read access."""
	by_id = {}
	for msg in messages:
		if isinstance(msg, dict) and msg.get("message_id"):
			by_id[msg["message_id"]] = msg

	if not by_id:
		return

	if perm_cache is None:
		perm_cache = {}

	reactions = frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={
			"content_type": "reaction",
			"reply_to_message_id": ["in", list(by_id.keys())],
		},
		fields=[
			"content_type",
			"reply_to_message_id",
			"message",
			"type",
			"from",
			"to",
			"creation",
			"reference_doctype",
			"reference_name",
		],
		order_by="creation asc",
	)

	for reaction in reactions:
		target = by_id.get(reaction.get("reply_to_message_id"))
		if not target:
			continue
		if not _numbers_match(target, reaction):
			continue
		if not _has_reference_read_permission(reaction, perm_cache):
			continue
		target["reaction"] = reaction.get("message") or ""


def _apply_cross_record_replies(
	messages: list[dict],
	perm_cache: dict[tuple[str, str], bool] | None = None,
) -> None:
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

	if perm_cache is None:
		perm_cache = {}

	visible_names = {m.get("name") for m in messages if isinstance(m, dict) and m.get("name")}
	target_ids = list({m["reply_to_message_id"] for m in missing_replies})
	targets = frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={"message_id": ["in", target_ids]},
		fields=[
			"name",
			"message_id",
			"type",
			"from",
			"to",
			"content_type",
			"message",
			"message_type",
			"template",
			"template_archive",
			"template_parameters",
			"profile_name",
			"reference_doctype",
			"reference_name",
		],
	)
	targets_by_id = {t["message_id"]: t for t in targets if t.get("message_id")}

	for reply_msg in missing_replies:
		target = targets_by_id.get(reply_msg["reply_to_message_id"])
		if not target or not _numbers_match(reply_msg, target):
			continue
		if not _has_reference_read_permission(target, perm_cache):
			continue

		target_name = target.get("name")
		reply_msg["reply_message"] = _resolve_reply_quote(target)
		reply_msg["reply_to"] = target_name if target_name in visible_names else reply_msg.get("name")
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
