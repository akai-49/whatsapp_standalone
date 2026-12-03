"""Tests for delivery failure tracking, chat view error display, and 131049 resend blocking."""

import types
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from whatsapp_standalone.delivery_errors import (
	MARKETING_LIMIT_CODE,
	MARKETING_LIMIT_MESSAGE,
	RESEND_WAIT_HOURS,
	check_marketing_resend_allowed,
	format_failure_reason,
	record_status_error,
)

CUSTOMER = "15550001111"
OTHER_CUSTOMER = "15550002222"
NOW = datetime(2026, 12, 3, 12, 0, 0)


class TestFormatFailureReason(unittest.TestCase):
	def test_131049_returns_marketing_limit_message(self):
		error = {
			"code": 131049,
			"title": "This message was not delivered to maintain healthy ecosystem engagement.",
			"error_data": {"details": "Per-user marketing template limit"},
		}
		self.assertEqual(format_failure_reason(error), MARKETING_LIMIT_MESSAGE)

	def test_other_code_shows_title_details_and_code(self):
		error = {
			"code": 131026,
			"title": "Message undeliverable",
			"error_data": {"details": "Recipient phone number not in allowed list"},
		}
		reason = format_failure_reason(error)
		self.assertIn("Message undeliverable", reason)
		self.assertIn("Recipient phone number not in allowed list", reason)
		self.assertIn("131026", reason)


class TestRecordStatusError(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.delivery_errors.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)

		self.frappe.db.get_value.return_value = "MSG-1"
		self.frappe.utils.convert_utc_to_system_timezone.side_effect = lambda dt: dt
		self.frappe.utils.now_datetime.return_value = NOW

	def test_failed_status_with_error_stores_code_reason_and_failed_at(self):
		status = {
			"id": "wamid.1",
			"status": "failed",
			"timestamp": "1796299200",
			"errors": [
				{
					"code": 131049,
					"title": "Ecosystem engagement",
					"error_data": {"details": "Limit reached"},
				}
			],
		}

		record_status_error(status)

		self.frappe.db.set_value.assert_called_once()
		args, kwargs = self.frappe.db.set_value.call_args
		self.assertEqual(args[0], "WhatsApp Message")
		self.assertEqual(args[1], "MSG-1")
		self.assertEqual(args[2]["failure_code"], MARKETING_LIMIT_CODE)
		self.assertEqual(args[2]["failure_reason"], MARKETING_LIMIT_MESSAGE)
		self.assertIsInstance(args[2]["failed_at"], datetime)
		self.assertEqual(kwargs, {"update_modified": False})

	def test_failed_status_with_no_errors_stores_nothing(self):
		record_status_error({"id": "wamid.1", "status": "failed"})
		self.frappe.db.set_value.assert_not_called()

		record_status_error({"id": "wamid.1", "status": "failed", "errors": []})
		self.frappe.db.set_value.assert_not_called()

	def test_later_delivered_clears_failure_fields(self):
		record_status_error({"id": "wamid.1", "status": "delivered"})

		self.frappe.db.set_value.assert_called_once_with(
			"WhatsApp Message",
			"MSG-1",
			{"failure_code": None, "failure_reason": None, "failed_at": None},
			update_modified=False,
		)


class TestCheckMarketingResendAllowed(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.delivery_errors.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)

		self.frappe.utils.now_datetime.return_value = NOW
		self.frappe.throw.side_effect = RuntimeError(MARKETING_LIMIT_MESSAGE)
		self.frappe.db.get_value.return_value = "MARKETING"

	def _doc(self, **extra):
		base = {
			"type": "Outgoing",
			"use_template": 1,
			"template": "promo_tpl",
			"to": CUSTOMER,
		}
		base.update(extra)
		return types.SimpleNamespace(**base, get=lambda k, d=None: base.get(k, d))

	def test_marketing_template_within_24h_of_131049_raises(self):
		self.frappe.get_all.side_effect = [
			[{"to": f"+{CUSTOMER}", "failed_at": NOW - timedelta(hours=2)}],  # recent 131049 failures
			[],  # incoming messages
		]

		with self.assertRaises(RuntimeError):
			check_marketing_resend_allowed(self._doc())

		self.frappe.throw.assert_called_once_with(MARKETING_LIMIT_MESSAGE)

	def test_allowed_after_24_hours(self):
		self.frappe.get_all.side_effect = [
			[],  # query with failed_at >= cutoff returns none
		]

		check_marketing_resend_allowed(self._doc())

		self.frappe.throw.assert_not_called()
		cutoff_filter = self.frappe.get_all.call_args_list[0].kwargs["filters"]["failed_at"]
		self.assertEqual(cutoff_filter, [">=", NOW - timedelta(hours=RESEND_WAIT_HOURS)])

	def test_allowed_for_utility_template(self):
		self.frappe.db.get_value.return_value = "UTILITY"

		check_marketing_resend_allowed(self._doc())

		self.frappe.get_all.assert_not_called()
		self.frappe.throw.assert_not_called()

	def test_allowed_for_another_number(self):
		self.frappe.get_all.side_effect = [
			[{"to": OTHER_CUSTOMER, "failed_at": NOW - timedelta(hours=1)}],
			[],
		]

		check_marketing_resend_allowed(self._doc())

		self.frappe.throw.assert_not_called()

	def test_allowed_when_incoming_message_received_in_last_24_hours(self):
		self.frappe.get_all.side_effect = [
			[{"to": CUSTOMER, "failed_at": NOW - timedelta(hours=3)}],
			[{"from": f"+{CUSTOMER}", "creation": NOW - timedelta(minutes=30)}],
		]

		check_marketing_resend_allowed(self._doc())

		self.frappe.throw.assert_not_called()
