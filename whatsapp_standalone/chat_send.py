"""Open the WhatsApp chat of CRM 16.10, and send from it, with the records of `frappe_whatsapp`.

`chat_view.py` explains why CRM's calls come to this app. The functions here have the names and arguments of
the methods that they answer. The chat sends from the default outgoing account, so they do not use the
account that the page names.
"""

import frappe

from whatsapp_standalone.chat_view import (
	CHAT_DOCTYPES,
	MESSAGE_DOCTYPE,
	REACTION_CONTENT_TYPE,
	TEMPLATE_DOCTYPE,
	TEMPLATE_MESSAGE_TYPE,
	VALIDATE_ACCESS_METHOD,
	apply_template_parameters,
	check_access,
	get_customer_number,
	get_template_buttons,
	has_reference_read_permission,
)
from whatsapp_standalone.media_files import get_readable_file
from whatsapp_standalone.template_params import get_field_names, get_field_values

ACCOUNT_DOCTYPE = "WhatsApp Account"
ACTIVE_STATUS = "Active"
APPROVED_STATUS = "APPROVED"
TEXT_CONTENT_TYPE = "text"
FILE_CONTENT_TYPES = ("image", "video", "audio", "document")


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


@frappe.whitelist(methods=["POST"])
def send_message(
	to: str,
	message: str = "",
	attach: str | None = None,
	content_type: str = TEXT_CONTENT_TYPE,
	reply_to: str | None = None,
	reference_doctype: str | None = None,
	reference_docname: str | None = None,
	account: str | None = None,
) -> str:
	"""Send a text, or a file with `message` as its caption, and return the name of the `WhatsApp Message`.

	Args:
		attach: the address of an uploaded file.
		content_type: the kind of the file.
		reply_to: the name of the message to quote. The reply goes to the number of that message, because
			the record can have another number by now.

	Raises:
		frappe.ValidationError: there is nothing to send, or Meta refuses it.
		frappe.DoesNotExistError: the file or the quoted message is not there.
		frappe.PermissionError: the user has no sales role, or may not read the record or the quoted message.
	"""
	check_access(reference_doctype, reference_docname)
	if not attach and not (message or "").strip():
		frappe.throw("Cannot send an empty message.")
	if attach and content_type not in FILE_CONTENT_TYPES:
		frappe.throw(f"Unsupported file type: {content_type}")

	values = {
		"content_type": content_type if attach else TEXT_CONTENT_TYPE,
		"to": to,
		"message": message or "",
		"reference_doctype": reference_doctype,
		"reference_name": reference_docname,
	}
	if attach:
		values["attach"] = get_readable_file(attach).file_url
	if reply_to:
		target = _get_target(reply_to, "reply to")
		values["to"] = get_customer_number(target) or to
		values["is_reply"] = 1
		values["reply_to_message_id"] = target["message_id"]
	return _send(values)


@frappe.whitelist(methods=["POST"])
def react_to_message(message: str, emoji: str) -> str:
	"""React to the message with this name, and return the name of the new `WhatsApp Message`.

	An empty `emoji` takes the reaction back.

	Raises:
		frappe.ValidationError: the message has no WhatsApp id yet, or Meta refuses the reaction.
		frappe.DoesNotExistError: there is no such message.
		frappe.PermissionError: the user has no sales role, or may not read the record of the message.
	"""
	frappe.get_attr(VALIDATE_ACCESS_METHOD)()
	target = _get_target(message, "react to")
	return _send(
		{
			"content_type": REACTION_CONTENT_TYPE,
			"to": get_customer_number(target),
			"message": emoji,
			"reply_to_message_id": target["message_id"],
			"reference_doctype": target["reference_doctype"],
			"reference_name": target["reference_name"],
		}
	)


@frappe.whitelist(methods=["POST"])
def send_template(
	template: str,
	to: str,
	reference_doctype: str | None = None,
	reference_docname: str | None = None,
	account: str | None = None,
) -> str:
	"""Send a template that `get_sendable_templates` lists, and return the name of the `WhatsApp Message`.

	Raises:
		frappe.ValidationError: the template is not in that list, or Meta refuses it.
		frappe.PermissionError: the user has no sales role, or may not read the record.
	"""
	check_access(reference_doctype, reference_docname)
	if template not in {row["name"] for row in _get_approved_templates(reference_doctype)}:
		frappe.throw("This template cannot be sent from here.")
	return _send(
		{
			"message_type": TEMPLATE_MESSAGE_TYPE,
			"use_template": 1,
			"template": template,
			"content_type": TEXT_CONTENT_TYPE,
			"to": to,
			"message": "Template message",
			"reference_doctype": reference_doctype,
			"reference_name": reference_docname,
		}
	)


def _send(values: dict) -> str:
	"""Save an outgoing `WhatsApp Message` and return its name. `frappe_whatsapp` sends it on insert."""
	doc = frappe.get_doc({"doctype": MESSAGE_DOCTYPE, "type": "Outgoing", "message_type": "Manual", **values})
	doc.insert(ignore_permissions=True)
	return doc.name


def _get_target(name: str, action: str) -> dict:
	"""Return the message that a reply or a reaction belongs to.

	Args:
		action: what the user does with the message, for the error text.

	Raises:
		frappe.DoesNotExistError: there is no such message.
		frappe.PermissionError: the message is not in a chat that the user may read.
		frappe.ValidationError: Meta gave the message no id. A reply would go out without its quote.
	"""
	target = frappe.db.get_value(
		MESSAGE_DOCTYPE,
		name,
		["type", "to", "from", "message_id", "status", "reference_doctype", "reference_name"],
		as_dict=True,
	)
	if not target:
		frappe.throw("Referenced WhatsApp message does not exist.", frappe.DoesNotExistError)
	if target["reference_doctype"] not in CHAT_DOCTYPES or not has_reference_read_permission(target, {}):
		frappe.throw("Not permitted to access the referenced WhatsApp message.", frappe.PermissionError)
	if not target["message_id"]:
		status = target["status"] or "Pending"
		frappe.throw(
			f"Cannot {action} message {name}: WhatsApp has not acknowledged it yet (status {status})."
		)
	return target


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
