"""Tests for the Business-app echo sync. `frappe` is mocked; no site or database is used."""

import json
import types
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

from whatsapp_standalone.echoes import MAPS_BASE_URL, format_contacts, sync_message_echoes

PHONE_ID = "PHONE-ID-1"
CUSTOMER = "15550001111"


def make_log(echoes, field="smb_message_echoes", template="Webhook", key="message_echoes"):
	"""Build a stand-in `WhatsApp Notification Log` holding one webhook change."""
	value = {"metadata": {"phone_number_id": PHONE_ID}, key: echoes}
	payload = {"entry": [{"changes": [{"field": field, "value": value}]}]}
	return types.SimpleNamespace(name="LOG-1", template=template, meta_data=json.dumps(payload))


def text_echo(message_id="wamid.A", body="Sure"):
	return {
		"from": "15559990000",
		"to": CUSTOMER,
		"id": message_id,
		"timestamp": "1794589995",
		"type": "text",
		"text": {"body": body},
	}


class TestFormatContacts(unittest.TestCase):
	def test_dash_in_a_name_is_not_left_for_crm_to_turn_into_a_bullet(self):
		contacts = [{"name": {"formatted_name": "Some Person - HR"}, "phones": [{"phone": "+1 555"}]}]

		self.assertEqual(format_contacts(contacts), "Some Person \u2013 HR: +1 555")

	def test_hyphens_inside_words_and_numbers_are_kept(self):
		contacts = [{"name": {"formatted_name": "Anne-Marie"}, "phones": [{"phone": "+1 555-0100"}]}]

		self.assertEqual(format_contacts(contacts), "Anne-Marie: +1 555-0100")


class TestSyncMessageEchoes(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.echoes.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)
		self.frappe.db.exists.return_value = None
		self.frappe.db.get_value.return_value = "Main Account"
		self.frappe.get_doc.side_effect = lambda values: MagicMock(values=values)

	def saved_values(self):
		return [call.args[0] for call in self.frappe.get_doc.call_args_list]

	def test_text_echo_is_saved_as_outgoing_message(self):
		sync_message_echoes(make_log([text_echo()]))

		self.assertEqual(
			self.saved_values(),
			[
				{
					"doctype": "WhatsApp Message",
					"type": "Outgoing",
					"to": CUSTOMER,
					"message": "Sure",
					"message_id": "wamid.A",
					"content_type": "text",
					"status": "sent",
					"whatsapp_account": "Main Account",
				}
			],
		)

	def test_echo_is_inserted_without_sending_it_to_meta_again(self):
		docs = []
		self.frappe.get_doc.side_effect = lambda values: docs.append(MagicMock()) or docs[-1]

		sync_message_echoes(make_log([text_echo()]))

		doc = docs[0]
		self.assertNotIsInstance(doc.send_outgoing, MagicMock)  # replaced with a no-op
		self.assertIsNone(doc.send_outgoing())
		doc.insert.assert_called_once_with(ignore_permissions=True)

	def test_message_keeps_the_time_it_was_sent(self):
		docs = []
		self.frappe.get_doc.side_effect = lambda values: docs.append(MagicMock()) or docs[-1]
		self.frappe.utils.convert_utc_to_system_timezone.side_effect = lambda value: value

		sync_message_echoes(make_log([text_echo()]))

		args, kwargs = docs[0].db_set.call_args
		self.assertEqual(args[0], "creation")
		self.assertEqual(args[1], datetime(2026, 11, 13, 17, 13, 15))  # 1794589995 as naive UTC
		self.assertEqual(kwargs, {"update_modified": False})

	def test_reaction_echo_points_at_the_reacted_message(self):
		echo = {
			"to": CUSTOMER,
			"id": "wamid.R",
			"type": "reaction",
			"reaction": {"message_id": "wamid.X", "emoji": "👍"},
		}

		sync_message_echoes(make_log([echo]))

		saved = self.saved_values()[0]
		self.assertEqual(saved["content_type"], "reaction")
		self.assertEqual(saved["message"], "👍")
		self.assertEqual(saved["reply_to_message_id"], "wamid.X")

	def test_removed_reaction_echo_without_emoji_saves_empty_message(self):
		echo = {
			"to": CUSTOMER,
			"id": "wamid.R_REM",
			"type": "reaction",
			"reaction": {"message_id": "wamid.X"},
		}

		sync_message_echoes(make_log([echo]))

		saved = self.saved_values()[0]
		self.assertEqual(saved["content_type"], "reaction")
		self.assertEqual(saved["message"], "")
		self.assertEqual(saved["reply_to_message_id"], "wamid.X")

	def test_every_echo_in_one_webhook_is_saved(self):
		sync_message_echoes(make_log([text_echo("wamid.A"), text_echo("wamid.B", "💀")]))

		self.assertEqual([v["message_id"] for v in self.saved_values()], ["wamid.A", "wamid.B"])

	def test_duplicate_message_id_is_skipped(self):
		self.frappe.db.exists.return_value = "MSG-EXISTING"

		sync_message_echoes(make_log([text_echo()]))

		self.frappe.get_doc.assert_not_called()

	def test_account_is_left_to_the_default_when_phone_id_is_unknown(self):
		self.frappe.db.get_value.return_value = None

		sync_message_echoes(make_log([text_echo()]))

		self.assertNotIn("whatsapp_account", self.saved_values()[0])

	def test_ignored_payloads_save_nothing(self):
		ignored = {
			"customer message webhook": make_log([text_echo()], field="messages", key="messages"),
			"other log type": make_log([text_echo()], template="Text Message"),
			"echo without id": make_log([{"to": CUSTOMER, "type": "text", "text": {"body": "x"}}]),
			"echo without recipient": make_log([{"id": "wamid.N", "type": "text", "text": {"body": "x"}}]),
			"empty text": make_log([text_echo(body="")]),
			"empty echo list": make_log([]),
			"invalid json": types.SimpleNamespace(name="L", template="Webhook", meta_data="{not json"),
			"missing meta_data": types.SimpleNamespace(name="L", template="Webhook", meta_data=None),
			"json list": types.SimpleNamespace(name="L", template="Webhook", meta_data="[]"),
			"entry not a list": types.SimpleNamespace(name="L", template="Webhook", meta_data='{"entry": 5}'),
		}
		for label, log in ignored.items():
			with self.subTest(label):
				sync_message_echoes(log)
				self.frappe.get_doc.assert_not_called()

	def test_a_failed_save_is_rolled_back_and_logged_and_does_not_break_the_webhook(self):
		self.frappe.get_doc.side_effect = RuntimeError("db down")

		sync_message_echoes(make_log([text_echo()]))  # must not raise

		self.frappe.db.rollback.assert_called_once_with(save_point="whatsapp_echo")
		self.frappe.log_error.assert_called_once()

	def test_echo_with_context_id_sets_is_reply_and_reply_to_message_id(self):
		echo = {**text_echo("wamid.REPLY", "Got it"), "context": {"id": "wamid.ORIG"}}

		sync_message_echoes(make_log([echo]))

		saved = self.saved_values()[0]
		self.assertEqual(saved["is_reply"], 1)
		self.assertEqual(saved["reply_to_message_id"], "wamid.ORIG")

	def test_contacts_echo_is_saved_as_text(self):
		echo = {
			"to": CUSTOMER,
			"id": "wamid.CONTACTS",
			"type": "contacts",
			"contacts": [
				{
					"name": {"formatted_name": "Echo Contact"},
					"phones": [{"phone": "+15550009999"}],
				}
			],
		}

		sync_message_echoes(make_log([echo]))

		saved = self.saved_values()[0]
		self.assertEqual(saved["content_type"], "text")
		self.assertIn("Echo Contact", saved["message"])
		self.assertIn("+15550009999", saved["message"])

	@patch("whatsapp_standalone.echoes.requests.get")
	def test_media_echoes_download_file_and_never_send_to_meta(self, mock_get):
		account_doc = MagicMock(url="https://graph.facebook.com", version="v21.0")
		account_doc.get_password.return_value = "secret-token"
		msg_docs = []

		def get_doc_side_effect(arg, name=None):
			if arg == "WhatsApp Account":
				return account_doc
			doc = MagicMock()
			if isinstance(arg, dict) and arg.get("doctype") == "File":
				doc.file_url = f"/files/{arg['file_name']}"
				doc.save.return_value = doc
			else:
				doc.name = f"MSG-{len(msg_docs) + 1}"
				doc.values = arg
				msg_docs.append(doc)
			return doc

		self.frappe.get_doc.side_effect = get_doc_side_effect
		self.frappe.generate_hash.return_value = "abc123"

		for media_type, mime in (
			("image", "image/jpeg"),
			("video", "video/mp4"),
			("audio", "audio/ogg"),
			("document", "application/pdf"),
		):
			with self.subTest(media_type=media_type):
				mock_get.reset_mock()
				meta_resp = MagicMock(status_code=200)
				meta_resp.json.return_value = {"url": "https://cdn.example/media", "mime_type": mime}
				bin_resp = MagicMock(status_code=200, content=b"binary-bytes")
				mock_get.side_effect = [meta_resp, bin_resp]

				echo = {
					"to": CUSTOMER,
					"id": f"wamid.{media_type}",
					"type": media_type,
					media_type: {"id": f"media-{media_type}", "caption": f"Cap {media_type}"},
				}
				sync_message_echoes(make_log([echo]))

				doc = msg_docs[-1]
				self.assertEqual(doc.values["content_type"], media_type)
				self.assertNotIsInstance(doc.send_outgoing, MagicMock)
				self.assertTrue(doc.attach.startswith("/files/"))

	@patch("whatsapp_standalone.echoes.requests.get")
	def test_echo_file_is_private(self, mock_get):
		meta_resp = MagicMock(status_code=200)
		meta_resp.json.return_value = {"url": "https://cdn.example/media", "mime_type": "application/pdf"}
		mock_get.side_effect = [meta_resp, MagicMock(status_code=200, content=b"pdf")]
		files = []

		def get_doc_side_effect(arg, name=None):
			if isinstance(arg, dict) and arg["doctype"] == "File":
				files.append(arg)
			return MagicMock()

		self.frappe.get_doc.side_effect = get_doc_side_effect
		echo = {"to": CUSTOMER, "id": "wamid.D", "type": "document", "document": {"id": "media-d"}}
		sync_message_echoes(make_log([echo]))

		self.assertEqual([file["is_private"] for file in files], [1])

	@patch("whatsapp_standalone.echoes.requests.get")
	def test_sticker_echo_is_saved_as_an_image_with_its_file(self, mock_get):
		account_doc = MagicMock(url="https://graph.facebook.com", version="v21.0")
		account_doc.get_password.return_value = "secret-token"
		saved, file_names = [], []

		def get_doc_side_effect(arg, name=None):
			if arg == "WhatsApp Account":
				return account_doc
			doc = MagicMock()
			if isinstance(arg, dict) and arg.get("doctype") == "File":
				file_names.append(arg["file_name"])
				doc.file_url = f"/files/{arg['file_name']}"
				doc.save.return_value = doc
			else:
				doc.values = arg
				saved.append(doc)
			return doc

		self.frappe.get_doc.side_effect = get_doc_side_effect
		self.frappe.generate_hash.return_value = "st123"
		meta_resp = MagicMock(status_code=200)
		meta_resp.json.return_value = {"url": "https://cdn.example/media", "mime_type": "image/webp"}
		mock_get.side_effect = [meta_resp, MagicMock(status_code=200, content=b"webp")]

		echo = {"to": CUSTOMER, "id": "wamid.ST", "type": "sticker", "sticker": {"id": "media-st"}}
		sync_message_echoes(make_log([echo]))

		self.assertEqual(saved[0].values["content_type"], "image")
		self.assertEqual(saved[0].values["message"], "")
		self.assertEqual(file_names, ["st123.webp"])
		self.assertEqual(saved[0].attach, "/files/st123.webp")

	def test_location_echo_is_saved_as_text_with_a_map_link(self):
		location = {
			"latitude": -33.5,
			"longitude": 151.25,
			"name": "Office - Annex",
			"address": "Test Street",
		}
		sync_message_echoes(
			make_log([{"to": CUSTOMER, "id": "wamid.LOC", "type": "location", "location": location}])
		)

		saved = self.saved_values()[0]
		self.assertEqual(saved["content_type"], "text")
		self.assertEqual(saved["message"], f"Office \u2013 Annex\nTest Street\n{MAPS_BASE_URL}-33.5,151.25")

	def test_location_echo_without_details_still_saves(self):
		sync_message_echoes(make_log([{"to": CUSTOMER, "id": "wamid.LOC0", "type": "location"}]))

		self.assertEqual(self.saved_values()[0]["message"], "Shared location")

	@patch("whatsapp_standalone.echoes.requests.get")
	def test_media_echo_strips_mime_parameters_for_extension(self, mock_get):
		account_doc = MagicMock(url="https://graph.facebook.com", version="v21.0")
		account_doc.get_password.return_value = "secret-token"
		file_names = []

		def get_doc_side_effect(arg, name=None):
			if arg == "WhatsApp Account":
				return account_doc
			doc = MagicMock()
			if isinstance(arg, dict) and arg.get("doctype") == "File":
				file_names.append(arg["file_name"])
				doc.file_url = f"/files/{arg['file_name']}"
				doc.save.return_value = doc
			else:
				doc.name = "MSG-AUDIO"
			return doc

		self.frappe.get_doc.side_effect = get_doc_side_effect
		self.frappe.generate_hash.return_value = "voice123"
		meta_resp = MagicMock(status_code=200)
		meta_resp.json.return_value = {
			"url": "https://cdn.example/media",
			"mime_type": "audio/ogg; codecs=opus",
		}
		bin_resp = MagicMock(status_code=200, content=b"ogg-bytes")
		mock_get.side_effect = [meta_resp, bin_resp]

		echo = {"to": CUSTOMER, "id": "wamid.VOICE", "type": "audio", "audio": {"id": "media-voice"}}
		sync_message_echoes(make_log([echo]))

		self.assertEqual(file_names, ["voice123.ogg"])

	@patch("whatsapp_standalone.echoes.requests.get")
	def test_failed_media_download_still_saves_row_with_type(self, mock_get):
		account_doc = MagicMock(url="https://graph.facebook.com", version="v21.0")
		account_doc.get_password.return_value = "secret-token"
		msg_docs = []

		def get_doc_side_effect(arg, name=None):
			if arg == "WhatsApp Account":
				return account_doc
			doc = MagicMock()
			doc.name = "MSG-FAIL-DL"
			doc.values = arg
			msg_docs.append(doc)
			return doc

		self.frappe.get_doc.side_effect = get_doc_side_effect
		mock_get.side_effect = RuntimeError("network error")

		echo = {
			"to": CUSTOMER,
			"id": "wamid.IMGFAIL",
			"type": "image",
			"image": {"id": "media-1"},
		}
		sync_message_echoes(make_log([echo]))

		self.assertEqual(len(msg_docs), 1)
		self.assertEqual(msg_docs[0].values["content_type"], "image")
		msg_docs[0].insert.assert_called_once_with(ignore_permissions=True)
		self.frappe.log_error.assert_called_once()

	def test_invalid_or_out_of_range_timestamp_still_saves_echo(self):
		for bad_ts in ("not-a-number", "99999999999999999"):
			with self.subTest(timestamp=bad_ts):
				self.frappe.reset_mock()
				self.frappe.db.exists.return_value = None
				self.frappe.db.get_value.return_value = None
				msg_doc = MagicMock()
				self.frappe.get_doc.side_effect = lambda values: msg_doc
				echo = {
					"to": CUSTOMER,
					"id": f"wamid.BADTS.{bad_ts}",
					"type": "text",
					"timestamp": bad_ts,
					"text": {"body": "Still saved"},
				}

				sync_message_echoes(make_log([echo]))

				msg_doc.insert.assert_called_once_with(ignore_permissions=True)
				msg_doc.db_set.assert_not_called()
				self.frappe.db.rollback.assert_not_called()
				self.frappe.log_error.assert_not_called()

	def test_change_with_null_value_does_not_raise(self):
		payload = json.dumps(
			{
				"entry": [
					{
						"changes": [
							{"field": "smb_message_echoes", "value": None},
						]
					}
				]
			}
		)
		doc = types.SimpleNamespace(template="Webhook", meta_data=payload)

		sync_message_echoes(doc)

		self.frappe.get_doc.assert_not_called()
		self.frappe.log_error.assert_not_called()


if __name__ == "__main__":
	unittest.main()
