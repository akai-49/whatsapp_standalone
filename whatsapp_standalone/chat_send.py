"""Open the WhatsApp chat of CRM 16.10, and send from it, with the records of `frappe_whatsapp`.

`chat_view.py` explains why CRM's calls come to this app. The functions here have the names and arguments of
the methods that they answer. The chat sends from the default outgoing account, so they do not use the
account that the page names.
"""

import frappe

from whatsapp_standalone.chat_view import (
	TEMPLATE_DOCTYPE,
	VALIDATE_ACCESS_METHOD,
	apply_template_parameters,
	check_access,
	get_template_buttons,
)
from whatsapp_standalone.template_params import get_field_names, get_field_values

ACCOUNT_DOCTYPE = "WhatsApp Account"
ACTIVE_STATUS = "Active"
APPROVED_STATUS = "APPROVED"


@frappe.whitelist()
def is_whatsapp_enabled() -> bool:
	"""Return True if this site can send. CRM shows its WhatsApp tab only then."""
	return bool(frappe.db.exists("DocType", ACCOUNT_DOCTYPE) and _get_outgoing_account())


@frappe.whitelist()
def get_conversation(reference_doctype: str, reference_docname: str, to: str) -> dict:
	"""Return the account that a message to `to` goes out from, as `{"account": name}`.

	Raises:
		frappe.PermissionError: the user has no sales role, or may not read the record.
	"""
	check_access(reference_doctype, reference_docname)
	return {"account": _get_outgoing_account()}


@frappe.whitelist()
def get_sendable_templates(
	reference_doctype: str,
	reference_docname: str | None = None,
	filters=None,
	account: str | None = None,
) -> list[dict]:
	"""Return the templates that the chat of a lead or deal can send, the last changed one first.

	Their texts show the values of the record, as the customer gets them. Without `reference_docname` the
	placeholders stay. CRM's page sends no `filters`, so they are not used.

	Raises:
		frappe.PermissionError: the user has no sales role, or may not read the record.
	"""
	if reference_docname:
		check_access(reference_doctype, reference_docname)
	else:
		frappe.get_attr(VALIDATE_ACCESS_METHOD)()

	templates = _get_approved_templates(reference_doctype)
	if not templates:
		return []

	field_names = {template["name"]: get_field_names(template) for template in templates}
	values = {}
	if reference_docname:
		values = get_field_values(
			frappe.get_doc(reference_doctype, reference_docname),
			{name for names in field_names.values() for name in names},
		)
	buttons = get_template_buttons(list(field_names))
	return [
		{
			"name": template["name"],
			"template_label": template["template_name"],
			"template_name": template["actual_name"] or template["template_name"],
			"language": template["language_code"] or "",
			"header_text": template["header"] or "",
			"message": apply_template_parameters(
				template["template"],
				[values[name] for name in field_names[template["name"]] if name in values],
			),
			"footer": template["footer"] or "",
			"buttons": buttons.get(template["name"], []),
		}
		for template in templates
	]


def _get_outgoing_account() -> str | None:
	"""Return the name of the account that `frappe_whatsapp` sends from, or None if there is no active one."""
	return frappe.db.get_value(ACCOUNT_DOCTYPE, {"is_default_outgoing": 1, "status": ACTIVE_STATUS}, "name")


def _get_approved_templates(reference_doctype: str) -> list[dict]:
	"""Return the approved templates of the outgoing account for this DocType, the last changed one first."""
	return frappe.get_all(
		TEMPLATE_DOCTYPE,
		filters={
			"status": APPROVED_STATUS,
			"for_doctype": ["in", [reference_doctype, ""]],
			"whatsapp_account": ["in", [_get_outgoing_account() or "", ""]],
		},
		fields=[
			"name",
			"template_name",
			"actual_name",
			"language_code",
			"header",
			"template",
			"footer",
			"sample_values",
			"field_names",
		],
		order_by="modified desc",
	)
