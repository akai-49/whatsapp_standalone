"""Sanitize media file names attached to incoming WhatsApp messages.

Upstream `frappe_whatsapp` builds attachment names from the MIME type verbatim, so voice
notes with `audio/ogg; codecs=opus` are saved as `<id>.ogg; codecs=opus` and served as
`application/octet-stream` instead of `audio/ogg`.
"""

import re

_TRAILING_CODECS_RE = re.compile(r"(\.[A-Za-z0-9]+)\s*;\s*codecs=[\"']?[A-Za-z0-9._, -]+[\"']?\s*$")


class WhatsAppMediaFileMixin:
	"""Strip trailing MIME `codecs` parameters from `WhatsApp Message` File names."""

	def before_insert(self):
		"""Normalize `self.file_name` before `File.before_insert` writes content to disk."""
		if self.attached_to_doctype == "WhatsApp Message" and self.file_name:
			self.file_name = _TRAILING_CODECS_RE.sub(r"\1", self.file_name)
		super().before_insert()
