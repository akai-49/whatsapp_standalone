"""Build and read `WhatsApp Template Archive` snapshots for deleted templates."""

import json

import frappe

ARCHIVE_DOCTYPE = "WhatsApp Template Archive"
TEMPLATE_DOCTYPE = "WhatsApp Templates"
SNAPSHOT_FIELD = "snapshot"


def build_template_archive(template_doc) -> dict:
	"""Build field values for a `WhatsApp Template Archive` row from `template_doc`.

	Args:
		template_doc: the `WhatsApp Templates` document (or stand-in) being deleted.

	Returns:
		A dict ready to pass to `frappe.get_doc(...)` with metadata fields,
		deletion timestamp/user, and JSON `snapshot`.
	"""
	raw_snapshot = (
		template_doc.as_dict()
		if callable(getattr(template_doc, "as_dict", None))
		else {
			key: value
			for key, value in vars(template_doc).items()
			if not key.startswith("_") and not callable(value)
		}
	)
	return {
		"doctype": ARCHIVE_DOCTYPE,
		"template_name": getattr(template_doc, "template_name", None),
		"actual_name": getattr(template_doc, "actual_name", None),
		"language_code": getattr(template_doc, "language_code", None),
		"category": getattr(template_doc, "category", None),
		"status": getattr(template_doc, "status", None),
		"meta_template_id": getattr(template_doc, "id", None),
		"whatsapp_account": getattr(template_doc, "whatsapp_account", None),
		"deleted_on": frappe.utils.now_datetime(),
		"deleted_by": frappe.session.user,
		"snapshot": json.dumps(raw_snapshot, default=str),
	}


def parse_archive_snapshot(raw_snapshot) -> dict:
	"""Parse an archive `snapshot` JSON payload into a dict, returning `{}` on invalid input.

	Args:
		raw_snapshot: JSON string, dict, or None stored on `WhatsApp Template Archive`.

	Returns:
		A dict representing the archived template, or `{}` when missing or malformed.
	"""
	if isinstance(raw_snapshot, dict):
		return raw_snapshot
	if not isinstance(raw_snapshot, str) or not raw_snapshot:
		return {}
	try:
		parsed = json.loads(raw_snapshot)
	except (TypeError, ValueError):
		return {}
	return parsed if isinstance(parsed, dict) else {}


def get_message_template_field(msg, field: str):
	"""Read a template field from `msg`'s live template or fallback `WhatsApp Template Archive`.

	Args:
		msg: a `WhatsApp Message` dict or Document-like object.
		field: field name on `WhatsApp Templates` (and key in archive `snapshot`).

	Returns:
		The field value from the live template when `template` is set and resolves to a
		non-None value; otherwise from `template_archive`'s snapshot JSON; or `None`.
	"""
	template_name = _read_field(msg, "template")
	if template_name:
		value = frappe.db.get_value(TEMPLATE_DOCTYPE, template_name, field)
		if value is not None:
			return value

	archive_name = _read_field(msg, "template_archive")
	if not archive_name:
		return None

	raw_snapshot = frappe.db.get_value(ARCHIVE_DOCTYPE, archive_name, SNAPSHOT_FIELD)
	return parse_archive_snapshot(raw_snapshot).get(field)


def _read_field(msg, key: str):
	"""Read `key` from a dict or Document-like object."""
	if isinstance(msg, dict) or hasattr(msg, "get"):
		return msg.get(key)
	return getattr(msg, key, None)
