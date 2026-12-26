"""Tests for the WhatsApp webhook adapter. `frappe` and the upstream webhook are mocked."""

import json
import unittest
from unittest.mock import MagicMock, call, patch

import frappe
from frappe_whatsapp.utils import webhook as _frappe_whatsapp_webhook

from whatsapp_standalone.activity_timeline import _build_row
from whatsapp_standalone.echoes import MAPS_BASE_URL
from whatsapp_standalone.webhook_adapter import (
	normalise_message,
	split_payload,
	webhook,
)

PHONE_ID = "PHONE-ID-1"
CUSTOMER = "15550001111"
USER_ID = "user-abc-123"


def _make_payload(changes):
	return {
		"object": "whatsapp_business_account",
		"entry": [{"id": "WABA-1", "changes": changes}],
	}


def _messages_change(messages=None, statuses=None, field="messages"):
	value = {
		"messaging_product": "whatsapp",
		"metadata": {"display_phone_number": "15559990000", "phone_number_id": PHONE_ID},
	}
	if messages is not None:
		value["messages"] = messages
	if statuses is not None:
		value["statuses"] = statuses
	return {"field": field, "value": value}


class TestNormaliseMessage(unittest.TestCase):
	def test_contacts_becomes_text_with_each_name_and_phone(self):
		msg = {
			"from": CUSTOMER,
			"id": "wamid.C1",
			"type": "contacts",
			"contacts": [
				{
					"name": {"formatted_name": "Test Contact One"},
					"phones": [{"phone": "+15550002222"}],
					"vcard": "BEGIN:VCARD...",
				},
				{
					"name": {"formatted_name": "Test Contact Two"},
					"phones": [{"phone": "+15550003333"}, {"phone": "+15550004444"}],
				},
			],
		}

		out = normalise_message(msg)

		self.assertEqual(out["type"], "text")
		body = out["text"]["body"]
		self.assertIn("Test Contact One", body)
		self.assertIn("+15550002222", body)
		self.assertIn("Test Contact Two", body)
		self.assertIn("+15550003333", body)
		self.assertIn("+15550004444", body)

	def test_location_becomes_text_with_name_address_and_map_link(self):
		msg = {
			"from": CUSTOMER,
			"id": "wamid.L1",
			"type": "location",
			"location": {
				"name": "Example Office",
				"address": "100 Test Street",
				"latitude": 12.9716,
				"longitude": 77.5946,
			},
		}

		out = normalise_message(msg)

		self.assertEqual(out["type"], "text")
		body = out["text"]["body"]
		self.assertIn("Example Office", body)
		self.assertIn("100 Test Street", body)
		self.assertIn(f"{MAPS_BASE_URL}12.9716,77.5946", body)

	def test_reaction_without_emoji_sets_empty_emoji_and_activity_row_says_removed(self):
		msg = {
			"from": CUSTOMER,
			"id": "wamid.R1",
			"type": "reaction",
			"reaction": {"message_id": "wamid.TARGET"},
		}

		out = normalise_message(msg)

		self.assertEqual(out["type"], "reaction")
		self.assertEqual(out["reaction"]["emoji"], "")
		self.assertEqual(out["reaction"]["message_id"], "wamid.TARGET")

		row = _build_row(
			{
				"name": "MSG-R1",
				"type": "Incoming",
				"from": CUSTOMER,
				"profile_name": "Tester",
				"message": out["reaction"]["emoji"],
				"content_type": "reaction",
				"creation": "2026-12-03 10:00:00",
				"whatsapp_account": "Main",
			}
		)
		self.assertIn("removed a reaction", row["data"])

	def test_unsupported_and_unknown_types_become_text_placeholder_with_type(self):
		for msg_type in ("unsupported", "ephemeral_future_type"):
			with self.subTest(msg_type=msg_type):
				msg = {"from": CUSTOMER, "id": f"wamid.{msg_type}", "type": msg_type, msg_type: {}}
				out = normalise_message(msg)
				self.assertEqual(out["type"], "text")
				self.assertIn(msg_type, out["text"]["body"])

	def test_sticker_becomes_an_image_so_upstream_downloads_it(self):
		sticker = {"id": "media-st", "mime_type": "image/webp", "animated": False}
		msg = {"from": CUSTOMER, "id": "wamid.S1", "type": "sticker", "sticker": sticker}

		out = normalise_message(msg)

		self.assertEqual(out["type"], "image")
		self.assertEqual(out["image"], sticker)
		self.assertEqual(msg["type"], "sticker")

	def test_sticker_without_a_media_id_becomes_the_placeholder(self):
		for sticker in (None, {}, "bad", {"mime_type": "image/webp"}):
			with self.subTest(sticker=sticker):
				out = normalise_message(
					{"from": CUSTOMER, "id": "wamid.S2", "type": "sticker", "sticker": sticker}
				)
				self.assertEqual(out["text"]["body"], "[Unsupported message type: sticker]")

	def test_message_without_from_uses_from_user_id(self):
		msg = {
			"from_user_id": USER_ID,
			"id": "wamid.U1",
			"type": "text",
			"text": {"body": "Hello via username"},
		}

		out = normalise_message(msg)

		self.assertEqual(out["from"], USER_ID)


class TestSplitPayload(unittest.TestCase):
	def test_two_entries_with_two_messages_split_into_four_single_message_payloads(self):
		payload = {
			"object": "whatsapp_business_account",
			"entry": [
				{
					"id": "E1",
					"changes": [
						_messages_change(
							messages=[
								{"from": CUSTOMER, "id": "wamid.1", "type": "text", "text": {"body": "One"}},
								{"from": CUSTOMER, "id": "wamid.2", "type": "text", "text": {"body": "Two"}},
							]
						)
					],
				},
				{
					"id": "E2",
					"changes": [
						_messages_change(
							messages=[
								{
									"from": CUSTOMER,
									"id": "wamid.3",
									"type": "text",
									"text": {"body": "Three"},
								},
								{"from": CUSTOMER, "id": "wamid.4", "type": "text", "text": {"body": "Four"}},
							]
						)
					],
				},
			],
		}

		items = split_payload(payload)

		self.assertEqual(len(items), 4)
		ids = [item["entry"][0]["changes"][0]["value"]["messages"][0]["id"] for item in items]
		self.assertEqual(ids, ["wamid.1", "wamid.2", "wamid.3", "wamid.4"])


class TestWebhook(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.webhook_adapter.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)

		self.frappe.request.method = "POST"
		self.frappe._dict = frappe._dict
		self.frappe.db.exists.return_value = None
		self.frappe.get_traceback.return_value = "traceback"
		self.frappe.get_doc.side_effect = lambda values: MagicMock(values=values)

		for name, result in (("get", "GET-OK"), ("post", None)):
			upstream_patcher = patch.object(_frappe_whatsapp_webhook, name, return_value=result)
			upstream_patcher.start()
			self.addCleanup(upstream_patcher.stop)

	def test_get_verification_passes_through_unchanged(self):
		self.frappe.request.method = "GET"

		result = webhook()

		_frappe_whatsapp_webhook.get.assert_called_once_with()
		_frappe_whatsapp_webhook.post.assert_not_called()
		self.assertEqual(result, "GET-OK")

	def test_two_entries_with_two_messages_call_upstream_post_for_each_message(self):
		self.frappe.local.form_dict = {
			"object": "whatsapp_business_account",
			"entry": [
				{
					"id": "E1",
					"changes": [
						_messages_change(
							messages=[
								{"from": CUSTOMER, "id": "wamid.1", "type": "text", "text": {"body": "A"}},
								{"from": CUSTOMER, "id": "wamid.2", "type": "text", "text": {"body": "B"}},
							]
						)
					],
				},
				{
					"id": "E2",
					"changes": [
						_messages_change(
							messages=[
								{"from": CUSTOMER, "id": "wamid.3", "type": "text", "text": {"body": "C"}},
								{"from": CUSTOMER, "id": "wamid.4", "type": "text", "text": {"body": "D"}},
							]
						)
					],
				},
			],
		}

		posted_ids = []
		_frappe_whatsapp_webhook.post.side_effect = lambda: posted_ids.append(
			self.frappe.local.form_dict["entry"][0]["changes"][0]["value"]["messages"][0]["id"]
		)

		webhook()

		self.assertEqual(_frappe_whatsapp_webhook.post.call_count, 4)
		self.assertEqual(posted_ids, ["wamid.1", "wamid.2", "wamid.3", "wamid.4"])

	def test_upstream_sees_a_frappe_dict_form_dict_so_media_files_can_be_saved(self):
		# frappe's `File.validate` reads `frappe.form_dict.file_size`; a plain dict raises AttributeError.
		self.frappe.local.form_dict = _make_payload(
			[
				_messages_change(
					messages=[{"from": CUSTOMER, "id": "wamid.V1", "type": "video", "video": {"id": "m1"}}]
				)
			]
		)
		seen = []
		_frappe_whatsapp_webhook.post.side_effect = lambda: seen.append(self.frappe.local.form_dict)

		webhook()

		self.assertIsInstance(seen[0], frappe._dict)
		self.assertIsNone(seen[0].file_size)

	def test_failure_in_item_1_is_logged_and_item_2_is_still_saved(self):
		self.frappe.local.form_dict = _make_payload(
			[
				_messages_change(
					messages=[
						{"from": CUSTOMER, "id": "wamid.FAIL", "type": "text", "text": {"body": "Fail"}},
						{"from": CUSTOMER, "id": "wamid.OK", "type": "text", "text": {"body": "Pass"}},
					]
				)
			]
		)

		posted_ids = []

		def post_side_effect():
			msg_id = self.frappe.local.form_dict["entry"][0]["changes"][0]["value"]["messages"][0]["id"]
			if msg_id == "wamid.FAIL":
				raise RuntimeError("boom")
			posted_ids.append(msg_id)

		_frappe_whatsapp_webhook.post.side_effect = post_side_effect

		webhook()

		self.assertEqual(posted_ids, ["wamid.OK"])
		self.frappe.db.rollback.assert_called_once()
		self.frappe.log_error.assert_called_once()
		self.frappe.get_doc.assert_called_once()
		log_doc_arg = self.frappe.get_doc.call_args[0][0]
		self.assertEqual(log_doc_arg["doctype"], "WhatsApp Notification Log")
		self.assertIn("wamid.FAIL", log_doc_arg["meta_data"])
		error_msg = self.frappe.log_error.call_args.kwargs.get("message", "")
		self.assertIn("wamid.FAIL", error_msg)

	def test_rollback_after_a_commit_inside_the_item(self):
		# An app that saves files in S3 commits after each upload. That removes the savepoint.
		def rollback(save_point=None):
			if save_point:
				raise RuntimeError("SAVEPOINT whatsapp_webhook_item does not exist")

		self.frappe.db.rollback.side_effect = rollback
		self.frappe.get_traceback.side_effect = lambda: f"traceback {self.frappe.db.rollback.call_count}"
		self.frappe.local.form_dict = _make_payload(
			[
				_messages_change(
					messages=[
						{"from": CUSTOMER, "id": "wamid.FAIL", "type": "text", "text": {"body": "Fail"}},
						{"from": CUSTOMER, "id": "wamid.OK", "type": "text", "text": {"body": "Pass"}},
					]
				)
			]
		)
		_frappe_whatsapp_webhook.post.side_effect = [RuntimeError("boom"), None]

		webhook()

		self.assertEqual(
			self.frappe.db.rollback.call_args_list, [call(save_point="whatsapp_webhook_item"), call()]
		)
		self.assertEqual(_frappe_whatsapp_webhook.post.call_count, 2)
		self.assertIn("wamid.FAIL", self.frappe.get_doc.call_args.args[0]["meta_data"])
		error = self.frappe.log_error.call_args.kwargs["message"]
		self.assertIn("traceback 0", error)  # The one of the item, not the one of the rollback.
		self.assertIn("wamid.FAIL", error)

	def test_failure_while_storing_rollback_log_does_not_raise_or_drop_next_item(self):
		self.frappe.local.form_dict = _make_payload(
			[
				_messages_change(
					messages=[
						{"from": CUSTOMER, "id": "wamid.FAIL", "type": "text", "text": {"body": "Fail"}},
						{"from": CUSTOMER, "id": "wamid.OK", "type": "text", "text": {"body": "Pass"}},
					]
				)
			]
		)
		self.frappe.get_doc.return_value.insert.side_effect = RuntimeError("log insert failed")
		self.frappe.get_doc.side_effect = None

		posted_ids = []

		def post_side_effect():
			msg_id = self.frappe.local.form_dict["entry"][0]["changes"][0]["value"]["messages"][0]["id"]
			if msg_id == "wamid.FAIL":
				raise RuntimeError("boom")
			posted_ids.append(msg_id)

		_frappe_whatsapp_webhook.post.side_effect = post_side_effect

		webhook()

		self.assertEqual(posted_ids, ["wamid.OK"])
		self.frappe.log_error.assert_called_once()
		self.assertIn("wamid.FAIL", self.frappe.log_error.call_args.kwargs.get("message", ""))

	def test_repeated_message_id_is_skipped(self):
		self.frappe.local.form_dict = _make_payload(
			[
				_messages_change(
					messages=[
						{"from": CUSTOMER, "id": "wamid.DUP", "type": "text", "text": {"body": "Dup"}},
					]
				)
			]
		)
		self.frappe.db.exists.return_value = "MSG-EXISTING"

		webhook()

		_frappe_whatsapp_webhook.post.assert_not_called()

	def test_status_for_unknown_message_id_stores_log_and_raises_nothing(self):
		self.frappe.local.form_dict = _make_payload(
			[_messages_change(statuses=[{"id": "wamid.UNKNOWN", "status": "delivered"}])]
		)
		self.frappe.db.exists.return_value = None

		webhook()

		_frappe_whatsapp_webhook.post.assert_not_called()
		self.frappe.get_doc.assert_called_once()
		logged = self.frappe.get_doc.call_args.args[0]
		self.assertEqual(logged["doctype"], "WhatsApp Notification Log")
		self.assertEqual(logged["template"], "Webhook")
		self.assertIn("wamid.UNKNOWN", logged["meta_data"])

	def test_echoes_and_template_status_changes_pass_to_upstream_unchanged(self):
		echo_change = {"field": "smb_message_echoes", "value": {"message_echoes": [{"id": "wamid.E1"}]}}
		tpl_change = {
			"field": "message_template_status_update",
			"value": {"event": "APPROVED", "message_template_id": "T1"},
		}
		self.frappe.local.form_dict = _make_payload([echo_change, tpl_change])

		seen_fields = []
		_frappe_whatsapp_webhook.post.side_effect = lambda: seen_fields.append(
			self.frappe.local.form_dict["entry"][0]["changes"][0]["field"]
		)

		webhook()

		self.assertEqual(seen_fields, ["smb_message_echoes", "message_template_status_update"])

	def test_wrong_or_missing_payload_shape_is_logged_and_returns_without_error(self):
		self.frappe.local.form_dict = {"unexpected": "shape"}

		webhook()

		_frappe_whatsapp_webhook.post.assert_not_called()
		self.frappe.get_doc.assert_called_once()
		logged = self.frappe.get_doc.call_args.args[0]
		self.assertEqual(logged["doctype"], "WhatsApp Notification Log")
		self.assertEqual(json.loads(logged["meta_data"]), {"unexpected": "shape"})
