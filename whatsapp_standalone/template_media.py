"""Auto-populate media attachments on outgoing WhatsApp template messages.

`frappe_whatsapp` requires `doc.attach` (and `doc.content_type`) to be set when sending a
template with an IMAGE, VIDEO, or DOCUMENT header, even when the template already defines a
`sample` file. Frappe CRM's `send_whatsapp_template` does not pass `attach`, so outgoing
template messages fail with Meta #132012 unless `attach` is filled from `template.sample`
before `WhatsAppMessage.before_insert` sends the request.
"""

import os
from urllib.parse import quote, unquote, urlparse

import frappe
import requests

from whatsapp_standalone.delivery_errors import check_marketing_resend_allowed
from whatsapp_standalone.media_files import send_private_media_by_id
from whatsapp_standalone.template_params import populate_template_params

OUTGOING_TYPE = "Outgoing"
TEMPLATE_PAYLOAD_TYPE = "template"
MEDIA_HEADER_TYPES = ("IMAGE", "VIDEO", "DOCUMENT")
DEFAULT_DOCUMENT_FILENAME = "document.pdf"
ERROR_TITLE = "WhatsApp send failed"


def populate_template_media(doc, method=None):
	"""Fill `doc.attach` and `doc.content_type` from the template's `sample` when missing.

	Called from `WhatsAppMessageTemplateMediaMixin.before_insert` before
	`WhatsAppMessage.before_insert` sends the message to Meta.

	Args:
		doc: the `WhatsApp Message` being inserted.
		method: the doc event name; not used.
	"""
	if doc.get("type") != OUTGOING_TYPE or not doc.get("template") or doc.get("message_id"):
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


def _resolve_document_filename(attach: str | None, link: str | None) -> str:
	"""Return the `File.file_name` for an attachment, else the decoded URL basename.

	The oldest `File` counts. A customer who sends the document back adds a second one with a random name.
	"""
	for candidate in _attachment_candidates(attach):
		file_name = frappe.db.get_value("File", {"file_url": candidate}, "file_name", order_by="creation asc")
		if file_name:
			return file_name

	for raw in (attach, link):
		if raw:
			basename = os.path.basename(urlparse(unquote(raw)).path)
			if basename:
				return basename
	return DEFAULT_DOCUMENT_FILENAME


def _attachment_candidates(attach: str | None) -> list[str]:
	"""Return decoded and raw attachment paths to match `File.file_url`."""
	if not attach:
		return []
	decoded = unquote(attach)
	return [decoded, attach] if decoded != attach else [attach]


def _apply_header_media_fixes(doc, data: dict) -> None:
	"""Fix DOCUMENT header `filename` and add missing VIDEO header before `notify()`."""
	if not isinstance(data, dict) or data.get("type") != TEMPLATE_PAYLOAD_TYPE or not doc.get("template"):
		return

	header_type = frappe.db.get_value("WhatsApp Templates", doc.get("template"), "header_type")
	header_type = (header_type or "").upper()
	if header_type not in ("DOCUMENT", "VIDEO"):
		return

	template_payload = data.get("template")
	if not isinstance(template_payload, dict):
		return
	components = template_payload.setdefault("components", [])
	header = next((c for c in components if isinstance(c, dict) and c.get("type") == "header"), None)

	if header_type == "DOCUMENT" and header:
		for param in header.get("parameters", []):
			if (
				isinstance(param, dict)
				and param.get("type") == "document"
				and isinstance(param.get("document"), dict)
			):
				param["document"]["filename"] = _resolve_document_filename(
					doc.get("attach"),
					param["document"].get("link"),
				)
	elif header_type == "VIDEO" and not header and doc.get("attach"):
		attach = doc.get("attach")
		url = attach if attach.startswith("http") else f"{frappe.utils.get_url()}{attach}"
		components.append(
			{
				"type": "header",
				"parameters": [{"type": "video", "video": {"link": url}}],
			}
		)


class WhatsAppMessageTemplateMediaMixin:
	"""Extend `WhatsApp Message` so template media, params, and resend checks run cleanly."""

	def before_insert(self):
		"""Populate template media and user-link params before insert."""
		populate_template_media(self)
		populate_template_params(self)
		super().before_insert()

	def notify(self, data: dict):
		"""Check Marketing resend cooldown, fix media headers, upload private files, and delegate to `notify`.

		Raises:
			frappe.ValidationError: Meta refuses the message, or does not answer. The second one is also in the
				Error Log.
		"""
		if (
			isinstance(data, dict)
			and data.get("type") == TEMPLATE_PAYLOAD_TYPE
			and not self.get("message_id")
		):
			check_marketing_resend_allowed(self)
		_apply_header_media_fixes(self, data)

		# `frappe_whatsapp` takes the reason of an error from the last answer of Meta. Without one, or with a
		# page of a proxy, it stops with a Python error, and the user would read that one.
		frappe.flags.integration_request = None
		try:
			send_private_media_by_id(self, data)
			return super().notify(data)
		except (AttributeError, ValueError, requests.RequestException):
			frappe.log_error(title=ERROR_TITLE, message=frappe.get_traceback())
			frappe.throw("WhatsApp did not answer. Try again later.")
