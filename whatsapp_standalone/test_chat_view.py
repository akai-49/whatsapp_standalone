"""Tests for the CRM WhatsApp chat view decoration and after-commit realtime event."""

import types
import unittest
from unittest.mock import MagicMock, patch

from whatsapp_standalone.chat_view import get_whatsapp_messages, publish_after_commit

CRM_METHOD = "crm.api.whatsapp.get_whatsapp_messages"
LEAD = "CRM-LEAD-1"
CUSTOMER = "919876543210"
OTHER_CUSTOMER = "919876599999"


def make_msg(**extra):
	base = {
		"name": "MSG-1",
		"type": "Outgoing",
		"to": CUSTOMER,
		"from": None,
		"content_type": "text",
		"message_type": "Manual",
		"attach": None,
		"template": None,
		"use_template": 0,
		"message_id": "wamid.1",
		"is_reply": 0,
		"reply_to_message_id": None,
		"creation": "2026-12-03 10:00:00",
		"message": "Hello",
		"status": "sent",
		"reference_doctype": "CRM Lead",
		"reference_name": LEAD,
	}
	return {**base, **extra}


class TestGetWhatsappMessages(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.chat_view.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)

		self.crm_messages = []
		self.crm_fn = MagicMock(side_effect=lambda dt, dn: self.crm_messages)
		self.frappe.get_attr.return_value = self.crm_fn
		self.frappe.get_traceback.return_value = "traceback"
		self.frappe.db.get_value.return_value = None
		self.frappe.get_all.return_value = []

	def test_crm_method_runs_first_and_permission_error_propagates(self):
		self.crm_fn.side_effect = PermissionError("Not permitted")

		with self.assertRaises(PermissionError):
			get_whatsapp_messages("CRM Lead", LEAD)

		self.frappe.get_attr.assert_called_once_with(CRM_METHOD)
		self.crm_fn.assert_called_once_with("CRM Lead", LEAD)

	def test_template_with_image_or_video_header_shows_media_above_text(self):
		img_msg = make_msg(
			name="MSG-IMG",
			message_type="Template",
			content_type="image",
			attach="/files/banner.png",
			template="Welcome text",
		)
		vid_msg = make_msg(
			name="MSG-VID",
			message_type="Template",
			content_type="video",
			attach="/files/intro.mp4",
			template="Watch this",
		)
		self.crm_messages = [img_msg, vid_msg]

		result = get_whatsapp_messages("CRM Lead", LEAD)

		self.assertIn("<img ", result[0]["template"])
		self.assertIn("/files/banner&#46;png", result[0]["template"])
		self.assertTrue(result[0]["template"].endswith("Welcome text"))

		self.assertIn("<video ", result[1]["template"])
		self.assertIn("/files/intro&#46;mp4", result[1]["template"])
		self.assertTrue(result[1]["template"].endswith("Watch this"))

	def test_document_header_shows_link_with_file_name_and_encodes_formatter_chars(self):
		self.frappe.db.get_value.return_value = "My_File *~` - 1.pdf"
		doc_msg = make_msg(
			name="MSG-DOC",
			message_type="Template",
			content_type="document",
			attach="/files/My_File *~` - 1.pdf",
			template="See attached",
		)
		self.crm_messages = [doc_msg]

		result = get_whatsapp_messages("CRM Lead", LEAD)
		rendered = result[0]["template"]

		self.assertIn("<a ", rendered)
		self.assertNotIn("_", rendered)
		self.assertNotIn("*", rendered)
		self.assertNotIn("~", rendered)
		self.assertNotIn("`", rendered)
		self.assertNotIn("- ", rendered)
		self.assertNotIn("1. ", rendered)
		self.assertIn("&#95;", rendered)
		self.assertIn("&#42;", rendered)
		self.assertIn("&#126;", rendered)
		self.assertIn("&#96;", rendered)
		self.assertIn("&#45;", rendered)
		self.assertIn("&#46;", rendered)
		self.assertTrue(rendered.endswith("See attached"))

	def test_document_header_escapes_html_injection_in_filename(self):
		self.frappe.db.get_value.return_value = "<script>alert(1)</script>.pdf"
		doc_msg = make_msg(
			name="MSG-XSS",
			message_type="Template",
			content_type="document",
			attach="/files/safe.pdf",
			template="Body",
		)
		self.crm_messages = [doc_msg]

		result = get_whatsapp_messages("CRM Lead", LEAD)
		rendered = result[0]["template"]

		self.assertNotIn("<script>", rendered)
		self.assertIn("&lt;script&gt;", rendered)

	def test_messages_without_media_are_unchanged(self):
		plain = make_msg(name="MSG-PLAIN", message="Just text", template=None, attach=None)
		tpl_no_media = make_msg(
			name="MSG-TPL",
			message_type="Template",
			content_type="text",
			attach=None,
			template="Hello {{1}}",
		)
		self.crm_messages = [plain, tpl_no_media]

		result = get_whatsapp_messages("CRM Lead", LEAD)

		self.assertEqual(result[0]["message"], "Just text")
		self.assertEqual(result[1]["template"], "Hello {{1}}")

	def test_decoration_error_logs_and_returns_crm_list(self):
		msg = make_msg(
			name="MSG-ERR",
			message_type="Template",
			content_type="document",
			attach="/files/doc.pdf",
			template="Body",
		)
		self.crm_messages = [msg]
		self.frappe.db.get_value.side_effect = RuntimeError("db down")

		result = get_whatsapp_messages("CRM Lead", LEAD)

		self.assertIs(result, self.crm_messages)
		self.frappe.log_error.assert_called_once()

	def test_cross_record_reaction_with_same_number_is_shown_and_empty_removes_it(self):
		target = make_msg(name="MSG-TARGET", message_id="wamid.T1", type="Outgoing", to=CUSTOMER)
		self.crm_messages = [target]

		# Latest reaction has emoji
		self.frappe.get_all.side_effect = [
			[
				{
					"content_type": "reaction",
					"reply_to_message_id": "wamid.T1",
					"message": "👍",
					"type": "Incoming",
					"from": CUSTOMER,
					"to": None,
				},
				{
					"content_type": "reaction",
					"reply_to_message_id": "wamid.T1",
					"message": "❤️",
					"type": "Incoming",
					"from": CUSTOMER,
					"to": None,
				},
			],
		]

		result = get_whatsapp_messages("CRM Lead", LEAD)
		self.assertEqual(result[0]["reaction"], "❤️")

		# Now latest reaction is empty (removed)
		self.frappe.get_all.side_effect = [
			[
				{
					"content_type": "reaction",
					"reply_to_message_id": "wamid.T1",
					"message": "❤️",
					"type": "Incoming",
					"from": CUSTOMER,
					"to": None,
				},
				{
					"content_type": "reaction",
					"reply_to_message_id": "wamid.T1",
					"message": "",
					"type": "Incoming",
					"from": CUSTOMER,
					"to": None,
				},
			],
		]

		result = get_whatsapp_messages("CRM Lead", LEAD)
		self.assertEqual(result[0]["reaction"], "")

	def test_reaction_or_reply_from_another_number_is_ignored(self):
		target = make_msg(name="MSG-TARGET", message_id="wamid.T1", type="Outgoing", to=CUSTOMER)
		reply = make_msg(
			name="MSG-REPLY",
			message_id="wamid.R1",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.OTHER"},
		)
		self.crm_messages = [target, reply]

		self.frappe.get_all.side_effect = [
			# Reactions query: reaction from OTHER_CUSTOMER
			[
				{
					"content_type": "reaction",
					"reply_to_message_id": "wamid.T1",
					"message": "🔥",
					"type": "Incoming",
					"from": OTHER_CUSTOMER,
					"to": None,
				}
			],
			# Missing reply targets query: message belonging to OTHER_CUSTOMER
			[
				{
					"name": "MSG-OTHER",
					"message_id": "wamid.OTHER",
					"type": "Outgoing",
					"to": OTHER_CUSTOMER,
					"from": None,
					"message": "Secret from another lead",
					"message_type": "Manual",
					"template": None,
					"profile_name": None,
				}
			],
		]

		result = get_whatsapp_messages("CRM Lead", LEAD)
		self.assertNotIn("reaction", result[0])
		self.assertNotIn("reply_message", result[1])

	def test_reply_target_not_in_list_gets_quote_from_same_number(self):
		reply = make_msg(
			name="MSG-REPLY",
			message_id="wamid.R1",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.OLD"},
		)
		self.crm_messages = [reply]

		self.frappe.get_all.side_effect = [
			[],  # reactions
			[
				{
					"name": "MSG-OLD",
					"message_id": "wamid.OLD",
					"type": "Outgoing",
					"to": CUSTOMER,
					"from": None,
					"message": "Earlier quote",
					"message_type": "Manual",
					"template": None,
					"profile_name": None,
				}
			],
		]

		result = get_whatsapp_messages("CRM Lead", LEAD)
		self.assertEqual(result[0]["reply_message"], "Earlier quote")
		self.assertEqual(result[0]["reply_to"], "MSG-OLD")
		self.assertEqual(result[0]["reply_to_type"], "Outgoing")

	def test_failed_message_shows_failure_reason_under_message(self):
		failed_msg = make_msg(
			name="MSG-FAIL",
			status="failed",
			message_type="Template",
			template="Promo body",
		)
		self.crm_messages = [failed_msg]
		self.frappe.get_all.return_value = [
			{
				"name": "MSG-FAIL",
				"failure_reason": "Not delivered: Meta limits marketing messages to this person.",
			}
		]

		result = get_whatsapp_messages("CRM Lead", LEAD)

		self.assertIn("Promo body", result[0]["template"])
		self.assertIn("Not delivered: Meta limits marketing messages to this person", result[0]["template"])


class TestPublishAfterCommit(unittest.TestCase):
	@patch("whatsapp_standalone.chat_view.frappe")
	def test_publish_after_commit_sends_realtime_with_after_commit_true(self, mock_frappe):
		doc = types.SimpleNamespace(
			reference_doctype="CRM Lead",
			reference_name=LEAD,
			get=lambda k, d=None: {"reference_doctype": "CRM Lead", "reference_name": LEAD}.get(k, d),
		)

		publish_after_commit(doc)

		mock_frappe.publish_realtime.assert_called_once_with(
			"whatsapp_message",
			{"reference_doctype": "CRM Lead", "reference_name": LEAD},
			doctype="CRM Lead",
			docname=LEAD,
			after_commit=True,
		)
