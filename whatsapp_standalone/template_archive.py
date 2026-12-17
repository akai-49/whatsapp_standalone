"""Build and read `WhatsApp Template Archive` snapshots for deleted templates."""

import json

import frappe

ARCHIVE_DOCTYPE = "WhatsApp Template Archive"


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
