"""Tests for the files of WhatsApp messages. No site or database is used."""

import types
import unittest
from unittest.mock import MagicMock, create_autospec, patch

import frappe
import frappe.permissions
import requests
from frappe.core.doctype.file.file import File

from whatsapp_standalone import hooks
from whatsapp_standalone.echoes import REQUEST_TIMEOUT_SECONDS
from whatsapp_standalone.media_files import (
	WhatsAppMediaFileMixin,
	get_readable_file,
	send_private_media_by_id,
)
from whatsapp_standalone.template_media import WhatsAppMessageTemplateMediaMixin
from whatsapp_standalone.test_chat_view import SALES_USER, FakeTables, at, fake_throw


class _BaseFile:
	"""Stand-in for Frappe's `File`: records the name and the folder that would be used on disk."""

	def __init__(self, file_name, attached_to_doctype="WhatsApp Message", **values):
		self.file_name = file_name
		self.attached_to_doctype = attached_to_doctype
		self.attached_to_name = "MSG-1"
		self.content = b""
		self.file_url = None
		self.is_private = 0
		self.is_open_for_frappe = False
		self.__dict__.update(values)
		self.name_at_save = "not saved"
		self.private_at_save = "not saved"

	def before_insert(self):
		self.name_at_save = self.file_name
		self.private_at_save = self.is_private

	def is_downloadable(self):
		return self.is_open_for_frappe


class _File(WhatsAppMediaFileMixin, _BaseFile):
	pass


def saved_name(*args, **kwargs):
	file = _File(*args, **kwargs)
	file.before_insert()
	return file.name_at_save


class TestWhatsAppMediaFileName(unittest.TestCase):
	def test_codec_parameter_is_removed_before_the_file_is_written(self):
		cases = {
			"abc123.ogg; codecs=opus": "abc123.ogg",
			"abc123.ogg;codecs=opus": "abc123.ogg",
			"abc123.mp4; codecs=avc1.4d401e,mp4a.40.2": "abc123.mp4",
			'abc123.ogg; codecs="opus"': "abc123.ogg",
		}
		for given, expected in cases.items():
			with self.subTest(given=given):
				self.assertEqual(saved_name(given), expected)

	def test_names_that_only_contain_a_semicolon_are_kept(self):
		for name in (
			"Report; final.pdf",
			"notes.v2; draft",
			"codecs=opus.pdf",
			"a; codecs=opus",
			"plain.ogg",
			"ABC_Company - v1. Profile.pdf",
			"x.ogg; codecs=../../etc",
			"",
			None,
		):
			with self.subTest(name=name):
				self.assertEqual(saved_name(name), name)

	def test_files_of_other_records_are_not_renamed(self):
		for doctype in ("CRM Lead", None):
			with self.subTest(doctype=doctype):
				name = "abc123.ogg; codecs=opus"
				self.assertEqual(saved_name(name, attached_to_doctype=doctype), name)

	def test_the_mixin_is_registered_on_frappe_file(self):
		self.assertIn(
			"whatsapp_standalone.media_files.WhatsAppMediaFileMixin",
			hooks.extend_doctype_class["File"],
		)
		for method in ("before_insert", "is_downloadable"):
			self.assertTrue(callable(getattr(File, method, None)), method)


class FileTestCase(unittest.TestCase):
	"""Runs `media_files` on in-memory tables, for a user who may read the files in `readable`."""

	def setUp(self):
		patcher = patch("whatsapp_standalone.media_files.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)
		self.frappe.DoesNotExistError = frappe.DoesNotExistError
		self.frappe.throw.side_effect = fake_throw

		self.tables = FakeTables()
		self.frappe.get_all.side_effect = self.tables.get_all
		self.frappe.db.get_value.side_effect = self.tables.get_value
		self.readable = set()
		self.frappe.has_permission.side_effect = lambda doctype, ptype, name: (
			(doctype, ptype) == ("File", "read") and name in self.readable
		)


class TestReceivedFilesArePrivate(FileTestCase):
	def is_private_at_save(self, **values):
		"""Save a file for the message `MSG-1` and return the setting that Frappe writes it with."""
		self.tables["WhatsApp Message"] = [{"name": "MSG-1", "type": values.pop("message_type", "Incoming")}]
		file = _File("photo.jpg", **{"content": b"jpeg", **values})
		file.before_insert()
		return file.private_at_save

	def test_received_file_is_private(self):
		self.assertEqual(self.is_private_at_save(), 1)

	def test_other_files_keep_their_setting(self):
		cases = {
			"header file that the user attaches to a template": {"message_type": "Outgoing"},
			"file of another record": {"attached_to_doctype": "CRM Lead"},
			"file of no record": {"attached_to_doctype": None, "attached_to_name": None},
			"message that is not saved yet": {"attached_to_name": "new-whatsapp-message-1"},
			"link to a public file": {"content": b"", "file_url": "/files/photo.jpg"},
			"public file with its content": {"file_url": "/files/photo.jpg"},
			"no content": {"content": b""},
		}
		for label, values in cases.items():
			with self.subTest(label):
				self.assertEqual(self.is_private_at_save(**values), 0)
				self.assertEqual(self.is_private_at_save(is_private=1, **values), 1)


class TestWhoMayOpenAFile(FileTestCase):
	"""Runs for a sales user without a read right on `WhatsApp Message`, as on a new CRM 16.10 site."""

	def setUp(self):
		super().setUp()
		patcher = patch("whatsapp_standalone.chat_view.frappe", new=self.frappe)
		patcher.start()
		self.addCleanup(patcher.stop)

		records = {
			"MSG-1": ("CRM Lead", "LEAD-1"),
			"MSG-DEAL": ("CRM Deal", "DEAL-1"),
			"MSG-COLLEAGUE": ("CRM Lead", "LEAD-COLLEAGUE"),
			"MSG-LEAD-DELETED": ("CRM Lead", "LEAD-DELETED"),
			"MSG-INVOICE": ("Sales Invoice", "INV-1"),
			"MSG-NO-NAME": ("CRM Lead", None),
			"MSG-NO-RECORD": (None, None),
		}
		self.tables["WhatsApp Message"] = [
			{"name": name, "reference_doctype": doctype, "reference_name": record}
			for name, (doctype, record) in records.items()
		]
		self.frappe.db.exists.side_effect = lambda doctype, name: name != "LEAD-DELETED"
		self.frappe.permissions.has_permission = create_autospec(
			frappe.permissions.has_permission,
			side_effect=lambda doctype, ptype, doc, **kwargs: ptype == "read" and doc != "LEAD-COLLEAGUE",
		)

	def test_a_reader_of_the_lead_or_deal_opens_the_file(self):
		for message in ("MSG-1", "MSG-DEAL"):
			with self.subTest(message):
				self.assertIs(_File("photo.jpg", attached_to_name=message).is_downloadable(), True)

	def test_a_file_stays_closed_without_a_lead_that_the_user_may_read(self):
		for message in (
			"MSG-COLLEAGUE",
			"MSG-LEAD-DELETED",
			"MSG-INVOICE",
			"MSG-NO-NAME",
			"MSG-NO-RECORD",
			"MSG-DELETED",
			None,
		):
			with self.subTest(message=message):
				self.assertIs(_File("photo.jpg", attached_to_name=message).is_downloadable(), False)

	def test_only_the_files_of_messages_open_this_way(self):
		for doctype in ("Communication", "CRM Lead", None):
			with self.subTest(doctype=doctype):
				self.assertIs(_File("photo.jpg", attached_to_doctype=doctype).is_downloadable(), False)

	def test_a_file_that_frappe_opens_stays_open(self):
		for message in ("MSG-1", "MSG-COLLEAGUE", None):
			with self.subTest(message=message):
				file = _File("photo.jpg", attached_to_name=message, is_open_for_frappe=True)
				self.assertIs(file.is_downloadable(), True)


class _BaseMessage:
	"""Stand-in for the `WhatsApp Message` of `frappe_whatsapp`: records what goes to Meta."""

	whatsapp_account = "Main"

	def __init__(self, attach):
		self.attach = attach
		self.sent = []

	def get(self, fieldname):
		return getattr(self, fieldname, None)

	def notify(self, data):
		self.sent.append(data)


class _Message(WhatsAppMessageTemplateMediaMixin, _BaseMessage):
	pass


class TestSendPrivateMediaById(FileTestCase):
	PDF_URL = "/private/files/Offer.pdf"
	S3_URL = "/api/method/frappe_s3_attachment.controller.generate_file?key=2026/12/AB_a.pdf&file_name=a.pdf"

	def setUp(self):
		super().setUp()
		patcher = patch("whatsapp_standalone.media_files.requests.post")
		self.post = patcher.start()
		self.addCleanup(patcher.stop)
		self.answer(200, {"id": "MEDIA-1"})
		patcher = patch("whatsapp_standalone.template_media.frappe", self.frappe)
		patcher.start()
		self.addCleanup(patcher.stop)

		self.tables["File"] = [
			{"name": "PDF", "file_url": self.PDF_URL, "creation": at(0), "file_name": "Offer.pdf"},
			{"name": "S3", "file_url": self.S3_URL, "creation": at(0), "file_name": "a.pdf"},
			{"name": "JPG", "file_url": "/private/files/a.jpg", "creation": at(0), "file_name": "a.jpg"},
			{"name": "ODD", "file_url": "/private/files/a.xyz9", "creation": at(0), "file_name": "a.xyz9"},
		]
		self.readable = {"PDF", "S3", "JPG", "ODD"}
		self.frappe.get_doc.side_effect = self.fake_get_doc

	def fake_get_doc(self, doctype, name):
		if doctype == "WhatsApp Account":
			account = MagicMock(url="https://graph.example", version="v24.0", phone_id="PHONE-1")
			account.get_password.side_effect = {"token": "secret-token"}.get
			return account
		(row,) = (row for row in self.tables[doctype] if row["name"] == name)
		# Without `encodings=[]` Frappe returns a text file as `str`.
		return types.SimpleNamespace(
			**row, get_content=lambda encodings=None: b"bytes of " + name.encode() if encodings == [] else ""
		)

	def answer(self, status, body):
		"""Let Meta answer the next upload like this. An exception as `body` means no JSON."""
		response = MagicMock(status_code=status)
		response.json.side_effect = [body] if isinstance(body, dict) else body
		self.post.side_effect = None
		self.post.return_value = response

	def send(self, kind, attach, caption=""):
		"""Send a file as `frappe_whatsapp` does, and return the part of the message about the file."""
		message = _Message(attach)
		message.notify({"type": kind, kind: {"link": f"https://site{attach}", "caption": caption}})
		(data,) = message.sent
		return data[kind]

	def test_private_document_goes_by_id(self):
		self.assertEqual(self.send("document", self.PDF_URL), {"id": "MEDIA-1", "filename": "Offer.pdf"})

		self.post.assert_called_once_with(
			"https://graph.example/v24.0/PHONE-1/media",
			headers={"Authorization": "Bearer secret-token"},
			data={"messaging_product": "whatsapp", "type": "application/pdf"},
			files={"file": ("Offer.pdf", b"bytes of PDF", "application/pdf")},
			timeout=REQUEST_TIMEOUT_SECONDS,
		)

	def test_private_image_keeps_its_caption(self):
		self.assertEqual(self.send("image", "/private/files/a.jpg", "Hi"), {"id": "MEDIA-1", "caption": "Hi"})
		self.assertEqual(self.post.call_args.kwargs["data"]["type"], "image/jpeg")

		self.answer(200, {"id": "MEDIA-2"})
		self.assertEqual(self.send("image", "/private/files/a.jpg"), {"id": "MEDIA-2"})

	def test_private_audio_has_no_caption(self):
		message = _Message("/private/files/a.xyz9")
		message.notify({"type": "audio", "audio": {"link": "https://site/private/files/a.xyz9"}})

		self.assertEqual(message.sent, [{"type": "audio", "audio": {"id": "MEDIA-1"}}])
		self.assertEqual(self.post.call_args.kwargs["data"]["type"], "application/octet-stream")

	def test_file_in_s3(self):
		self.assertEqual(
			self.send("document", self.S3_URL, "Offer"),
			{"id": "MEDIA-1", "filename": "a.pdf", "caption": "Offer"},
		)
		self.assertEqual(self.post.call_args.kwargs["files"]["file"][1], b"bytes of S3")

	def test_public_files_and_templates_stay_links(self):
		link = {"link": "https://site/x", "caption": ""}
		cases = (
			("/files/a.pdf", {"type": "document", "document": link}),
			("https://cdn.example/a.jpg", {"type": "image", "image": link}),
			("http://cdn.example/a.jpg", {"type": "image", "image": link}),
			(None, {"type": "image", "image": link}),
			(self.PDF_URL, {"type": "template", "template": {"name": "welcome"}}),
			(self.PDF_URL, {"type": "text", "text": {"body": "Hello"}}),
			(None, {"type": "reaction", "reaction": {"message_id": "wamid.1", "emoji": "👍"}}),
		)
		for attach, data in cases:
			with self.subTest(attach=attach, type=data["type"]):
				before = repr(data)
				send_private_media_by_id(_Message(attach), data)
				self.assertEqual(repr(data), before)
		self.post.assert_not_called()

	def test_file_of_another_user(self):
		self.readable = set()
		message = _Message(self.PDF_URL)

		with self.assertRaises(frappe.DoesNotExistError) as raised:
			message.notify({"type": "document", "document": {"link": "x"}})

		self.assertEqual(str(raised.exception), f"No File found for attachment '{self.PDF_URL}'.")
		self.post.assert_not_called()
		self.assertEqual(message.sent, [])

	def test_meta_refuses_the_file(self):
		no_json = ValueError("Expecting value")
		cases = (
			(
				400,
				{"error": {"message": "(#100) Param file is too big", "code": 100}},
				"(#100) Param file is too big",
			),
			(500, {"error": {}}, "WhatsApp did not take the file (HTTP 500)."),
			(200, {}, "WhatsApp did not take the file (HTTP 200)."),
			(502, no_json, "WhatsApp did not take the file (HTTP 502)."),
		)
		for status, body, text in cases:
			with self.subTest(status=status, body=body):
				self.answer(status, body)
				message = _Message(self.PDF_URL)
				with self.assertRaises(frappe.ValidationError) as raised:
					message.notify({"type": "document", "document": {"link": "x"}})
				self.assertEqual(str(raised.exception), text)
				self.assertEqual(message.sent, [])

	def test_no_answer_from_meta(self):
		"""The text of the error has the address of the account, which tells the user nothing."""
		self.post.side_effect = requests.Timeout("graph.example/v24.0/PHONE-1/media: Read timed out")
		message = _Message(self.PDF_URL)

		with self.assertRaises(frappe.ValidationError) as raised:
			message.notify({"type": "document", "document": {"link": "x"}})
		self.assertEqual(str(raised.exception), "WhatsApp did not answer. Try again later.")
		self.frappe.log_error.assert_called_once()
		self.assertEqual(message.sent, [])


class TestGetReadableFile(FileTestCase):
	URL = "/private/files/x.pdf"

	def setUp(self):
		super().setUp()
		self.tables["File"] = [
			{"name": "copy", "file_url": self.URL, "owner": "Guest", "creation": at(4)},
			{"name": "renamed", "file_url": self.URL, "owner": SALES_USER, "creation": at(3)},
			{"name": "draft", "file_url": self.URL, "owner": SALES_USER, "creation": at(2)},
			{"name": "original", "file_url": self.URL, "owner": "Administrator", "creation": at(1)},
			{"name": "other", "file_url": "/private/files/y.pdf", "owner": SALES_USER, "creation": at(5)},
		]
		self.frappe.get_doc.side_effect = lambda doctype, name: (doctype, name)
		self.readable = {"copy", "renamed", "draft", "original", "other"}

	def test_the_last_upload_of_the_user_is_used(self):
		"""Frappe gives a renamed file the address of the first one. The customer must see the new name."""
		self.frappe.session.user = SALES_USER
		self.assertEqual(get_readable_file(self.URL), ("File", "renamed"))

	def test_without_an_upload_of_the_user_the_oldest_readable_file_is_used(self):
		self.frappe.session.user = "colleague@example.com"
		self.assertEqual(get_readable_file(self.URL), ("File", "original"))

		self.readable = {"copy"}
		self.assertEqual(get_readable_file(self.URL), ("File", "copy"))

	def test_missing_and_not_readable_give_the_same_error(self):
		self.readable = set()
		for url in (self.URL, "/private/files/nope.pdf"):
			with self.subTest(url=url):
				with self.assertRaises(frappe.DoesNotExistError) as raised:
					get_readable_file(url)
				self.assertEqual(str(raised.exception), f"No File found for attachment '{url}'.")


if __name__ == "__main__":
	unittest.main()
