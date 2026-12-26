"""Files of WhatsApp messages: their names, who may read them, and how a private file is sent.

Upstream `frappe_whatsapp` builds attachment names from the MIME type verbatim, so voice
notes with `audio/ogg; codecs=opus` are saved as `<id>.ogg; codecs=opus` and served as
`application/octet-stream` instead of `audio/ogg`. It also saves received files as public ones, and
sends every file as a link, which Meta cannot open for a private file.

Frappe loads this module for every `File`, so it must not import an app that a site can lack.
"""

import mimetypes
import re

import frappe
import requests

from whatsapp_standalone.echoes import REQUEST_TIMEOUT_SECONDS

MESSAGE_DOCTYPE = "WhatsApp Message"
FILE_CONTENT_TYPES = ("image", "video", "audio", "document")
PUBLIC_URL_PREFIXES = ("/files/", "http://", "https://")
UNKNOWN_MIME_TYPE = "application/octet-stream"

_TRAILING_CODECS_RE = re.compile(r"(\.[A-Za-z0-9]+)\s*;\s*codecs=[\"']?[A-Za-z0-9._, -]+[\"']?\s*$")


class WhatsAppMediaFileMixin:
	"""Clean the names of `WhatsApp Message` files, and keep the files of customers private."""

	def before_insert(self):
		"""Set `file_name` and `is_private` before `File.before_insert` writes the content to disk."""
		if self.attached_to_doctype == MESSAGE_DOCTYPE:
			if self.file_name:
				self.file_name = _TRAILING_CODECS_RE.sub(r"\1", self.file_name)
			if self._is_received():
				self.is_private = 1
		super().before_insert()

	def is_downloadable(self) -> bool:
		"""Return True if the user may open the file. A reader of a lead or deal opens the files of its chat.

		Frappe asks for the read right on `WhatsApp Message`. Only an older CRM gave it to the sales roles.
		"""
		if super().is_downloadable():
			return True
		if self.attached_to_doctype != MESSAGE_DOCTYPE:
			return False

		from whatsapp_standalone.chat_view import is_in_readable_chat  # That module imports this one.

		message = frappe.db.get_value(
			MESSAGE_DOCTYPE, self.attached_to_name, ["reference_doctype", "reference_name"], as_dict=True
		)
		return bool(message and is_in_readable_chat(message))

	def _is_received(self) -> bool:
		"""Return True if this is the content of a file that a customer sent."""
		if not self.content or self.file_url:
			return False
		return frappe.db.get_value(MESSAGE_DOCTYPE, self.attached_to_name, "type") == "Incoming"


def put_last_upload_first(files: list[dict], user: str) -> list[dict]:
	"""Return the `File` rows of one address, with the one that gives the file its name first.

	Frappe gives files with the same content one address, but each row keeps its own name. The last upload of
	the sender has the name that they chose. Without one the oldest row counts, because a file that a
	customer sends back gets a random name.

	Args:
		files: rows with their `owner`, the oldest first.
		user: the sender.
	"""
	return [file for file in files if file["owner"] == user][-1:] + files


def get_readable_file(file_url: str):
	"""Return the `File` with this address that the user uploaded last, else the oldest one they may read.

	Raises:
		frappe.DoesNotExistError: there is none. The text does not tell a missing file from a secret one.
	"""
	files = frappe.get_all(
		"File", filters={"file_url": file_url}, fields=["name", "owner"], order_by="creation asc"
	)
	for file in put_last_upload_first(files, frappe.session.user):
		if frappe.has_permission("File", "read", file["name"]):
			return frappe.get_doc("File", file["name"])
	frappe.throw(f"No File found for attachment '{file_url}'.", frappe.DoesNotExistError)


def send_private_media_by_id(doc, data: dict) -> None:
	"""Upload the private file of a message to Meta, and replace its link in `data` with the media id.

	Args:
		doc: the outgoing `WhatsApp Message`.
		data: the message that `frappe_whatsapp` is about to send. A public file, a template or a text
			stays as it is.

	Raises:
		frappe.DoesNotExistError: the user may not read the file.
		frappe.ValidationError: Meta does not take the file.
	"""
	kind = data.get("type")
	attach = doc.get("attach")
	if kind not in FILE_CONTENT_TYPES or not attach or attach.startswith(PUBLIC_URL_PREFIXES):
		return

	file_doc = get_readable_file(attach)
	media = {"id": _upload_to_meta(file_doc, doc.whatsapp_account)}
	if kind == "document":
		media["filename"] = file_doc.file_name
	if caption := data[kind].get("caption"):
		media["caption"] = caption
	data[kind] = media


def _upload_to_meta(file_doc, account: str) -> str:
	"""Upload a `File` with the token of a `WhatsApp Account`, and return its media id."""
	account_doc = frappe.get_doc("WhatsApp Account", account)
	mime_type = mimetypes.guess_type(file_doc.file_name)[0] or UNKNOWN_MIME_TYPE
	response = requests.post(
		f"{account_doc.url}/{account_doc.version}/{account_doc.phone_id}/media",
		headers={"Authorization": f"Bearer {account_doc.get_password('token')}"},
		data={"messaging_product": "whatsapp", "type": mime_type},
		files={"file": (file_doc.file_name, file_doc.get_content(encodings=[]), mime_type)},
		timeout=REQUEST_TIMEOUT_SECONDS,
	)
	try:
		answer = response.json()
	except ValueError:
		answer = {}
	if not answer.get("id"):
		reason = answer.get("error", {}).get("message")
		frappe.throw(reason or f"WhatsApp did not take the file (HTTP {response.status_code}).")
	return answer["id"]
