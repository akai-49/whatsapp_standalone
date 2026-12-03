"""Tests for WhatsApp Message database index creation."""

import unittest
from unittest.mock import call, patch

from whatsapp_standalone import hooks


class TestEnsureWhatsappMessageIndexes(unittest.TestCase):
	def test_hooks_registered_on_after_sync_and_after_migrate(self):
		target = "whatsapp_standalone.indexes.ensure_whatsapp_message_indexes"
		self.assertIn(target, getattr(hooks, "after_sync", []))
		self.assertIn(target, getattr(hooks, "after_migrate", []))
		self.assertNotIn(target, getattr(hooks, "after_install", []))

	@patch("whatsapp_standalone.indexes.frappe")
	def test_creates_all_four_indexes_when_table_and_columns_exist(self, mock_frappe):
		from whatsapp_standalone.indexes import ensure_whatsapp_message_indexes

		mock_frappe.db.table_exists.return_value = True
		mock_frappe.db.has_column.return_value = True

		ensure_whatsapp_message_indexes()

		mock_frappe.db.add_index.assert_has_calls(
			[
				call("WhatsApp Message", ["message_id"]),
				call("WhatsApp Message", ["reply_to_message_id"]),
				call("WhatsApp Message", ["type", "failure_code", "failed_at"]),
				call("WhatsApp Message", ["type", "creation"]),
			]
		)
		self.assertEqual(mock_frappe.db.add_index.call_count, 4)

	@patch("whatsapp_standalone.indexes.frappe")
	def test_skips_index_when_column_is_missing(self, mock_frappe):
		from whatsapp_standalone.indexes import ensure_whatsapp_message_indexes

		mock_frappe.db.table_exists.return_value = True
		mock_frappe.db.has_column.side_effect = lambda dt, col: col not in {"failure_code", "failed_at"}

		ensure_whatsapp_message_indexes()

		mock_frappe.db.add_index.assert_has_calls(
			[
				call("WhatsApp Message", ["message_id"]),
				call("WhatsApp Message", ["reply_to_message_id"]),
				call("WhatsApp Message", ["type", "creation"]),
			]
		)
		self.assertEqual(mock_frappe.db.add_index.call_count, 3)

	@patch("whatsapp_standalone.indexes.frappe")
	def test_skips_all_when_table_does_not_exist(self, mock_frappe):
		from whatsapp_standalone.indexes import ensure_whatsapp_message_indexes

		mock_frappe.db.table_exists.return_value = False

		ensure_whatsapp_message_indexes()

		mock_frappe.db.has_column.assert_not_called()
		mock_frappe.db.add_index.assert_not_called()

	@patch("whatsapp_standalone.indexes.frappe")
	def test_idempotent_across_repeated_calls(self, mock_frappe):
		from whatsapp_standalone.indexes import ensure_whatsapp_message_indexes

		mock_frappe.db.table_exists.return_value = True
		mock_frappe.db.has_column.return_value = True

		ensure_whatsapp_message_indexes()
		ensure_whatsapp_message_indexes()

		self.assertEqual(mock_frappe.db.add_index.call_count, 8)
