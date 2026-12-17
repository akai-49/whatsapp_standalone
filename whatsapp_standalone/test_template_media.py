"""Tests for auto-populating template header media on outgoing WhatsApp messages."""

import json
import unittest
from unittest.mock import patch

from whatsapp_standalone.template_media import (
	WhatsAppMessageTemplateMediaMixin,
	populate_template_media,
)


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
		archive_patcher = patch("whatsapp_standalone.template_archive.frappe", new=self.frappe)
		archive_patcher.start()
		self.addCleanup(archive_patcher.stop)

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
		doc = FakeMessage(type="Outgoing", use_template=0, template="promo-en", attach=None, content_type=None)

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

		def get_value_with_file(doctype, filters, fieldname=None, as_dict=False):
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
		def get_value_no_file(doctype, filters, fieldname=None, as_dict=False):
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

	def test_apply_header_media_fixes_resolves_archived_template_header_type(self):
		from whatsapp_standalone.template_media import _apply_header_media_fixes

		def get_value_archived(doctype, filters, fieldname=None, as_dict=False):
			if doctype == "WhatsApp Template Archive" and filters == "ARCH-DOC":
				return json.dumps({"header_type": "DOCUMENT"})
			if doctype == "File":
				return "Brochure 2026.pdf"
			return None

		self.frappe.db.get_value.side_effect = get_value_archived
		doc = FakeMessage(
			type="Outgoing",
			use_template=1,
			template=None,
			template_archive="ARCH-DOC",
			attach="/files/Brochure%202026.pdf",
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
								"document": {"link": "https://example.com/files/Brochure.pdf", "filename": "doc.pdf"},
							}
						],
					}
				]
			},
		}

		_apply_header_media_fixes(doc, payload)

		filename = payload["template"]["components"][0]["parameters"][0]["document"]["filename"]
		self.assertEqual(filename, "Brochure 2026.pdf")

	def test_apply_header_media_fixes_with_neither_template_nor_archive_does_not_raise(self):
		from whatsapp_standalone.template_media import _apply_header_media_fixes

		doc = FakeMessage(type="Outgoing", template=None, template_archive=None)
		payload = {"type": "template", "template": {"components": []}}

		_apply_header_media_fixes(doc, payload)

		self.frappe.db.get_value.assert_not_called()
