"""Tests for the bell and the waiting time of CRM. `frappe` and the CRM functions are mocked; no site is used."""

import unittest
from unittest.mock import MagicMock, patch

import frappe

from whatsapp_standalone import hooks
from whatsapp_standalone.reply_alerts import record_interaction
from whatsapp_standalone.test_chat_view import at

ERROR_TITLE = "WhatsApp reply alert failed"


def make_message(**extra):
	"""A received message of a lead."""
	values = {
		"name": "MSG-1",
		"creation": at(1),
		"type": "Incoming",
		"from": "919876543210",
		"to": None,
		"profile_name": "Asha",
		"message": "Hello",
		"content_type": "text",
		"reference_doctype": "CRM Lead",
		"reference_name": "LEAD-1",
	}
	return frappe._dict({**values, **extra})


class TestRecordInteraction(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.reply_alerts.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)
		self.frappe.get_traceback.return_value = "traceback"
		self.record = MagicMock()
		self.frappe.get_attr.side_effect = {
			"crm.api.interactions.record": self.record,
			"crm.api.reply_alerts.Reply": lambda **values: values,
		}.__getitem__

	def test_hook_runs_after_the_message_has_its_lead(self):
		# An incoming message gets its lead in `after_insert`, which is before `on_update`.
		self.assertIn(
			"whatsapp_standalone.reply_alerts.record_interaction",
			hooks.doc_events["WhatsApp Message"]["on_update"],
		)

	def test_incoming_message(self):
		for profile_name, sender_name in (("Asha", "Asha"), (None, "919876543210"), ("", "919876543210")):
			with self.subTest(profile_name=profile_name):
				self.record.reset_mock()
				record_interaction(make_message(profile_name=profile_name), "on_update")
				self.record.assert_called_once_with(
					"CRM Lead",
					"LEAD-1",
					"Inbound",
					at=at(1),
					reply={
						"channel": "WhatsApp",
						"source_doctype": "WhatsApp Message",
						"source_name": "MSG-1",
						"sender_name": sender_name,
						"preview": "Hello",
					},
				)

	def test_bell_opens_the_whatsapp_tab(self):
		# The page of CRM takes every other "Reply" for an email: envelope, Emails filter, no tab.
		steps = []
		self.record.side_effect = lambda *args, **kwargs: steps.append("CRM adds the entry")
		self.frappe.db.set_value.side_effect = lambda *args, **kwargs: steps.append("its type is set")

		record_interaction(make_message())

		self.assertEqual(steps, ["CRM adds the entry", "its type is set"])
		self.frappe.db.set_value.assert_called_once_with(
			"CRM Notification",
			{
				"type": "Reply",
				"notification_type_doctype": "WhatsApp Message",
				"notification_type_doc": "MSG-1",
			},
			"type",
			"WhatsApp",
			update_modified=False,
		)

	def test_outgoing_message(self):
		record_interaction(
			make_message(type="Outgoing", reference_doctype="CRM Deal", reference_name="DEAL-1")
		)

		self.record.assert_called_once_with("CRM Deal", "DEAL-1", "Outbound", at=at(1), reply=None)
		self.frappe.db.set_value.assert_not_called()

	def test_nothing_to_record(self):
		cases = {
			"reaction": {"content_type": "reaction"},
			"no reference": {"reference_doctype": None, "reference_name": None},
			"half a reference": {"reference_name": ""},
			"not a lead or deal": {"reference_doctype": "Sales Invoice"},
		}
		for label, values in cases.items():
			with self.subTest(label):
				record_interaction(make_message(**values))
		self.record.assert_not_called()

		# CRM before 16.10 has no such function.
		self.frappe.get_attr.side_effect = ModuleNotFoundError("No module named 'crm.api.interactions'")
		record_interaction(make_message())
		self.frappe.db.set_value.assert_not_called()
		self.frappe.log_error.assert_not_called()

	def test_error_is_logged(self):
		self.record.side_effect = RuntimeError("db down")

		record_interaction(make_message())  # must not raise: the message is received or sent already

		self.frappe.log_error.assert_called_once_with(title=ERROR_TITLE, message="traceback")


if __name__ == "__main__":
	unittest.main()
