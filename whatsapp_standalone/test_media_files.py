"""Tests for the names of files attached to WhatsApp messages. No site or database is used."""

import unittest

from frappe.core.doctype.file.file import File

from whatsapp_standalone import hooks
from whatsapp_standalone.media_files import WhatsAppMediaFileMixin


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


if __name__ == "__main__":
	unittest.main()
