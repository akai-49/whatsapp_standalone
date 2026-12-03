"""Ensure database indexes on `WhatsApp Message` for the app's lookups."""

import frappe

MESSAGE_DOCTYPE = "WhatsApp Message"
WHATSAPP_MESSAGE_INDEXES: tuple[tuple[str, ...], ...] = (
	("message_id",),
	("reply_to_message_id",),
	("type", "failure_code", "failed_at"),
	("type", "creation"),
)


def ensure_whatsapp_message_indexes() -> None:
	"""Create lookup indexes on `WhatsApp Message` idempotently when columns exist."""
	if not frappe.db.table_exists(MESSAGE_DOCTYPE):
		return

	for fields in WHATSAPP_MESSAGE_INDEXES:
		if all(frappe.db.has_column(MESSAGE_DOCTYPE, col) for col in fields):
			frappe.db.add_index(MESSAGE_DOCTYPE, list(fields))
