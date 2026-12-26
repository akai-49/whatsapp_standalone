"""Tests for the patch that links old WhatsApp messages. `frappe` is mocked; no site is used."""

import unittest
from unittest.mock import patch

from whatsapp_standalone.patches.link_unlinked_messages import execute
from whatsapp_standalone.test_chat_view import FakeTables, at

MODULE = "whatsapp_standalone.patches.link_unlinked_messages"
KNOWN = "919876543210"
UNKNOWN = "15550001111"
LEAD = {"reference_doctype": "CRM Lead", "reference_name": "LEAD-1"}


class TestLinkUnlinkedMessages(unittest.TestCase):
	def setUp(self):
		for name in ("frappe", "find_record_for"):
			patcher = patch(f"{MODULE}.{name}")
			setattr(self, name, patcher.start())
			self.addCleanup(patcher.stop)
		self.tables = FakeTables({"WhatsApp Message": [], "File": []})
		self.frappe.get_installed_apps.return_value = ["frappe", "frappe_whatsapp", "crm"]
		self.frappe.get_all.side_effect = self.tables.get_all
		self.frappe.db.get_value.side_effect = self.tables.get_value
		self.frappe.db.set_value.side_effect = self.set_value
		self.find_record_for.side_effect = lambda message: (
			("CRM Lead", "LEAD-1") if KNOWN in (message["from"], message["to"]) else None
		)

	def set_value(self, doctype, name, values, value=None, update_modified=True):
		"""Write like `frappe.db.set_value`."""
		(row,) = (row for row in self.tables[doctype] if row["name"] == name)
		row.update(values if isinstance(values, dict) else {values: value})
		if update_modified:
			row["modified"] = "now"

	def add_message(self, name, **values):
		"""Save a message, and return its row."""
		row = {"name": name, "creation": at(len(self.tables["WhatsApp Message"])), "modified": "before"}
		row |= {"type": "Outgoing", "to": None, "from": None, "content_type": "text", "attach": None}
		row |= {"reference_doctype": None, "reference_name": None, **values}
		self.tables["WhatsApp Message"].append(row)
		return row

	def add_file(self, message, file_url, minute=0, field="attach", doctype="WhatsApp Message"):
		"""Save a file that is attached to a message."""
		self.tables["File"].append(
			{
				"attached_to_doctype": doctype,
				"attached_to_name": message,
				"attached_to_field": field,
				"file_url": file_url,
				"creation": at(minute),
			}
		)

	def test_patch_links_old_messages(self):
		linked = [
			self.add_message("sent", to=KNOWN),
			self.add_message("received", type="Incoming", **{"from": KNOWN}),
			self.add_message("empty text", to=KNOWN, reference_name=""),
		]
		unknown = self.add_message("unknown", to=UNKNOWN)
		other = self.add_message("other", to=KNOWN, reference_doctype="Sales Invoice", reference_name="INV-1")
		before = [dict(unknown), dict(other)]

		execute()

		for row in linked:
			with self.subTest(row["name"]):
				self.assertEqual({field: row[field] for field in LEAD}, LEAD)
				self.assertEqual(row["modified"], "before")
		self.assertEqual([unknown, other], before)

		self.frappe.db.set_value.reset_mock()
		execute()
		self.frappe.db.set_value.assert_not_called()
		self.frappe.get_doc.assert_not_called()
		self.frappe.new_doc.assert_not_called()

	def test_patch_restores_the_file(self):
		lost = self.add_message("lost", content_type="document", attach="")
		kept = self.add_message("kept", content_type="image", attach="/files/kept.png")
		text = self.add_message("text")
		sidebar = self.add_message("sidebar", content_type="image")
		empty = self.add_message("empty", content_type="image")
		self.add_file("lost", "/files/second.pdf", minute=2)
		self.add_file("lost", "/files/first.pdf", minute=1)
		self.add_file("lost", None)
		self.add_file("lost", "/files/lead.pdf", doctype="CRM Lead")
		self.add_file("kept", "/files/new.png")
		self.add_file("text", "/files/text.pdf")
		self.add_file("sidebar", "/files/sidebar.png", field=None)

		execute()

		self.assertEqual(lost["attach"], "/files/first.pdf")
		self.assertEqual(lost["modified"], "before")
		self.assertEqual(kept["attach"], "/files/kept.png")
		for row in (text, sidebar, empty):
			with self.subTest(row["name"]):
				self.assertIsNone(row["attach"])

		self.frappe.db.set_value.reset_mock()
		execute()
		self.frappe.db.set_value.assert_not_called()

	def test_patch_without_crm_or_frappe_whatsapp(self):
		for apps in (["frappe", "crm"], ["frappe", "frappe_whatsapp"], ["frappe"]):
			with self.subTest(apps=apps):
				self.frappe.get_installed_apps.return_value = apps
				execute()
				self.frappe.get_all.assert_not_called()
				self.frappe.db.set_value.assert_not_called()


if __name__ == "__main__":
	unittest.main()
