"""Auto-populate media attachments on outgoing WhatsApp template messages.

`frappe_whatsapp` requires `doc.attach` (and `doc.content_type`) to be set when sending a
template with an IMAGE, VIDEO, or DOCUMENT header, even when the template already defines a
`sample` file. Frappe CRM's `send_whatsapp_template` does not pass `attach`, so outgoing
template messages fail with Meta #132012 unless `attach` is filled from `template.sample`
before `WhatsAppMessage.before_insert` sends the request.
"""

from urllib.parse import quote, urlparse

import frappe

OUTGOING_TYPE = "Outgoing"
MEDIA_HEADER_TYPES = ("IMAGE", "VIDEO", "DOCUMENT")


def populate_template_media(doc, method=None):
	"""Fill `doc.attach` and `doc.content_type` from the template's `sample` when missing.

	Called from `WhatsAppMessageTemplateMediaMixin.before_insert` before
	`WhatsAppMessage.before_insert` sends the message to Meta.

	Args:
		doc: the `WhatsApp Message` being inserted.
		method: the doc event name; not used.
	"""
	if doc.get("type") != OUTGOING_TYPE or not doc.get("use_template") or not doc.get("template"):
		return
	if doc.get("attach"):
		return

	template = frappe.db.get_value(
		"WhatsApp Templates",
		doc.get("template"),
		["header_type", "sample"],
		as_dict=True,
	)
	if not template:
		return

	header_type = (template.get("header_type") or "").upper()
	sample = template.get("sample")
	if header_type not in MEDIA_HEADER_TYPES or not sample:
		return

	doc.attach = _encode_media_path(sample)
	if not doc.get("content_type"):
		doc.content_type = header_type.lower()


def _encode_media_path(path: str) -> str:
	"""Percent-encode spaces and unsafe characters in local file paths for Meta `link` URLs."""
	parsed = urlparse(path)
	if parsed.scheme in ("http", "https"):
		encoded_path = quote(parsed.path, safe="/%")
		return parsed._replace(path=encoded_path).geturl()
	return quote(path, safe="/%")


class WhatsAppMessageTemplateMediaMixin:
	"""Extend `WhatsApp Message` so template media is populated before `frappe_whatsapp` sends."""

	def before_insert(self):
		populate_template_media(self)
		super().before_insert()
