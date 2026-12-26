"""Give the WhatsApp chat of CRM 16.10 the messages of `frappe_whatsapp`.

CRM draws its chat with the screens of Frappe's own `whatsapp` app. Sites with `frappe_whatsapp` do not
have that app, so `override_whitelisted_methods` in hooks.py sends the server calls of these screens to
this app. `get_messages` is the read side. `publish_after_commit` makes an open chat load new messages.
"""

import html
import json
import os
import re
from urllib.parse import unquote, urlparse

import frappe
import frappe.permissions

from whatsapp_standalone.echoes import MAPS_BASE_URL
from whatsapp_standalone.media_files import put_last_upload_first
from whatsapp_standalone.template_archive import (
	ARCHIVE_DOCTYPE,
	SNAPSHOT_FIELD,
	parse_archive_snapshot,
)

VALIDATE_ACCESS_METHOD = "crm.api.whatsapp.validate_access"
CHAT_DOCTYPES = ("CRM Lead", "CRM Deal")
MESSAGE_DOCTYPE = "WhatsApp Message"
TEMPLATE_DOCTYPE = "WhatsApp Templates"
BUTTON_DOCTYPE = "WhatsApp Button"
FILE_DOCTYPE = "File"
TEMPLATE_MESSAGE_TYPE = "Template"
REACTION_CONTENT_TYPE = "reaction"
HEADER_MEDIA_TYPES = frozenset({"image", "video", "document"})
SAFE_URL_PREFIXES = ("/", "http://", "https://")
REALTIME_EVENT = "whatsapp_message"
ERROR_TITLE = "WhatsApp chat view decoration failed"

MESSAGE_FIELDS = [
	"name",
	"creation",
	"owner",
	"type",
	"to",
	"from",
	"message",
	"message_type",
	"content_type",
	"message_id",
	"status",
	"failure_reason",
	"attach",
	"is_reply",
	"reply_to_message_id",
	"template",
	"template_archive",
	"template_parameters",
	"template_header_parameters",
	"reference_doctype",
	"reference_name",
]
TEMPLATE_FIELDS = ["name", "template_name", "template", "header", "header_type", "footer"]

# The page compares these words exactly. Every other value draws no tick or no icon.
STATUS_LABELS = {
	"success": "Sent",
	"sent": "Sent",
	"delivered": "Delivered",
	"read": "Read",
	"failed": "Failed",
}
BUTTON_TYPES = {"Call Phone": "Phone Number", "Visit Website": "URL"}
MIME_TYPES = {"image": "image/*", "video": "video/*", "audio": "audio/*"}
DOCUMENT_MIME_TYPE = "application/octet-stream"

# Characters that the page's `formatWhatsAppMessage` turns into markup.
_FORMATTER_ENTITIES = (
	("_", "&#95;"),
	("*", "&#42;"),
	("~", "&#126;"),
	("`", "&#96;"),
	("-", "&#45;"),
	(".", "&#46;"),
)

_LOCATION_URL_RE = re.compile(rf"(?<!\S)({re.escape(MAPS_BASE_URL)}-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?)(?!\S)")


@frappe.whitelist()
def get_messages(references: str) -> list[dict]:
	"""Return the WhatsApp messages of leads and deals, oldest first, as CRM's chat reads them.

	Args:
		references: JSON list of `[doctype, docname]` pairs. The first one is the record of the page. The page
			of a deal also names its lead.

	Raises:
		frappe.ValidationError: `references` is not such a list, or the first record is no lead or deal.
		frappe.PermissionError: the user has no sales role, or may not read the first record.
	"""
	pairs = _parse_references(references)
	if not pairs:
		return []
	check_access(*pairs[0])
	# A user can have a deal, but not the lead that it came from. CRM skips the history of such a lead too.
	pairs = pairs[:1] + [
		(doctype, name)
		for doctype, name in pairs[1:]
		if is_in_readable_chat({"reference_doctype": doctype, "reference_name": name})
	]

	messages = []
	for doctype, name in pairs:
		messages += _get_rows(
			{
				"reference_doctype": doctype,
				"reference_name": name,
				"content_type": ["!=", REACTION_CONTENT_TYPE],
			}
		)
	messages.sort(key=lambda msg: msg["creation"])

	files = {}
	try:
		perm_cache = dict.fromkeys(pairs, True)
		_fill_live_templates(messages)
		_restore_archived_templates(messages)
		_apply_replies(messages, perm_cache)
		_apply_reactions(messages, perm_cache)
		files = _get_files(messages)
		_decorate_template_media(messages, files)
		_decorate_location_links(messages)
	except Exception:
		frappe.log_error(title=ERROR_TITLE, message=frappe.get_traceback())

	return [_to_page_row(msg, files.get(msg["name"], {})) for msg in messages]


def check_access(doctype: str | None, name: str | None) -> None:
	"""Raise unless the user has a sales role and may read this lead or deal."""
	frappe.get_attr(VALIDATE_ACCESS_METHOD)()
	if doctype not in CHAT_DOCTYPES or not name:
		frappe.throw("WhatsApp chats belong to a lead or a deal.")
	frappe.has_permission(doctype, "read", name, throw=True)


def get_template_buttons(templates: list[str]) -> dict[str, list[dict]]:
	"""Return the buttons of each `WhatsApp Templates` record, by its name, as CRM's chat reads them."""
	rows = frappe.get_all(
		BUTTON_DOCTYPE,
		filters={"parenttype": TEMPLATE_DOCTYPE, "parent": ["in", templates]},
		fields=["parent", "button_type", "button_label", "website_url", "phone_number"],
		order_by="idx asc",
	)
	buttons = {}
	for row in rows:
		buttons.setdefault(row["parent"], []).append(_to_page_button(row))
	return buttons


def apply_template_parameters(text: str | None, raw_params) -> str:
	"""Put `raw_params`, a list or its JSON, into `{{1}}`, `{{2}}`, ... of `text`. Return `""` without text."""
	if not text or not isinstance(text, str):
		return ""
	try:
		params = json.loads(raw_params) if isinstance(raw_params, str) else raw_params
	except ValueError:
		return text
	if isinstance(params, list):
		for position, param in enumerate(params, start=1):
			text = text.replace(f"{{{{{position}}}}}", str(param))
	return text


def publish_after_commit(doc, method=None) -> None:
	"""Tell open chats of the record to load again, after the commit so that they see the new row."""
	ref_doctype = doc.get("reference_doctype")
	ref_name = doc.get("reference_name")
	if not ref_doctype or not ref_name:
		return

	frappe.publish_realtime(
		REALTIME_EVENT,
		{"reference_doctype": ref_doctype, "reference_name": ref_name, "reference_docname": ref_name},
		doctype=ref_doctype,
		docname=ref_name,
		after_commit=True,
	)


def _parse_references(references: str) -> list[tuple[str, str]]:
	"""Read the page's JSON list of `[doctype, docname]` pairs, without duplicates."""
	try:
		pairs = json.loads(references or "[]")
	except ValueError:
		pairs = None
	if not isinstance(pairs, list):
		frappe.throw("references must be a JSON list of [doctype, docname] pairs.")

	for pair in pairs:
		# A list in place of a name would reach the database as a filter.
		is_pair = isinstance(pair, list) and len(pair) == 2
		if not is_pair or not all(part and isinstance(part, str) for part in pair):
			frappe.throw("Each reference must be a [doctype, docname] pair.")
	return list(dict.fromkeys(tuple(pair) for pair in pairs))


def _get_rows(filters: dict) -> list[dict]:
	"""Return the `WhatsApp Message` rows that match `filters`, oldest first."""
	rows = frappe.get_all(MESSAGE_DOCTYPE, filters=filters, fields=MESSAGE_FIELDS, order_by="creation asc")
	for row in rows:
		# CRM 16.7 saved the address of a file as its text when the user wrote no caption.
		if row["attach"] and row["message"] == row["attach"]:
			row["message"] = None
	return rows


def _to_page_row(msg: dict, file: dict) -> dict:
	"""Return `msg` with exactly the keys and words that CRM's chat reads.

	Args:
		msg: a `WhatsApp Message` row. The parts of its template, reply and reactions are optional,
			because an error can stop the functions that add them.
		file: the `File` row of `msg["attach"]`, or an empty dict.
	"""
	is_template = msg["message_type"] == TEMPLATE_MESSAGE_TYPE
	media_url = msg["attach"] if not is_template and _is_safe_url(msg["attach"]) else ""
	text = msg["message"] or ""
	if not text and not media_url:
		text = _describe_kind(msg)

	return {
		"name": msg["name"],
		"creation": msg["creation"],
		"direction": msg["type"] or "",
		"to": msg["to"] or "",
		"from": msg["from"] or "",
		"message": text,
		"message_id": msg["message_id"] or "",
		"status": STATUS_LABELS.get((msg["status"] or "").lower(), ""),
		"error_message": msg["failure_reason"] or "",
		"reference_doctype": msg["reference_doctype"],
		"reference_docname": msg["reference_name"],
		"is_template": is_template,
		"template_name": msg.get("template_name") or "",
		"template": msg.get("body") or "",
		"header": msg.get("header") or "",
		"footer": msg.get("footer") or "",
		"buttons": msg.get("buttons") or [],
		"media_url": media_url,
		"mime_type": MIME_TYPES.get(msg["content_type"], DOCUMENT_MIME_TYPE) if media_url else "",
		"file_name": file.get("file_name") or "",
		"file_size": file.get("file_size") or 0,
		"reactions": msg.get("reactions") or [],
		"context_message_id": msg.get("context_message_id") or "",
		"reply_message": msg.get("reply_message") or "",
		"reply_to": msg.get("reply_to") or "",
		"reply_to_direction": msg.get("reply_to_direction") or "",
	}


def _to_page_button(button: dict) -> dict:
	"""Return a `WhatsApp Button` row with the keys and words that CRM's chat reads."""
	button_type = button.get("button_type") or ""
	return {
		"button_type": BUTTON_TYPES.get(button_type, button_type),
		"button_text": button.get("button_label") or "",
		"url": button.get("website_url") or "",
		"phone_number": button.get("phone_number") or "",
	}


def _fill_live_templates(messages: list[dict]) -> None:
	"""Add the parts of the live template to each template message that still has one."""
	template_messages = [
		msg for msg in messages if msg["message_type"] == TEMPLATE_MESSAGE_TYPE and msg["template"]
	]
	if not template_messages:
		return

	names = list({msg["template"] for msg in template_messages})
	rows = frappe.get_all(TEMPLATE_DOCTYPE, filters={"name": ["in", names]}, fields=TEMPLATE_FIELDS)
	templates = {row["name"]: row for row in rows}
	buttons = get_template_buttons(names)
	for msg in template_messages:
		if template := templates.get(msg["template"]):
			_fill_template(msg, template, buttons.get(msg["template"], []))


def _restore_archived_templates(messages: list[dict]) -> None:
	"""Add the parts of a deleted template from its `WhatsApp Template Archive` snapshot.

	A message with a missing or unreadable snapshot stays without them.
	"""
	candidates = [
		msg
		for msg in messages
		if msg["message_type"] == TEMPLATE_MESSAGE_TYPE and "body" not in msg and msg["template_archive"]
	]
	if not candidates:
		return

	rows = frappe.get_all(
		ARCHIVE_DOCTYPE,
		filters={"name": ["in", list({msg["template_archive"] for msg in candidates})]},
		fields=["name", SNAPSHOT_FIELD],
	)
	snapshots = {row["name"]: parse_archive_snapshot(row[SNAPSHOT_FIELD]) for row in rows}
	for msg in candidates:
		if snapshot := snapshots.get(msg["template_archive"]):
			_fill_template(msg, snapshot, [_to_page_button(row) for row in snapshot.get("buttons") or []])


def _fill_template(msg: dict, template: dict, buttons: list[dict]) -> None:
	"""Add the parts of `template` to `msg`, with the values that were sent. `msg["template"]` stays the link."""
	msg["template_name"] = template.get("template_name")
	msg["body"] = apply_template_parameters(template.get("template"), msg["template_parameters"])
	msg["header"] = apply_template_parameters(template.get("header"), msg["template_header_parameters"])
	msg["header_type"] = template.get("header_type")
	msg["footer"] = template.get("footer")
	msg["buttons"] = buttons


def _get_files(messages: list[dict]) -> dict[str, dict]:
	"""Return the `File` row of each message that has one, by the name of the message."""
	# `attach` of a template is percent-encoded, `File.file_url` is not.
	urls = {url for msg in messages if msg["attach"] for url in (msg["attach"], unquote(msg["attach"]))}
	if not urls:
		return {}

	rows = {}
	for row in frappe.get_all(
		FILE_DOCTYPE,
		filters={"file_url": ["in", list(urls)]},
		fields=["file_url", "file_name", "file_size", "owner", "creation"],
		order_by="creation asc",
	):
		rows.setdefault(row["file_url"], []).append(row)

	files = {}
	for msg in messages:
		attach = msg["attach"] or ""
		if found := rows.get(attach) or rows.get(unquote(attach)):
			files[msg["name"]] = _pick_file(msg, found)
	return files


def _pick_file(msg: dict, files: list[dict]) -> dict:
	"""Return the row of `files`, the oldest first, that has the name the customer knows."""
	if msg["type"] == "Outgoing" and msg["message_type"] != TEMPLATE_MESSAGE_TYPE:
		uploaded_before = [file for file in files if file["creation"] <= msg["creation"]]
		files = put_last_upload_first(uploaded_before, msg["owner"]) or files
	return files[0]


def _decorate_template_media(messages: list[dict], files: dict[str, dict]) -> None:
	"""Put the header media of each template message above its text."""
	for msg in messages:
		attach = msg["attach"]
		if msg["message_type"] != TEMPLATE_MESSAGE_TYPE or not _is_safe_url(attach):
			continue
		file_name = files.get(msg["name"], {}).get("file_name") or _get_basename(attach)
		header_html = _build_media_header_html(_resolve_header_media_type(msg), attach, file_name)
		msg["body"] = f"{header_html}{msg.get('body') or ''}"


def _resolve_header_media_type(msg: dict) -> str:
	"""Return the media type of a template header, for example `image`, or `""` without media."""
	content_type = (msg["content_type"] or "").lower()
	if content_type in HEADER_MEDIA_TYPES:
		return content_type
	header_type = msg.get("header_type")
	return header_type.lower() if isinstance(header_type, str) else ""


def _build_media_header_html(media_type: str, url: str, file_name: str) -> str:
	"""Return escaped HTML for the media of a template header, or `""` for another type."""
	safe_url = _encode_for_whatsapp_formatter(html.escape(url, quote=True))
	if media_type == "image":
		return f'<img src="{safe_url}" class="h-40 rounded-5 mb-2" />'
	if media_type == "video":
		return f'<video src="{safe_url}" controls class="h-40 rounded-5 mb-2"></video>'
	if media_type == "document":
		# The page removes `target`, so without `download` the file would replace the CRM page.
		safe_name = _encode_for_whatsapp_formatter(html.escape(file_name, quote=True))
		return f'<a href="{safe_url}" download class="underline">{safe_name}</a><br>'
	return ""


def _get_basename(url: str) -> str:
	"""Return the decoded last part of `url` as a file name."""
	return os.path.basename(urlparse(unquote(url)).path) or "Document"


def _is_safe_url(url: str | None) -> bool:
	"""Return True only for relative `/...` (non-protocol-relative) or http(s) URLs."""
	if not isinstance(url, str):
		return False
	stripped = url.strip()
	return stripped.startswith(SAFE_URL_PREFIXES) and not stripped.startswith("//")


def _encode_for_whatsapp_formatter(text: str) -> str:
	"""Encode the characters that the page's `formatWhatsAppMessage` turns into markup."""
	for char, entity in _FORMATTER_ENTITIES:
		text = text.replace(char, entity)
	return text


def _decorate_location_links(messages: list[dict]) -> None:
	"""Turn standalone Google Maps coordinate URLs in non-template text messages into links."""
	for msg in messages:
		body = msg["message"]
		if (
			msg["message_type"] == TEMPLATE_MESSAGE_TYPE
			or msg["content_type"] != "text"
			or not body
			or MAPS_BASE_URL not in body
		):
			continue
		msg["message"] = _LOCATION_URL_RE.sub(
			lambda m: (
				f'<a href="{m.group(1)}" rel="noopener noreferrer" '
				f'style="text-decoration:underline">{m.group(1)}</a>'
			),
			body,
		)


def has_reference_read_permission(row: dict, cache: dict[tuple[str, str], bool]) -> bool:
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


def is_in_readable_chat(message: dict) -> bool:
	"""Return True if the message belongs to a lead or deal that the user may read."""
	return bool(
		message["reference_doctype"] in CHAT_DOCTYPES
		and message["reference_name"]
		and has_reference_read_permission(message, {})
	)


def _apply_reactions(messages: list[dict], perm_cache: dict[tuple[str, str], bool]) -> None:
	"""Add the newest reaction of each side to its message, also from other records that the user may read."""
	by_id = {msg["message_id"]: msg for msg in messages if msg["message_id"]}
	if not by_id:
		return

	newest = {}
	for reaction in frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={"content_type": REACTION_CONTENT_TYPE, "reply_to_message_id": ["in", list(by_id)]},
		fields=[
			"reply_to_message_id",
			"message",
			"type",
			"from",
			"to",
			"reference_doctype",
			"reference_name",
		],
		order_by="creation asc",
	):
		target_id = reaction["reply_to_message_id"]
		if _numbers_match(by_id[target_id], reaction) and has_reference_read_permission(reaction, perm_cache):
			newest.setdefault(target_id, {})[reaction["type"]] = reaction["message"]

	for target_id, emojis in newest.items():
		# An empty emoji takes the reaction back.
		by_id[target_id]["reactions"] = [
			{"emoji": emoji, "direction": direction} for direction, emoji in emojis.items() if emoji
		]


def _apply_replies(messages: list[dict], perm_cache: dict[tuple[str, str], bool]) -> None:
	"""Add the quote to each reply, also from other records of the same number that the user may read."""
	replies = [msg for msg in messages if msg["is_reply"] and msg["reply_to_message_id"]]
	if not replies:
		return

	in_chat = {msg["message_id"]: msg for msg in messages if msg["message_id"]}
	elsewhere = _get_messages_by_id({msg["reply_to_message_id"] for msg in replies} - in_chat.keys())
	for reply in replies:
		target_id = reply["reply_to_message_id"]
		target = in_chat.get(target_id) or elsewhere.get(target_id)
		if (
			not target
			or not _numbers_match(reply, target)
			or not has_reference_read_permission(target, perm_cache)
		):
			continue

		reply["context_message_id"] = target_id
		reply["reply_message"] = _get_quote(target)
		reply["reply_to_direction"] = target["type"]
		# The page jumps to this message when the user clicks the quote.
		reply["reply_to"] = target["name"] if target_id in in_chat else ""


def _get_messages_by_id(message_ids: set[str]) -> dict[str, dict]:
	"""Return the messages with these WhatsApp ids, with the text of their templates."""
	if not message_ids:
		return {}
	rows = _get_rows({"message_id": ["in", list(message_ids)]})
	_fill_live_templates(rows)
	_restore_archived_templates(rows)
	return {row["message_id"]: row for row in rows}


def _get_quote(target: dict) -> str:
	"""Return the text that a reply quotes. The record name of a template never shows."""
	if target["message_type"] == TEMPLATE_MESSAGE_TYPE:
		return target.get("body") or ""
	return target["message"] or _describe_kind(target)


def _describe_kind(msg: dict) -> str:
	"""Return what stands in for the text of a message that has none, for example `[image]`."""
	return f"[{msg['content_type']}]" if msg["content_type"] else ""


def _numbers_match(msg_a: dict, msg_b: dict) -> bool:
	"""Return True if both messages belong to the same non-empty customer phone number."""
	num_a = get_customer_number(msg_a)
	num_b = get_customer_number(msg_b)
	return bool(num_a and num_b and num_a == num_b)


def get_customer_number(msg: dict) -> str:
	"""Extract digits of the customer number (`from` for Incoming, `to` for Outgoing)."""
	raw = msg.get("from") if msg.get("type") == "Incoming" else msg.get("to")
	if not isinstance(raw, str):
		return ""
	return "".join(ch for ch in raw if ch.isdigit())
