"""Tests for the CRM WhatsApp chat view decoration and after-commit realtime event."""

import json
import types
import unittest
from unittest.mock import create_autospec, MagicMock, patch

import frappe
import frappe.permissions

from whatsapp_standalone.echoes import MAPS_BASE_URL
from whatsapp_standalone.chat_view import (
	_has_reference_read_permission,
	get_whatsapp_messages,
	publish_after_commit,
)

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
		archive_patcher = patch("whatsapp_standalone.template_archive.frappe", new=self.frappe)
		archive_patcher.start()
		self.addCleanup(archive_patcher.stop)

		self.crm_messages = []
		self.crm_fn = MagicMock(side_effect=lambda dt, dn: self.crm_messages)
		self.frappe.get_attr.return_value = self.crm_fn
		self.frappe.get_traceback.return_value = "traceback"
		self.frappe.db.get_value.return_value = None
		self.frappe.get_all.return_value = []
		# Autospec the real function: a keyword it does not accept must fail here, not only on a site.
		self.frappe.permissions.has_permission = create_autospec(
			frappe.permissions.has_permission, return_value=True
		)
		self.frappe.DoesNotExistError = frappe.DoesNotExistError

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
		self.assertEqual(result[0]["reply_to"], "MSG-REPLY")
		self.assertEqual(result[0]["reply_to_type"], "Outgoing")

	def test_reply_target_in_list_uses_target_name_and_empty_quote_is_string(self):
		in_list_target = make_msg(
			name="MSG-IN-LIST",
			message_id="wamid.INLIST",
			type="Outgoing",
			to=CUSTOMER,
			content_type="image",
			message=None,
		)
		reply_to_in_list = make_msg(
			name="MSG-R1",
			message_id="wamid.R1",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.INLIST"},
		)
		reply_to_empty = make_msg(
			name="MSG-R2",
			message_id="wamid.R2",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.EMPTY"},
		)
		self.crm_messages = [in_list_target, reply_to_in_list, reply_to_empty]
		self.frappe.get_all.side_effect = [
			[],  # reactions
			[
				{
					"name": "MSG-IN-LIST",
					"message_id": "wamid.INLIST",
					"type": "Outgoing",
					"to": CUSTOMER,
					"from": None,
					"content_type": "image",
					"message": None,
					"message_type": "Manual",
					"template": None,
					"template_parameters": None,
					"profile_name": None,
					"reference_doctype": "CRM Lead",
					"reference_name": LEAD,
				},
				{
					"name": "MSG-EMPTY",
					"message_id": "wamid.EMPTY",
					"type": "Outgoing",
					"to": CUSTOMER,
					"from": None,
					"content_type": None,
					"message": None,
					"message_type": "Manual",
					"template": None,
					"template_parameters": None,
					"profile_name": None,
					"reference_doctype": None,
					"reference_name": None,
				},
			],
		]

		result = get_whatsapp_messages("CRM Lead", LEAD)
		self.assertEqual(result[1]["reply_to"], "MSG-IN-LIST")
		self.assertEqual(result[1]["reply_message"], "[image]")
		self.assertEqual(result[2]["reply_to"], "MSG-R2")
		self.assertEqual(result[2]["reply_message"], "")

	def test_cross_record_reply_to_template_renders_body_with_parameters(self):
		reply_tpl = make_msg(
			name="MSG-R-TPL",
			message_id="wamid.RT1",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.TPL"},
		)
		reply_missing_tpl = make_msg(
			name="MSG-R-MISS",
			message_id="wamid.RT2",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.TPL_MISS"},
		)
		self.crm_messages = [reply_tpl, reply_missing_tpl]
		self.frappe.get_all.side_effect = [
			[],  # reactions
			[
				{
					"name": "MSG-TPL",
					"message_id": "wamid.TPL",
					"type": "Outgoing",
					"to": CUSTOMER,
					"from": None,
					"content_type": "text",
					"message": "Template message",
					"message_type": "Template",
					"template": "TPL-REC-NAME",
					"template_parameters": '["Asha", "Walue"]',
					"profile_name": None,
					"reference_doctype": "CRM Lead",
					"reference_name": LEAD,
				},
				{
					"name": "MSG-TPL-MISS",
					"message_id": "wamid.TPL_MISS",
					"type": "Outgoing",
					"to": CUSTOMER,
					"from": None,
					"content_type": "text",
					"message": None,
					"message_type": "Template",
					"template": "MISSING-TPL-REC",
					"template_parameters": None,
					"profile_name": None,
					"reference_doctype": "CRM Lead",
					"reference_name": LEAD,
				},
			],
		]

		def get_value(doctype, name, fieldname, as_dict=False):
			if doctype == "WhatsApp Templates" and name == "TPL-REC-NAME":
				return "Hi {{1}}, welcome to {{2}}!"
			return None

		self.frappe.db.get_value.side_effect = get_value

		result = get_whatsapp_messages("CRM Lead", LEAD)
		self.assertEqual(result[0]["reply_message"], "Hi Asha, welcome to Walue!")
		self.assertNotIn("TPL-REC-NAME", result[0]["reply_message"])
		self.assertEqual(result[1]["reply_message"], "")
		self.assertNotIn("MISSING-TPL-REC", result[1]["reply_message"])

	def test_cross_record_reactions_and_replies_require_read_permission(self):
		target = make_msg(name="MSG-TARGET", message_id="wamid.T1", type="Outgoing", to=CUSTOMER)
		reply_denied = make_msg(
			name="MSG-R-DENY",
			message_id="wamid.R1",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.SECRET"},
		)
		reply_unlinked = make_msg(
			name="MSG-R-OPEN",
			message_id="wamid.R2",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.OPEN"},
		)
		self.crm_messages = [target, reply_denied, reply_unlinked]

		self.frappe.permissions.has_permission.side_effect = (
			lambda dt, ptype="read", doc=None, **kwargs: doc != "DEAL-SECRET"
		)
		self.frappe.get_all.side_effect = [
			[
				{
					"content_type": "reaction",
					"reply_to_message_id": "wamid.T1",
					"message": "👍",
					"type": "Incoming",
					"from": CUSTOMER,
					"to": None,
					"reference_doctype": None,
					"reference_name": None,
				},
				{
					"content_type": "reaction",
					"reply_to_message_id": "wamid.T1",
					"message": "🔥",
					"type": "Incoming",
					"from": CUSTOMER,
					"to": None,
					"reference_doctype": "CRM Deal",
					"reference_name": "DEAL-SECRET",
				},
			],
			[
				{
					"name": "MSG-SECRET",
					"message_id": "wamid.SECRET",
					"type": "Outgoing",
					"to": CUSTOMER,
					"from": None,
					"content_type": "text",
					"message": "Confidential",
					"message_type": "Manual",
					"template": None,
					"template_parameters": None,
					"profile_name": None,
					"reference_doctype": "CRM Deal",
					"reference_name": "DEAL-SECRET",
				},
				{
					"name": "MSG-OPEN",
					"message_id": "wamid.OPEN",
					"type": "Outgoing",
					"to": CUSTOMER,
					"from": None,
					"content_type": "text",
					"message": "Unlinked quote",
					"message_type": "Manual",
					"template": None,
					"template_parameters": None,
					"profile_name": None,
					"reference_doctype": None,
					"reference_name": None,
				},
			],
		]

		result = get_whatsapp_messages("CRM Lead", LEAD)
		self.assertEqual(result[0]["reaction"], "👍")
		self.assertNotIn("reply_message", result[1])
		self.assertEqual(result[2]["reply_message"], "Unlinked quote")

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

	def test_failed_image_or_video_with_attach_path_replaces_path_with_failure_note(self):
		img_path = make_msg(
			name="MSG-IMG-PATH",
			status="failed",
			content_type="image",
			message="/files/photo.jpg",
		)
		vid_private = make_msg(
			name="MSG-VID-PRIV",
			status="failed",
			content_type="video",
			message="/private/files/clip.mp4",
		)
		img_caption = make_msg(
			name="MSG-IMG-CAP",
			status="failed",
			content_type="image",
			message="Look at this",
		)
		self.crm_messages = [img_path, vid_private, img_caption]
		self.frappe.get_all.return_value = [
			{"name": "MSG-IMG-PATH", "failure_reason": "Media failed"},
			{"name": "MSG-VID-PRIV", "failure_reason": "Video failed"},
			{"name": "MSG-IMG-CAP", "failure_reason": "Caption failed"},
		]

		result = get_whatsapp_messages("CRM Lead", LEAD)

		self.assertNotIn("/files/photo", result[0]["message"])
		self.assertIn("Media failed", result[0]["message"])
		self.assertNotIn("/private/files/clip", result[1]["message"])
		self.assertIn("Video failed", result[1]["message"])
		self.assertIn("Look at this", result[2]["message"])
		self.assertIn("Caption failed", result[2]["message"])

	def test_null_strings_sanitized_even_when_decorations_fail_and_absent_keys_not_added(self):
		null_msg = make_msg(name="MSG-NULL", message=None, is_reply=1, reply_message=None)
		null_tpl = make_msg(
			name="MSG-TPL-NULL",
			message=None,
			message_type="Template",
			template=None,
		)
		non_reply_non_tpl = make_msg(
			name="MSG-NON",
			message="ok",
			message_type="Manual",
			template=None,
			is_reply=0,
			reply_message=None,
		)
		minimal = {"name": "MSG-MIN"}
		self.crm_messages = [null_msg, null_tpl, non_reply_non_tpl, minimal]
		self.frappe.get_all.side_effect = RuntimeError("db down")

		result = get_whatsapp_messages("CRM Lead", LEAD)

		self.assertEqual(result[0]["message"], "")
		self.assertEqual(result[0]["reply_message"], "")
		self.assertEqual(result[1]["message"], "")
		self.assertEqual(result[1]["template"], "")
		self.assertIsNone(result[2]["template"])
		self.assertIsNone(result[2]["reply_message"])
		self.assertNotIn("message", result[3])
		self.assertNotIn("reply_message", result[3])
		self.assertNotIn("template", result[3])
		self.frappe.log_error.assert_called_once()

	def test_deleted_reference_doc_hides_row_without_error_or_message_log(self):
		target_deleted = make_msg(name="MSG-DEL", message_id="wamid.TDEL", type="Outgoing", to=CUSTOMER)
		target_ok = make_msg(name="MSG-OK", message_id="wamid.TOK", type="Outgoing", to=CUSTOMER)
		reply_deleted = make_msg(
			name="MSG-R-DEL",
			message_id="wamid.RDEL",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.QT_DEL"},
		)
		reply_ok = make_msg(
			name="MSG-R-OK",
			message_id="wamid.ROK",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.QT_OK"},
		)
		self.crm_messages = [target_deleted, target_ok, reply_deleted, reply_ok]

		self.frappe.db.exists.side_effect = lambda doctype, name: name != "DEAL-DELETED"
		self.frappe.get_all.side_effect = [
			[
				{
					"content_type": "reaction",
					"reply_to_message_id": "wamid.TDEL",
					"message": "👍",
					"type": "Incoming",
					"from": CUSTOMER,
					"to": None,
					"reference_doctype": "CRM Deal",
					"reference_name": "DEAL-DELETED",
				},
				{
					"content_type": "reaction",
					"reply_to_message_id": "wamid.TOK",
					"message": "❤️",
					"type": "Incoming",
					"from": CUSTOMER,
					"to": None,
					"reference_doctype": "CRM Lead",
					"reference_name": LEAD,
				},
			],
			[
				{
					"name": "MSG-QT-DEL",
					"message_id": "wamid.QT_DEL",
					"type": "Outgoing",
					"to": CUSTOMER,
					"from": None,
					"content_type": "text",
					"message": "Deleted doc quote",
					"message_type": "Manual",
					"template": None,
					"template_parameters": None,
					"profile_name": None,
					"reference_doctype": "CRM Deal",
					"reference_name": "DEAL-DELETED",
				},
				{
					"name": "MSG-QT-OK",
					"message_id": "wamid.QT_OK",
					"type": "Outgoing",
					"to": CUSTOMER,
					"from": None,
					"content_type": "text",
					"message": "Visible doc quote",
					"message_type": "Manual",
					"template": None,
					"template_parameters": None,
					"profile_name": None,
					"reference_doctype": "CRM Lead",
					"reference_name": LEAD,
				},
			],
		]

		result = get_whatsapp_messages("CRM Lead", LEAD)

		self.frappe.log_error.assert_not_called()
		self.assertNotIn("reaction", result[0])
		self.assertEqual(result[1]["reaction"], "❤️")
		self.assertNotIn("reply_message", result[2])
		self.assertEqual(result[3]["reply_message"], "Visible doc quote")
		for call_args in self.frappe.permissions.has_permission.call_args_list:
			self.assertIs(call_args.kwargs.get("print_logs"), False)

	def test_archived_template_message_restores_body_header_footer_and_media(self):
		archived_msg = make_msg(
			name="MSG-ARCH",
			message_type="Template",
			content_type="text",
			attach="/files/brochure.pdf",
			template=None,
			template_parameters='["Asha", "Walue"]',
			template_header_parameters='["VIP"]',
		)
		self.crm_messages = [archived_msg]
		snapshot = json.dumps(
			{
				"template_name": "welcome_brochure",
				"template": "Hi {{1}}, welcome to {{2}}!",
				"header": "Hello {{1}}",
				"header_type": "DOCUMENT",
				"footer": "Reply STOP to opt out",
			}
		)

		def get_all_side_effect(doctype, **kwargs):
			if doctype == "WhatsApp Message" and kwargs.get("fields") == ["name", "template_archive"]:
				return [{"name": "MSG-ARCH", "template_archive": "ARCH-1"}]
			if doctype == "WhatsApp Template Archive":
				return [{"name": "ARCH-1", "snapshot": snapshot}]
			return []

		self.frappe.get_all.side_effect = get_all_side_effect
		self.frappe.db.get_value.side_effect = lambda doctype, *args, **kwargs: (
			snapshot if doctype == "WhatsApp Template Archive" else None
		)

		result = get_whatsapp_messages("CRM Lead", LEAD)

		self.assertEqual(result[0]["template_name"], "welcome_brochure")
		self.assertEqual(result[0]["header"], "Hello VIP")
		self.assertEqual(result[0]["footer"], "Reply STOP to opt out")
		self.assertIn("<a ", result[0]["template"])
		self.assertTrue(result[0]["template"].endswith("Hi Asha, welcome to Walue!"))

	def test_archived_template_with_bad_json_does_not_raise_and_leaves_fields_empty(self):
		archived_msg = make_msg(
			name="MSG-BAD-JSON",
			message_type="Template",
			template=None,
		)
		self.crm_messages = [archived_msg]

		def get_all_side_effect(doctype, **kwargs):
			if doctype == "WhatsApp Message" and kwargs.get("fields") == ["name", "template_archive"]:
				return [{"name": "MSG-BAD-JSON", "template_archive": "ARCH-BAD"}]
			if doctype == "WhatsApp Template Archive":
				return [{"name": "ARCH-BAD", "snapshot": "{not-valid-json"}]
			return []

		self.frappe.get_all.side_effect = get_all_side_effect

		result = get_whatsapp_messages("CRM Lead", LEAD)

		self.frappe.log_error.assert_not_called()
		self.assertEqual(result[0]["template"], "")

	def test_archived_template_with_non_string_snapshot_values_does_not_abort_decoration(self):
		archived_msg = make_msg(
			name="MSG-NON-STR",
			message_type="Template",
			template=None,
			attach="https://files.example/x.pdf",
		)
		self.crm_messages = [archived_msg]
		snapshot = json.dumps({"template": 123, "header": ["x"], "header_type": 5, "footer": None})

		def get_all_side_effect(doctype, **kwargs):
			if doctype == "WhatsApp Message" and kwargs.get("fields") == ["name", "template_archive"]:
				return [{"name": "MSG-NON-STR", "template_archive": "ARCH-NS"}]
			if doctype == "WhatsApp Template Archive":
				return [{"name": "ARCH-NS", "snapshot": snapshot}]
			return []

		self.frappe.get_all.side_effect = get_all_side_effect

		result = get_whatsapp_messages("CRM Lead", LEAD)

		self.frappe.log_error.assert_not_called()
		self.assertEqual(result[0]["template"], "")
		self.assertEqual(result[0]["header"], "")

	def test_cross_record_reply_to_archived_template_renders_quote_and_missing_returns_empty(self):
		reply_archived = make_msg(
			name="MSG-R-ARCH",
			message_id="wamid.RA1",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.ARCH"},
		)
		reply_neither = make_msg(
			name="MSG-R-NONE",
			message_id="wamid.RN1",
			type="Incoming",
			**{"from": CUSTOMER, "to": None, "is_reply": 1, "reply_to_message_id": "wamid.NONE"},
		)
		self.crm_messages = [reply_archived, reply_neither]
		self.frappe.get_all.side_effect = [
			[],  # reactions
			[
				{
					"name": "MSG-ARCH-TARGET",
					"message_id": "wamid.ARCH",
					"type": "Outgoing",
					"to": CUSTOMER,
					"from": None,
					"content_type": "text",
					"message": "Template message",
					"message_type": "Template",
					"template": None,
					"template_archive": "ARCH-QUOTE",
					"template_parameters": '["Asha", "Walue"]',
					"profile_name": None,
					"reference_doctype": "CRM Lead",
					"reference_name": LEAD,
				},
				{
					"name": "MSG-NONE-TARGET",
					"message_id": "wamid.NONE",
					"type": "Outgoing",
					"to": CUSTOMER,
					"from": None,
					"content_type": "text",
					"message": None,
					"message_type": "Template",
					"template": None,
					"template_archive": None,
					"template_parameters": None,
					"profile_name": None,
					"reference_doctype": "CRM Lead",
					"reference_name": LEAD,
				},
			],
		]

		snapshot = json.dumps({"template": "Hi {{1}}, welcome to {{2}}!"})
		self.frappe.db.get_value.side_effect = lambda doctype, name, fieldname, as_dict=False: (
			snapshot if doctype == "WhatsApp Template Archive" and name == "ARCH-QUOTE" else None
		)

		result = get_whatsapp_messages("CRM Lead", LEAD)

		self.assertEqual(result[0]["reply_message"], "Hi Asha, welcome to Walue!")
		self.assertEqual(result[1]["reply_message"], "")
		self.frappe.log_error.assert_not_called()


class TestMapLinks(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.chat_view.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)
		archive_patcher = patch("whatsapp_standalone.template_archive.frappe", new=self.frappe)
		archive_patcher.start()
		self.addCleanup(archive_patcher.stop)
		self.frappe.db.get_value.return_value = None
		self.frappe.get_all.return_value = []

	def decorate(self, **extra):
		message = make_msg(**extra)
		self.frappe.get_attr.return_value = lambda dt, dn: [message]
		return get_whatsapp_messages("CRM Lead", LEAD)[0]["message"]

	def link(self, url):
		return f'<a href="{url}" rel="noopener noreferrer" style="text-decoration:underline">{url}</a>'

	def test_a_map_address_on_its_own_line_becomes_a_link(self):
		for coordinates in ("12.5,77.25", "-33.5,-70.25", "0,0"):
			with self.subTest(coordinates=coordinates):
				url = f"{MAPS_BASE_URL}{coordinates}"
				self.assertEqual(self.decorate(message=f"Office\n{url}"), f"Office\n{self.link(url)}")

	def test_text_that_is_not_exactly_a_map_address_is_left_alone(self):
		url = f"{MAPS_BASE_URL}12.5,77.25"
		for text in (
			"Hello",
			"",
			f'<a href="{url}">map</a>',
			f'{url}"onmouseover="x',
			f"{MAPS_BASE_URL}<script>",
			f"x{url}",
		):
			with self.subTest(text=text):
				self.assertEqual(self.decorate(message=text), text)

	def test_only_text_messages_are_changed(self):
		url = f"{MAPS_BASE_URL}12.5,77.25"
		self.assertEqual(self.decorate(message=url, content_type="document"), url)
		self.assertEqual(self.decorate(message=None), "")


class TestPublishAfterCommit(unittest.TestCase):
	@patch("whatsapp_standalone.chat_view.frappe")
	def test_deleted_reference_is_never_loaded(self, mock_frappe):
		"""Loading a missing document puts "not found" in the user's messages, even with print_logs off."""
		mock_frappe.db.exists.return_value = None
		cache = {}

		allowed = _has_reference_read_permission(
			{"reference_doctype": "CRM Lead", "reference_name": "CRM-LEAD-GONE"}, cache
		)

		self.assertFalse(allowed)
		mock_frappe.permissions.has_permission.assert_not_called()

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
