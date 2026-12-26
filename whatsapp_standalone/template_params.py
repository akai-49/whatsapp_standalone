"""Resolve `Link` -> `User` template parameters to the user's full name.

`frappe_whatsapp`'s `send_template` calls `ref_doc.get_formatted(field_name)`, which
returns the User's email/ID for fields like `lead_owner`. When `doc.flags.custom_ref_doc`
is set, `send_template` reads values from that dict instead.
"""

import types
from collections.abc import Iterable

import frappe

OUTGOING_TYPE = "Outgoing"
TEMPLATE_DOCTYPE = "WhatsApp Templates"
USER_DOCTYPE = "User"


def populate_template_params(doc) -> None:
	"""Populate `doc.flags.custom_ref_doc` with User full names for User Link fields."""
	flags = getattr(doc, "flags", None)
	if (
		doc.get("type") != OUTGOING_TYPE
		or not doc.get("template")
		or doc.get("message_id")
		or doc.get("body_param") is not None
		or getattr(flags, "custom_ref_doc", None)
		or not doc.get("reference_doctype")
		or not doc.get("reference_name")
	):
		return

	template = frappe.db.get_value(
		TEMPLATE_DOCTYPE,
		doc.get("template"),
		["sample_values", "field_names"],
		as_dict=True,
	)
	field_names = get_field_names(template) if template else []
	if not field_names:
		return

	ref_doc = frappe.get_doc(doc.get("reference_doctype"), doc.get("reference_name"))
	if flags is None:
		doc.flags = types.SimpleNamespace()
	doc.flags.custom_ref_doc = get_field_values(ref_doc, field_names)


def get_field_names(template: dict) -> list[str]:
	"""Return the fields that fill `{{1}}`, `{{2}}`, ... of a template, in this order.

	As in `frappe_whatsapp`, a template without `sample_values` has none, and `sample_values` holds the
	names when `field_names` is empty.
	"""
	if not template.get("sample_values"):
		return []
	raw_fields = template.get("field_names") or template.get("sample_values")
	return [name.strip() for name in raw_fields.split(",") if name.strip()]


def get_field_values(ref_doc, field_names: Iterable[str]) -> dict[str, str]:
	"""Return the text of each field of `ref_doc` as a template shows it."""
	meta = frappe.get_meta(ref_doc.get("doctype"))
	return {name: _resolve_field_value(ref_doc, meta, name) for name in field_names}


def _resolve_field_value(ref_doc, meta, field_name: str):
	"""Return the User's full name for a Link->User field when set, else `get_formatted`."""
	df = meta.get_field(field_name) if meta else None
	if df and df.fieldtype == "Link" and df.options == USER_DOCTYPE:
		user_id = ref_doc.get(field_name)
		if user_id:
			full_name = frappe.db.get_value(USER_DOCTYPE, user_id, "full_name")
			if full_name:
				return full_name
	return ref_doc.get_formatted(field_name)
