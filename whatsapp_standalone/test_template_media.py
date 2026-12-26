"""Tests for auto-populating template header media on outgoing WhatsApp messages."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
import requests
from frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_message import whatsapp_message

from whatsapp_standalone import template_media
from whatsapp_standalone.template_media import (
	WhatsAppMessageTemplateMediaMixin,
	_resolve_document_filename,
	populate_template_media,
)
from whatsapp_standalone.test_chat_view import FakeTables, at, fake_throw


class FakeMessage:
	"""Stand-in `WhatsApp Message` supporting attribute and `.get()` access."""

	def __init__(self, **values):
		self.__dict__.update(values)

	def get(self, key, default=None):
		return self.__dict__.get(key, default)


class TestPopulateTemplateMedia(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.template_media.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)

	def test_populates_document_sample_with_encoded_spaces(self):
		self.frappe.db.get_value.return_value = {
			"header_type": "DOCUMENT",
			"sample": "/files/Walue AI Company Profile.pdf",
		}
		doc = FakeMessage(
			type="Outgoing",
			use_template=1,
			template="about_walue-",
			attach=None,
			content_type=None,
		)

		populate_template_media(doc)

		self.assertEqual(doc.attach, "/files/Walue%20AI%20Company%20Profile.pdf")
		self.assertEqual(doc.content_type, "document")

	def test_populates_image_and_video_headers(self):
		for header_type, expected_ct in (("IMAGE", "image"), ("VIDEO", "video")):
			with self.subTest(header_type=header_type):
				self.frappe.db.get_value.return_value = {
					"header_type": header_type,
					"sample": "/files/promo.png",
				}
				doc = FakeMessage(
					type="Outgoing",
					use_template=1,
					template="promo-en",
					attach="",
					content_type="",
				)

				populate_template_media(doc)

				self.assertEqual(doc.attach, "/files/promo.png")
				self.assertEqual(doc.content_type, expected_ct)

	def test_encodes_http_url_path_without_touching_scheme(self):
		self.frappe.db.get_value.return_value = {
			"header_type": "DOCUMENT",
			"sample": "https://walue.ai/files/Company Profile.pdf",
		}
		doc = FakeMessage(type="Outgoing", use_template=1, template="about_walue-", attach=None)

		populate_template_media(doc)

		self.assertEqual(doc.attach, "https://walue.ai/files/Company%20Profile.pdf")

	def test_preserves_existing_attach_and_content_type(self):
		doc = FakeMessage(
			type="Outgoing",
			use_template=1,
			template="about_walue-",
			attach="/files/custom.pdf",
			content_type="document",
		)

		populate_template_media(doc)

		self.frappe.db.get_value.assert_not_called()
		self.assertEqual(doc.attach, "/files/custom.pdf")

	def test_preserves_existing_content_type_when_populating_attach(self):
		self.frappe.db.get_value.return_value = {
			"header_type": "DOCUMENT",
			"sample": "/files/brochure.pdf",
		}
		doc = FakeMessage(
			type="Outgoing",
			use_template=1,
			template="about_walue-",
			attach=None,
			content_type="document",
		)

		populate_template_media(doc)

		self.assertEqual(doc.attach, "/files/brochure.pdf")
		self.assertEqual(doc.content_type, "document")

	def test_ignores_incoming_and_non_template_messages(self):
		for doc in (
			FakeMessage(type="Incoming", use_template=1, template="about_walue-", attach=None),
			FakeMessage(type="Outgoing", use_template=1, template=None, attach=None),
			FakeMessage(type="Outgoing", use_template=0, template=None, attach=None),
		):
			populate_template_media(doc)
			self.assertIsNone(doc.attach)
		self.frappe.db.get_value.assert_not_called()

	def test_populates_when_template_set_without_use_template(self):
		self.frappe.db.get_value.return_value = {
			"header_type": "IMAGE",
			"sample": "/files/promo.png",
		}
		doc = FakeMessage(
			type="Outgoing", use_template=0, template="promo-en", attach=None, content_type=None
		)

		populate_template_media(doc)

		self.assertEqual(doc.attach, "/files/promo.png")
		self.assertEqual(doc.content_type, "image")

	def test_skips_when_message_id_already_set(self):
		doc = FakeMessage(
			type="Outgoing",
			use_template=1,
			template="about_walue-",
			message_id="wamid.sent",
			attach=None,
			content_type=None,
		)

		populate_template_media(doc)

		self.frappe.db.get_value.assert_not_called()
		self.assertIsNone(doc.attach)

	def test_ignores_non_media_or_missing_sample_templates(self):
		for template_row in (
			None,
			{"header_type": "TEXT", "sample": "Hello"},
			{"header_type": "DOCUMENT", "sample": None},
		):
			self.frappe.db.get_value.return_value = template_row
			doc = FakeMessage(type="Outgoing", use_template=1, template="t1", attach=None)

			populate_template_media(doc)

			self.assertIsNone(doc.attach)

	def test_mixin_populates_attach_before_base_before_insert_runs(self):
		seen_in_base = {}

		class FakeBaseMessage:
			def __init__(self, **values):
				self.__dict__.update(values)

			def get(self, key, default=None):
				return self.__dict__.get(key, default)

			def before_insert(self):
				seen_in_base["attach"] = self.attach
				seen_in_base["content_type"] = self.content_type

		class ExtendedMessage(WhatsAppMessageTemplateMediaMixin, FakeBaseMessage):
			pass

		self.frappe.db.get_value.return_value = {
			"header_type": "DOCUMENT",
			"sample": "/files/Walue AI Company Profile.pdf",
		}
		doc = ExtendedMessage(
			type="Outgoing",
			use_template=1,
			template="about_walue-",
			attach=None,
			content_type=None,
		)

		doc.before_insert()

		self.assertEqual(seen_in_base["attach"], "/files/Walue%20AI%20Company%20Profile.pdf")
		self.assertEqual(seen_in_base["content_type"], "document")

	def test_notify_sets_document_filename_from_file_doc_or_decoded_basename(self):
		sent_payloads = []

		class FakeBaseMessage:
			def __init__(self, **values):
				self.__dict__.update(values)

			def get(self, key, default=None):
				return self.__dict__.get(key, default)

			def notify(self, data):
				sent_payloads.append(data)

		class ExtendedMessage(WhatsAppMessageTemplateMediaMixin, FakeBaseMessage):
			pass

		def get_value_with_file(doctype, filters, fieldname=None, as_dict=False, order_by=None):
			if doctype == "WhatsApp Templates":
				return "DOCUMENT"
			if doctype == "File":
				return "Company Profile 2026.pdf"
			return None

		self.frappe.db.get_value.side_effect = get_value_with_file
		doc = ExtendedMessage(
			type="Outgoing",
			use_template=1,
			template="about_tpl",
			attach="/files/Company%20Profile%202026.pdf",
		)
		payload = {
			"type": "template",
			"template": {
				"components": [
					{
						"type": "header",
						"parameters": [
							{
								"type": "document",
								"document": {
									"link": "https://example.com/files/Company%20Profile%202026.pdf",
									"filename": "document.pdf",
								},
							}
						],
					}
				]
			},
		}

		doc.notify(payload)

		filename = sent_payloads[0]["template"]["components"][0]["parameters"][0]["document"]["filename"]
		self.assertEqual(filename, "Company Profile 2026.pdf")

		# Fallback to decoded basename when no File record exists
		def get_value_no_file(doctype, filters, fieldname=None, as_dict=False, order_by=None):
			if doctype == "WhatsApp Templates":
				return "DOCUMENT"
			return None

		self.frappe.db.get_value.side_effect = get_value_no_file
		payload["template"]["components"][0]["parameters"][0]["document"]["filename"] = "document.pdf"
		doc.notify(payload)
		filename_fallback = sent_payloads[1]["template"]["components"][0]["parameters"][0]["document"][
			"filename"
		]
		self.assertEqual(filename_fallback, "Company Profile 2026.pdf")

	def test_document_is_named_after_the_oldest_file_with_its_address(self):
		# Frappe keeps equal content once. A customer who sends the PDF back adds a second name for it.
		url = "/files/Company Profile.pdf"
		tables = FakeTables(
			{
				"File": [
					{"file_url": url, "file_name": "b5b5624113.pdf", "creation": at(2)},
					{"file_url": url, "file_name": "Company Profile.pdf", "creation": at(1)},
				]
			}
		)
		self.frappe.db.get_value.side_effect = tables.get_value

		self.assertEqual(
			_resolve_document_filename("/files/Company%20Profile.pdf", None), "Company Profile.pdf"
		)

	def test_notify_adds_video_header_when_upstream_omits_it(self):
		sent_payloads = []

		class FakeBaseMessage:
			def __init__(self, **values):
				self.__dict__.update(values)

			def get(self, key, default=None):
				return self.__dict__.get(key, default)

			def notify(self, data):
				sent_payloads.append(data)

		class ExtendedMessage(WhatsAppMessageTemplateMediaMixin, FakeBaseMessage):
			pass

		self.frappe.db.get_value.return_value = "VIDEO"
		self.frappe.utils.get_url.return_value = "https://example.com"
		doc = ExtendedMessage(
			type="Outgoing",
			use_template=1,
			template="video_tpl",
			attach="/files/intro%20clip.mp4",
		)
		payload = {
			"type": "template",
			"template": {"components": [{"type": "body", "parameters": []}]},
		}

		doc.notify(payload)

		components = sent_payloads[0]["template"]["components"]
		header = next((c for c in components if c.get("type") == "header"), None)
		self.assertIsNotNone(header)
		self.assertEqual(
			header["parameters"],
			[{"type": "video", "video": {"link": "https://example.com/files/intro%20clip.mp4"}}],
		)


class _RealMessage(WhatsAppMessageTemplateMediaMixin, whatsapp_message.WhatsAppMessage):
	"""The message of `frappe_whatsapp` with our mixin, without its DocType."""

	def __init__(self):
		self.whatsapp_account = "Main"


class TestSendWithoutAnAnswer(unittest.TestCase):
	"""`frappe_whatsapp` reads the reason of a failed send from the answer of Meta, also when there is none."""

	NO_ANSWER = "WhatsApp did not answer. Try again later."

	def setUp(self):
		self.frappe = MagicMock()
		self.frappe.throw.side_effect = fake_throw
		self.frappe.flags.integration_request = None
		self.message = _RealMessage()
		for module in (template_media, whatsapp_message):
			patcher = patch.object(module, "frappe", self.frappe)
			patcher.start()
			self.addCleanup(patcher.stop)

	def send(self, error=None, answer=None):
		"""Send a text. Like Frappe, keep the `answer` of Meta in the flags before `error` is raised."""

		def post(*args, **kwargs):
			if answer:
				self.frappe.flags.integration_request = answer
			if error:
				raise error
			return answer.json()

		with patch.object(whatsapp_message, "make_post_request", post):
			self.message.notify({"type": "text", "text": {"body": "Hello"}})

	def test_the_user_gets_a_readable_reason(self):
		html = MagicMock()
		html.json.side_effect = requests.JSONDecodeError("Expecting value", "<html>", 0)
		cases = {
			"no connection": {"error": requests.ConnectionError("Connection refused")},
			"timeout": {"error": requests.Timeout("Read timed out")},
			"page of a proxy": {"error": requests.HTTPError("502 Bad Gateway"), "answer": html},
		}
		for label, values in cases.items():
			with self.subTest(label):
				self.frappe.log_error.reset_mock()
				self.frappe.flags.integration_request = None
				with self.assertRaises(frappe.ValidationError) as raised:
					self.send(**values)
				self.assertEqual(str(raised.exception), self.NO_ANSWER)
				self.frappe.log_error.assert_called_once_with(
					title="WhatsApp send failed", message=self.frappe.get_traceback()
				)

	def test_the_answer_to_an_earlier_message_is_not_the_reason(self):
		"""One job can send many messages. All of them use the same flags."""
		self.frappe.flags.integration_request = SimpleNamespace(
			json=lambda: {"messages": [{"id": "wamid.1"}]}
		)

		with self.assertRaises(frappe.ValidationError) as raised:
			self.send(error=requests.ConnectionError("Connection refused"))
		self.assertEqual(str(raised.exception), self.NO_ANSWER)

	def test_the_reason_of_meta_stays(self):
		refusal = {"error": {"message": "(#131047) Re-engagement message", "code": 131047}}

		with self.assertRaises(frappe.ValidationError) as raised:
			self.send(requests.HTTPError("400 Bad Request"), SimpleNamespace(json=lambda: refusal))
		self.assertEqual(str(raised.exception), "(#131047) Re-engagement message")
		self.frappe.log_error.assert_not_called()

	def test_message_that_meta_takes(self):
		self.send(answer=SimpleNamespace(json=lambda: {"messages": [{"id": "wamid.2"}]}))

		self.assertEqual(self.message.message_id, "wamid.2")
		self.frappe.throw.assert_not_called()
