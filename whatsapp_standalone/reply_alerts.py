"""Tell CRM about each WhatsApp message, so that it rings the bell and knows who waits for an answer.

CRM 16.10 does this for emails and for the messages of Frappe's own `whatsapp` app.
"""

import frappe

from whatsapp_standalone.chat_view import CHAT_DOCTYPES, MESSAGE_DOCTYPE, REACTION_CONTENT_TYPE

RECORD_METHOD = "crm.api.interactions.record"
REPLY_CLASS = "crm.api.reply_alerts.Reply"
NOTIFICATION_DOCTYPE = "CRM Notification"
CHANNEL = "WhatsApp"
DIRECTIONS = {"Incoming": "Inbound", "Outgoing": "Outbound"}
ERROR_TITLE = "WhatsApp reply alert failed"


def record_interaction(doc, method=None):
	"""Save the time of a message on its lead or deal, and ring the bell when a customer wrote.

	`on_update` hook of `WhatsApp Message`. CRM keeps only a newer time, so another save of the same
	message rings no second bell. A reaction does not count.

	Args:
		doc: the saved `WhatsApp Message`.
		method: the doc event name; not used.

	Side effects: CRM updates the lead or deal, and adds a `CRM Notification` for each assigned user or
	for the owner. Never raises, because the message is already sent or received. A failure goes to the
	Error Log.
	"""
	if (
		doc.content_type == REACTION_CONTENT_TYPE
		or doc.reference_doctype not in CHAT_DOCTYPES
		or not doc.reference_name
	):
		return
	try:
		record = frappe.get_attr(RECORD_METHOD)
		reply = _build_reply(doc) if doc.type == "Incoming" else None
		record(doc.reference_doctype, doc.reference_name, DIRECTIONS[doc.type], at=doc.creation, reply=reply)
		if reply:
			_mark_as_whatsapp(doc.name)
	except ImportError:
		return  # This CRM is too old to have the function.
	except Exception:
		frappe.log_error(title=ERROR_TITLE, message=frappe.get_traceback())


def _build_reply(doc):
	"""Return what the bell says about a received message, as an object of CRM."""
	return frappe.get_attr(REPLY_CLASS)(
		channel=CHANNEL,
		source_doctype=MESSAGE_DOCTYPE,
		source_name=doc.name,
		sender_name=doc.profile_name or doc.get("from"),
		preview=doc.message,
	)


def _mark_as_whatsapp(message_name):
	"""Set the type of the new bell entries of a message to `WhatsApp`.

	CRM saves them as `Reply`. Its page takes a `Reply` for an email, unless it comes from Frappe's own
	app: it draws an envelope, and a click does not open the WhatsApp tab.
	"""
	filters = {
		"type": "Reply",
		"notification_type_doctype": MESSAGE_DOCTYPE,
		"notification_type_doc": message_name,
	}
	frappe.db.set_value(NOTIFICATION_DOCTYPE, filters, "type", CHANNEL, update_modified=False)
