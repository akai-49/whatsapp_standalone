"""Tests for delivery failure tracking, chat view error display, and 131049 resend blocking."""

import json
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
		archive_patcher = patch("whatsapp_standalone.template_archive.frappe", new=self.frappe)
		archive_patcher.start()
		self.addCleanup(archive_patcher.stop)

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
		archive_patcher = patch("whatsapp_standalone.template_archive.frappe", new=self.frappe)
		archive_patcher.start()
		self.addCleanup(archive_patcher.stop)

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

	def test_incoming_before_latest_failed_at_does_not_lift_block(self):
		first_fail = NOW - timedelta(hours=5)
		latest_fail = NOW - timedelta(hours=2)
		self.frappe.get_all.side_effect = [
			[
				{"to": CUSTOMER, "failed_at": first_fail},
				{"to": CUSTOMER, "failed_at": latest_fail},
			],
			[{"from": CUSTOMER, "creation": NOW - timedelta(hours=3)}],
		]

		with self.assertRaises(RuntimeError):
			check_marketing_resend_allowed(self._doc())

		self.frappe.throw.assert_called_once_with(MARKETING_LIMIT_MESSAGE)

	def test_incoming_at_or_after_latest_failed_at_lifts_block(self):
		latest_fail = NOW - timedelta(hours=2)
		for incoming_time in (latest_fail, latest_fail + timedelta(seconds=1)):
			with self.subTest(incoming_time=incoming_time):
				self.frappe.throw.reset_mock()
				self.frappe.get_all.side_effect = [
					[{"to": CUSTOMER, "failed_at": latest_fail}],
					[{"from": CUSTOMER, "creation": incoming_time}],
				]
				check_marketing_resend_allowed(self._doc())
				self.frappe.throw.assert_not_called()

	def test_blocks_when_template_set_without_use_template(self):
		self.frappe.get_all.side_effect = [
			[{"to": CUSTOMER, "failed_at": NOW - timedelta(hours=1)}],
			[],
		]
		doc = self._doc(use_template=0)

		with self.assertRaises(RuntimeError):
			check_marketing_resend_allowed(doc)

		self.frappe.throw.assert_called_once_with(MARKETING_LIMIT_MESSAGE)

	def test_archived_marketing_template_within_24h_of_131049_raises(self):
		self.frappe.db.get_value.side_effect = lambda doctype, name, fieldname: (
			json.dumps({"category": "MARKETING"})
			if doctype == "WhatsApp Template Archive" and name == "ARCH-MKT"
			else None
		)
		self.frappe.get_all.side_effect = [
			[{"to": f"+{CUSTOMER}", "failed_at": NOW - timedelta(hours=2)}],
			[],
		]
		doc = self._doc(template=None, template_archive="ARCH-MKT")

		with self.assertRaises(RuntimeError):
			check_marketing_resend_allowed(doc)

		self.frappe.throw.assert_called_once_with(MARKETING_LIMIT_MESSAGE)

	def test_message_with_neither_template_nor_archive_allowed_without_error(self):
		doc = self._doc(template=None, template_archive=None)

		check_marketing_resend_allowed(doc)

		self.frappe.db.get_value.assert_not_called()
		self.frappe.throw.assert_not_called()


class TestMixinResendCheck(unittest.TestCase):
	def setUp(self):
		from whatsapp_standalone.template_media import WhatsAppMessageTemplateMediaMixin

		class FakeBase:
			def __init__(self, **values):
				self.__dict__.update(values)
				self.before_insert_called = False
				self.notified = []

			def get(self, key, default=None):
				return self.__dict__.get(key, default)

			def before_insert(self):
				self.before_insert_called = True

			def notify(self, data):
				self.notified.append(data)

		class Extended(WhatsAppMessageTemplateMediaMixin, FakeBase):
			pass

		self.Extended = Extended

	def test_before_insert_does_not_check_resend_when_message_id_already_set(self):
		with patch("whatsapp_standalone.template_media.check_marketing_resend_allowed") as mock_check:
			doc = self.Extended(
				type="Outgoing",
				template="promo_tpl",
				to=CUSTOMER,
				message_id="wamid.already_sent",
			)
			doc.before_insert()
			self.assertTrue(doc.before_insert_called)
			mock_check.assert_not_called()

	def test_notify_checks_resend_only_for_template_without_message_id(self):
		with (
			patch("whatsapp_standalone.template_media.check_marketing_resend_allowed") as mock_check,
			patch("whatsapp_standalone.template_media._apply_header_media_fixes"),
		):
			doc_no_id = self.Extended(type="Outgoing", template="promo_tpl", to=CUSTOMER, message_id=None)
			doc_no_id.notify({"type": "template", "template": {}})
			mock_check.assert_called_once_with(doc_no_id)

			mock_check.reset_mock()
			doc_no_id.notify({"type": "text", "text": {"body": "hi"}})
			mock_check.assert_not_called()

			doc_with_id = self.Extended(
				type="Outgoing",
				template="promo_tpl",
				to=CUSTOMER,
				message_id="wamid.existing",
			)
			doc_with_id.notify({"type": "template", "template": {}})
			mock_check.assert_not_called()
