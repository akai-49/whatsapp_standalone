"""Files of WhatsApp messages: their names, and who may send them.

Upstream `frappe_whatsapp` builds attachment names from the MIME type verbatim, so voice
notes with `audio/ogg; codecs=opus` are saved as `<id>.ogg; codecs=opus` and served as
`application/octet-stream` instead of `audio/ogg`.
"""

import re

import frappe

_TRAILING_CODECS_RE = re.compile(r"(\.[A-Za-z0-9]+)\s*;\s*codecs=[\"']?[A-Za-z0-9._, -]+[\"']?\s*$")


class WhatsAppMediaFileMixin:
	"""Strip trailing MIME `codecs` parameters from `WhatsApp Message` File names."""

	def before_insert(self):
		"""Normalize `self.file_name` before `File.before_insert` writes content to disk."""
		if self.attached_to_doctype == "WhatsApp Message" and self.file_name:
			self.file_name = _TRAILING_CODECS_RE.sub(r"\1", self.file_name)
		super().before_insert()


def get_readable_file(file_url: str):
	"""Return the oldest `File` with this address that the user may read.

	Raises:
		frappe.DoesNotExistError: there is none. The text does not tell a missing file from a secret one.
	"""
	for name in frappe.get_all("File", filters={"file_url": file_url}, pluck="name", order_by="creation asc"):
		if frappe.has_permission("File", "read", name):
			return frappe.get_doc("File", name)
	frappe.throw(f"No File found for attachment '{file_url}'.", frappe.DoesNotExistError)
