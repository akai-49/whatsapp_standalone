"""Tests for the files of WhatsApp messages. No site or database is used."""

import unittest
from unittest.mock import patch

import frappe
from frappe.core.doctype.file.file import File

from whatsapp_standalone import hooks
from whatsapp_standalone.media_files import WhatsAppMediaFileMixin, get_readable_file
from whatsapp_standalone.test_chat_view import FakeTables, at, fake_throw


class _BaseFile:
	"""Stand-in for Frappe's `File`: records the name that would be written to disk."""

	def __init__(self, file_name, attached_to_doctype="WhatsApp Message"):
		self.file_name = file_name
		self.attached_to_doctype = attached_to_doctype
		self.name_at_save = "not saved"

	def before_insert(self):
		self.name_at_save = self.file_name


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
		self.assertTrue(callable(getattr(File, "before_insert", None)))


class TestGetReadableFile(unittest.TestCase):
	URL = "/private/files/x.pdf"

	def setUp(self):
		patcher = patch("whatsapp_standalone.media_files.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)
		self.frappe.DoesNotExistError = frappe.DoesNotExistError
		self.frappe.throw.side_effect = fake_throw

		tables = FakeTables(
			{
				"File": [
					{"name": "copy", "file_url": self.URL, "creation": at(2)},
					{"name": "original", "file_url": self.URL, "creation": at(1)},
					{"name": "other", "file_url": "/private/files/y.pdf", "creation": at(0)},
				]
			}
		)
		self.frappe.get_all.side_effect = tables.get_all
		self.frappe.get_doc.side_effect = lambda doctype, name: (doctype, name)
		self.readable = {"copy", "original", "other"}
		self.frappe.has_permission.side_effect = lambda doctype, ptype, name: (
			(doctype, ptype) == ("File", "read") and name in self.readable
		)

	def test_the_oldest_readable_file_is_used(self):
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
