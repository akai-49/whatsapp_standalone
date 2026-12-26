import frappe

from whatsapp_standalone.incoming_leads import find_record_for
from whatsapp_standalone.media_files import FILE_CONTENT_TYPES, MESSAGE_DOCTYPE

REQUIRED_APPS = {"crm", "frappe_whatsapp"}


def execute():
	"""Link old WhatsApp messages to their lead or deal, and restore the lost address of their file.

	CRM 16.10 no longer links the messages of `frappe_whatsapp`. When an upload to S3 failed, the file was
	saved without its address in the message.

	Side effects: updates `WhatsApp Message` rows and keeps their `modified`. Creates no lead. Safe to run
	again.
	"""
	if not REQUIRED_APPS.issubset(frappe.get_installed_apps()):
		return
	_link_messages()
	_restore_file_addresses()


def _link_messages():
	"""Link each message without a record to the lead or deal of its number, oldest message first."""
	messages = frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={"reference_name": ["is", "not set"]},
		fields=["name", "type", "from", "to"],
		order_by="creation asc",
	)
	for message in messages:
		if record := find_record_for(message):
			values = dict(zip(("reference_doctype", "reference_name"), record, strict=True))
			frappe.db.set_value(MESSAGE_DOCTYPE, message.name, values, update_modified=False)


def _restore_file_addresses():
	"""Set `attach` of each file message that has a saved file but no address."""
	names = frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={"content_type": ["in", FILE_CONTENT_TYPES], "attach": ["is", "not set"]},
		pluck="name",
	)
	for name in names:
		filters = {
			"attached_to_doctype": MESSAGE_DOCTYPE,
			"attached_to_name": name,
			"attached_to_field": "attach",
			"file_url": ["is", "set"],
		}
		if file_url := frappe.db.get_value("File", filters, "file_url", order_by="creation asc"):
			frappe.db.set_value(MESSAGE_DOCTYPE, name, "attach", file_url, update_modified=False)
