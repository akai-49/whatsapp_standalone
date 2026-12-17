"""Tests for WhatsApp Template Archive DocType, fixture, and snapshot builder."""

import json
import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from whatsapp_standalone import hooks

APP_DIR = os.path.dirname(__file__)
DOCTYPE_JSON_PATH = os.path.join(
	APP_DIR,
	"whatsapp_standalone",
	"doctype",
	"whatsapp_template_archive",
	"whatsapp_template_archive.json",
)
CUSTOM_FIELD_FIXTURE_PATH = os.path.join(APP_DIR, "fixtures", "custom_field.json")
ARCHIVE_DOCTYPE = "WhatsApp Template Archive"
ARCHIVE_FIELD_NAME = "WhatsApp Message-template_archive"


def _make_template_doc(**overrides):
	"""Build a stand-in `WhatsApp Templates` document with `as_dict()` support."""
	data = {
		"doctype": "WhatsApp Templates",
		"name": "promo_offer-en",
		"template_name": "promo_offer",
		"actual_name": "promo_offer",
		"language": "en",
		"language_code": "en",
		"category": "MARKETING",
		"status": "APPROVED",
		"id": "meta-tpl-99",
		"whatsapp_account": "WABA Main",
		"header_type": "TEXT",
		"header": "Big Sale",
		"template": "Hi {{1}}, save 20% today!",
		"footer": "Reply STOP to opt out",
		"sample_values": "Asha",
		"buttons": [
			{"button_type": "Visit Website", "button_label": "Shop Now", "website_url": "https://example.com"}
		],
	}
	data.update(overrides)
	doc = SimpleNamespace(**data)
	doc.as_dict = lambda: dict(data)
	return doc


class TestBuildTemplateArchive(unittest.TestCase):
	"""Tests for `build_template_archive`."""

	def setUp(self):
		patcher = patch("whatsapp_standalone.template_archive.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)
		self.now = datetime(2026, 12, 18, 10, 30, 0)
		self.frappe.utils.now_datetime.return_value = self.now
		self.frappe.session.user = "kai@example.com"

	def test_build_template_archive_copies_metadata(self):
		from whatsapp_standalone.template_archive import build_template_archive

		template_doc = _make_template_doc()
		record = build_template_archive(template_doc)

		self.assertEqual(record["doctype"], ARCHIVE_DOCTYPE)
		self.assertEqual(record["template_name"], "promo_offer")
		self.assertEqual(record["actual_name"], "promo_offer")
		self.assertEqual(record["language_code"], "en")
		self.assertEqual(record["category"], "MARKETING")
		self.assertEqual(record["status"], "APPROVED")
		self.assertEqual(record["meta_template_id"], "meta-tpl-99")
		self.assertEqual(record["whatsapp_account"], "WABA Main")
		self.assertEqual(record["deleted_on"], self.now)
		self.assertEqual(record["deleted_by"], "kai@example.com")

	def test_build_template_archive_snapshot_is_valid_json_with_buttons(self):
		from whatsapp_standalone.template_archive import build_template_archive

		template_doc = _make_template_doc()
		record = build_template_archive(template_doc)

		snapshot = json.loads(record["snapshot"])
		self.assertEqual(snapshot["template"], "Hi {{1}}, save 20% today!")
		self.assertEqual(snapshot["header"], "Big Sale")
		self.assertEqual(snapshot["footer"], "Reply STOP to opt out")
		self.assertEqual(len(snapshot["buttons"]), 1)
		self.assertEqual(snapshot["buttons"][0]["button_label"], "Shop Now")


class TestGetMessageTemplateField(unittest.TestCase):
	"""Tests for `get_message_template_field`."""

	def setUp(self):
		patcher = patch("whatsapp_standalone.template_archive.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)

	def test_returns_live_template_field_first(self):
		from whatsapp_standalone.template_archive import get_message_template_field

		self.frappe.db.get_value.return_value = "MARKETING"
		msg = {"template": "promo_offer-en", "template_archive": "ARCH-1"}

		value = get_message_template_field(msg, "category")

		self.assertEqual(value, "MARKETING")
		self.frappe.db.get_value.assert_called_once_with("WhatsApp Templates", "promo_offer-en", "category")

	def test_falls_back_to_archive_snapshot_when_template_empty_or_missing(self):
		from whatsapp_standalone.template_archive import get_message_template_field

		self.frappe.db.get_value.return_value = json.dumps({"category": "UTILITY", "header_type": "DOCUMENT"})
		msg = {"template": None, "template_archive": "ARCH-1"}

		self.assertEqual(get_message_template_field(msg, "category"), "UTILITY")
		self.assertEqual(get_message_template_field(msg, "header_type"), "DOCUMENT")

	def test_returns_none_when_neither_link_exists_or_json_is_invalid(self):
		from whatsapp_standalone.template_archive import get_message_template_field

		self.assertIsNone(get_message_template_field({"template": None, "template_archive": None}, "category"))
		self.frappe.db.get_value.assert_not_called()

		for bad_snapshot in (None, "", "{bad json", "[1, 2, 3]"):
			with self.subTest(bad_snapshot=bad_snapshot):
				self.frappe.db.get_value.return_value = bad_snapshot
				self.assertIsNone(
					get_message_template_field({"template": None, "template_archive": "ARCH-BAD"}, "category")
				)


class TestArchiveDoctypeAndFixture(unittest.TestCase):
	"""Tests for the `WhatsApp Template Archive` DocType schema and `template_archive` fixture."""

	def test_archive_doctype_uses_hash_naming_and_is_read_only(self):
		with open(DOCTYPE_JSON_PATH) as doctype_file:
			schema = json.load(doctype_file)

		self.assertEqual(schema["doctype"], "DocType")
		self.assertEqual(schema["name"], ARCHIVE_DOCTYPE)
		self.assertEqual(schema["module"], "WhatsApp Standalone")
		self.assertEqual(schema["autoname"], "hash")
		self.assertEqual(schema.get("track_changes", 0), 0)

		expected_fields = {
			"template_name": "Data",
			"actual_name": "Data",
			"language_code": "Data",
			"category": "Data",
			"status": "Data",
			"meta_template_id": "Data",
			"whatsapp_account": "Link",
			"deleted_on": "Datetime",
			"deleted_by": "Link",
			"snapshot": "JSON",
		}
		fields_by_name = {field["fieldname"]: field for field in schema["fields"]}
		for fieldname, fieldtype in expected_fields.items():
			self.assertIn(fieldname, fields_by_name)
			self.assertEqual(fields_by_name[fieldname]["fieldtype"], fieldtype)
			self.assertEqual(fields_by_name[fieldname].get("read_only"), 1)

		self.assertEqual(fields_by_name["whatsapp_account"]["options"], "WhatsApp Account")
		self.assertEqual(fields_by_name["deleted_by"]["options"], "User")

		perms = schema["permissions"]
		self.assertEqual(len(perms), 1)
		self.assertEqual(perms[0]["role"], "System Manager")
		self.assertEqual(perms[0].get("read"), 1)
		for forbidden in ("create", "write", "delete"):
			self.assertFalse(perms[0].get(forbidden))

	def test_template_archive_custom_field_and_hook_fixture_registered(self):
		with open(CUSTOM_FIELD_FIXTURE_PATH) as fixture_file:
			records = json.load(fixture_file)

		field = next((row for row in records if row.get("name") == ARCHIVE_FIELD_NAME), None)
		self.assertIsNotNone(field)
		self.assertEqual(field["doctype"], "Custom Field")
		self.assertEqual(field["dt"], "WhatsApp Message")
		self.assertEqual(field["fieldname"], "template_archive")
		self.assertEqual(field["fieldtype"], "Link")
		self.assertEqual(field["options"], ARCHIVE_DOCTYPE)
		self.assertEqual(field["insert_after"], "template")
		self.assertEqual(field["read_only"], 1)
		self.assertEqual(field["depends_on"], "eval:doc.template_archive")

		custom_field_fixture = next(
			(entry for entry in hooks.fixtures if entry.get("dt") == "Custom Field"),
			None,
		)
		self.assertIsNotNone(custom_field_fixture)
		exported_names = custom_field_fixture["filters"][0][2]
		self.assertIn(ARCHIVE_FIELD_NAME, exported_names)


if __name__ == "__main__":
	unittest.main()
