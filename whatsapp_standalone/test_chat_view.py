"""Tests for the messages that CRM's WhatsApp chat shows, and for its live update."""

import json
import types
import unittest
from datetime import datetime
from unittest.mock import MagicMock, create_autospec, patch

import frappe
import frappe.permissions

from whatsapp_standalone.chat_view import (
	get_messages,
	get_template_buttons,
	has_reference_read_permission,
	publish_after_commit,
)
from whatsapp_standalone.echoes import MAPS_BASE_URL

LEAD = "CRM-LEAD-1"
DEAL = "CRM-DEAL-1"
SECRET_DEAL = "CRM-DEAL-SECRET"
SALES_USER = "sales@example.com"
CUSTOMER = "919876543210"
OTHER_CUSTOMER = "919876599999"

# Every key that the chat screens of CRM 16.10 (`@whatsapp/ui` 1.9.0) read from a message.
PAGE_ROW_KEYS = {
	"name",
	"creation",
	"direction",
	"to",
	"from",
	"message",
	"message_id",
	"status",
	"error_message",
	"reference_doctype",
	"reference_docname",
	"is_template",
	"template_name",
	"template",
	"header",
	"footer",
	"buttons",
	"media_url",
	"mime_type",
	"file_name",
	"file_size",
	"reactions",
	"context_message_id",
	"reply_message",
	"reply_to",
	"reply_to_direction",
}


def at(minute):
	"""A moment on one test day, so that rows have a clear order."""
	return datetime(2026, 12, 3, 10, minute)


def make_msg(**extra):
	"""An outgoing text as a `WhatsApp Message` row in the database."""
	base = {
		"name": "MSG-1",
		"creation": at(0),
		"owner": SALES_USER,
		"type": "Outgoing",
		"to": CUSTOMER,
		"from": None,
		"message": "Hello",
		"message_type": "Manual",
		"content_type": "text",
		"message_id": "wamid.1",
		"status": "sent",
		"failure_reason": None,
		"attach": None,
		"is_reply": 0,
		"reply_to_message_id": None,
		"template": None,
		"template_archive": None,
		"template_parameters": None,
		"template_header_parameters": None,
		"reference_doctype": "CRM Lead",
		"reference_name": LEAD,
	}
	return {**base, **extra}


def make_incoming(**extra):
	"""The same row for a message from the customer."""
	return make_msg(**{"type": "Incoming", "from": CUSTOMER, "to": None, "status": None, **extra})


def make_template_msg(**extra):
	"""The same row for a sent template."""
	return make_msg(
		**{"message_type": "Template", "message": "Template message", "template": "welcome-en", **extra}
	)


def make_template(**extra):
	"""A `WhatsApp Templates` row."""
	base = {
		"name": "welcome-en",
		"template_name": "welcome",
		"template": "Welcome text",
		"header": None,
		"header_type": None,
		"footer": None,
	}
	return {**base, **extra}


def make_file(file_url, **extra):
	"""A `File` row that the sales user uploaded."""
	base = {
		"file_url": file_url,
		"file_name": "x.pdf",
		"file_size": 1,
		"owner": SALES_USER,
		"creation": at(1),
	}
	return {**base, **extra}


def reply_to(message_id):
	"""The fields that make a message a reply to `message_id`."""
	return {"is_reply": 1, "reply_to_message_id": message_id}


def reaction(emoji, message_id, minute, make=make_incoming, **extra):
	"""A reaction row, from the customer unless `make` says otherwise."""
	return make(
		name=f"REACTION-{minute}",
		creation=at(minute),
		content_type="reaction",
		message=emoji,
		message_id=f"wamid.reaction.{minute}",
		**reply_to(message_id),
		**extra,
	)


class FakeTables(dict):
	"""Rows per DocType that answer like `frappe.get_all` and `frappe.db.get_value`."""

	def get_all(self, doctype, filters=None, fields=("name",), order_by=None, pluck=None):
		"""Return the asked fields of the rows that match, or the values of `pluck`, in the asked order."""
		rows = [row for row in self.get(doctype, []) if self._matches(row, filters or {})]
		if order_by:
			field, _, direction = order_by.partition(" ")
			rows.sort(key=lambda row: row[field], reverse=direction == "desc")
		if pluck:
			return [row.get(pluck) for row in rows]
		return [frappe._dict({field: row.get(field) for field in fields}) for row in rows]

	def get_value(self, doctype, filters, fieldname, as_dict=False, order_by=None):
		"""Return a field, or a dict of fields, of the first row that matches a name or a dict of filters."""
		filters = filters if isinstance(filters, dict) else {"name": filters}
		rows = self.get_all(doctype, filters, fieldname if as_dict else [fieldname], order_by)
		if not rows:
			return None
		return rows[0] if as_dict else rows[0][fieldname]

	@staticmethod
	def _matches(row, filters):
		for field, wanted in filters.items():
			operator, operand = wanted if isinstance(wanted, list) else ("=", wanted)
			value = row.get(field)
			if operator == "in":
				# Frappe finds an empty column too when the list has an empty string.
				matches = value in operand or (value is None and "" in operand)
			elif operator == "!=":
				matches = value != operand
			elif operator == "is":
				matches = bool(value) == (operand == "set")
			elif operator == "=":
				matches = value == operand
			else:
				raise AssertionError(f"FakeTables does not know the operator {operator}")
			if not matches:
				return False
		return True


def fake_throw(msg, exc=frappe.ValidationError, **kwargs):
	"""Raise like `frappe.throw`, which needs a site."""
	raise exc(msg)


class ChatTestCase(unittest.TestCase):
	"""Runs `chat_view` on in-memory tables, for a user who may read every record."""

	def setUp(self):
		patcher = patch("whatsapp_standalone.chat_view.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)
		archive_patcher = patch("whatsapp_standalone.template_archive.frappe", new=self.frappe)
		archive_patcher.start()
		self.addCleanup(archive_patcher.stop)

		self.tables = FakeTables()
		self.frappe.get_all.side_effect = self.tables.get_all
		self.frappe.db.get_value.side_effect = self.tables.get_value
		self.frappe.throw.side_effect = fake_throw
		self.frappe.get_traceback.return_value = "traceback"
		self.validate_access = MagicMock()
		self.frappe.get_attr.side_effect = {"crm.api.whatsapp.validate_access": self.validate_access}.get
		# Autospec the real function: a keyword it does not accept must fail here, not only on a site.
		self.frappe.permissions.has_permission = create_autospec(
			frappe.permissions.has_permission, return_value=True
		)

	def get_rows(self, *messages, references=(("CRM Lead", LEAD),)):
		"""Save `messages` and return what the page gets for `references`."""
		self.tables["WhatsApp Message"] = list(messages)
		return get_messages(json.dumps(references))

	def get_row(self, message):
		"""Save one message and return its row."""
		(row,) = self.get_rows(message)
		return row


class TestGetMessages(ChatTestCase):
	def test_row_has_exactly_the_keys_of_the_page(self):
		self.tables["WhatsApp Templates"] = [make_template()]
		rows = self.get_rows(
			make_msg(name="A", creation=at(1)),
			make_incoming(name="B", creation=at(2), message_id=None),
			make_template_msg(name="C", creation=at(3)),
		)

		for row in rows:
			with self.subTest(name=row["name"]):
				self.assertEqual(set(row), PAGE_ROW_KEYS)
				self.assertNotIn(None, row.values())
		self.assertEqual(rows[0]["direction"], "Outgoing")
		self.assertEqual(rows[0]["to"], CUSTOMER)
		self.assertEqual(rows[0]["message"], "Hello")
		self.assertEqual(rows[0]["reference_docname"], LEAD)
		self.assertIs(rows[0]["is_template"], False)
		self.assertEqual(rows[1]["direction"], "Incoming")
		self.assertEqual(rows[1]["from"], CUSTOMER)
		self.assertIs(rows[2]["is_template"], True)

	def test_status_labels(self):
		labels = {
			"success": "Sent",
			"Success": "Sent",
			"sent": "Sent",
			"delivered": "Delivered",
			"read": "Read",
			"READ": "Read",
			"failed": "Failed",
			"marked as read": "",
			"": "",
			None: "",
		}
		for status, label in labels.items():
			with self.subTest(status=status):
				self.assertEqual(self.get_row(make_msg(status=status))["status"], label)

	def test_failure_reason_is_shown_by_the_page(self):
		row = self.get_row(make_msg(status="failed", failure_reason="Meta limits marketing messages."))

		self.assertEqual(row["error_message"], "Meta limits marketing messages.")
		self.assertEqual(row["message"], "Hello")

	def test_bad_references_are_refused(self):
		not_a_list = "references must be a JSON list of [doctype, docname] pairs."
		not_a_pair = "Each reference must be a [doctype, docname] pair."
		cases = {
			"{": not_a_list,
			"5": not_a_list,
			"{}": not_a_list,
			'[["CRM Lead"]]': not_a_pair,
			'[["CRM Lead", 5]]': not_a_pair,
			'[["CRM Lead", ""]]': not_a_pair,
			'["ab"]': not_a_pair,
			'[["CRM Lead", ["!=", ""]]]': not_a_pair,
		}
		for references, message in cases.items():
			with self.subTest(references=references):
				with self.assertRaises(frappe.ValidationError) as raised:
					get_messages(references)
				self.assertEqual(str(raised.exception), message)
		self.frappe.get_all.assert_not_called()

	def test_other_doctypes_are_refused(self):
		with self.assertRaises(frappe.ValidationError) as raised:
			get_messages('[["User", "Administrator"]]')

		self.assertEqual(str(raised.exception), "WhatsApp chats belong to a lead or a deal.")
		self.frappe.get_all.assert_not_called()

	def test_no_references_and_duplicates(self):
		self.assertEqual(get_messages("[]"), [])
		self.assertEqual(get_messages(""), [])

		rows = self.get_rows(make_msg(), references=(("CRM Lead", LEAD), ("CRM Lead", LEAD)))
		self.assertEqual([row["name"] for row in rows], ["MSG-1"])

	def test_no_role_or_no_read_permission(self):
		for guard in (self.validate_access, self.frappe.has_permission):
			with self.subTest(guard=guard):
				guard.side_effect = frappe.PermissionError
				with self.assertRaises(frappe.PermissionError):
					self.get_rows(make_msg())
				self.frappe.get_all.assert_not_called()
				guard.side_effect = None

	def test_deal_without_the_right_to_its_lead(self):
		"""After a handover a user can have the deal, but not its lead. CRM skips such a lead too."""
		self.frappe.permissions.has_permission.side_effect = lambda doctype, **kwargs: doctype == "CRM Deal"
		deal = {"reference_doctype": "CRM Deal", "reference_name": DEAL}

		rows = self.get_rows(
			make_msg(name="LEAD-1", message="Secret", message_id="wamid.lead"),
			make_incoming(name="DEAL-1", message_id="wamid.deal", **reply_to("wamid.lead"), **deal),
			references=(("CRM Deal", DEAL), ("CRM Lead", LEAD)),
		)

		self.assertEqual([row["name"] for row in rows], ["DEAL-1"])
		self.assertEqual(rows[0]["reply_message"], "")
		self.frappe.has_permission.assert_called_once_with("CRM Deal", "read", DEAL, throw=True)

	def test_second_record_that_is_gone_or_no_lead_is_left_out(self):
		self.frappe.db.exists.side_effect = lambda doctype, name: name != LEAD

		for second in (("CRM Lead", LEAD), ("User", SALES_USER)):
			with self.subTest(second=second):
				rows = self.get_rows(
					make_msg(name="DEAL-1", reference_doctype="CRM Deal", reference_name=DEAL),
					make_msg(name="SECOND-1", reference_doctype=second[0], reference_name=second[1]),
					references=(("CRM Deal", DEAL), second),
				)

				self.assertEqual([row["name"] for row in rows], ["DEAL-1"])

	def test_deal_with_its_lead(self):
		rows = self.get_rows(
			make_msg(name="DEAL-1", creation=at(2), reference_doctype="CRM Deal", reference_name=DEAL),
			make_msg(name="LEAD-1", creation=at(1)),
			make_msg(name="LEAD-2", creation=at(3)),
			make_msg(name="OTHER", creation=at(4), reference_name="CRM-LEAD-2"),
			make_msg(name="SAME-NAME", creation=at(5), reference_doctype="CRM Deal"),
			references=(("CRM Deal", DEAL), ("CRM Lead", LEAD)),
		)

		self.assertEqual([row["name"] for row in rows], ["LEAD-1", "DEAL-1", "LEAD-2"])
		self.assertEqual([row["reference_docname"] for row in rows], [LEAD, DEAL, LEAD])

	def test_media_message(self):
		mime_types = {
			"image": "image/*",
			"video": "video/*",
			"audio": "audio/*",
			"document": "application/octet-stream",
		}
		self.tables["File"] = [
			make_file("/files/My Offer.pdf", file_name="Copy.pdf", file_size=9, creation=at(9)),
			make_file("/files/My Offer.pdf", file_name="Offer.pdf", file_size=5, creation=at(1)),
		]
		for content_type, mime_type in mime_types.items():
			for attach in ("/files/My Offer.pdf", "/files/My%20Offer.pdf"):
				with self.subTest(content_type=content_type, attach=attach):
					row = self.get_row(make_incoming(content_type=content_type, attach=attach, message=None))

					self.assertEqual(row["media_url"], attach)
					self.assertEqual(row["mime_type"], mime_type)
					self.assertEqual(row["file_name"], "Offer.pdf")
					self.assertEqual(row["file_size"], 5)
					self.assertEqual(row["message"], "")

	def test_sent_file_has_the_name_that_the_sender_gave_it(self):
		"""Files with the same content have one address. The customer got the last name before the send."""
		url = "/private/files/Draft.pdf"
		self.tables["File"] = [
			make_file(url, file_name="First upload.pdf", owner="Administrator", creation=at(0)),
			make_file(url, file_name="Draft.pdf", creation=at(1)),
			make_file(url, file_name="Offer.pdf", creation=at(2)),
			make_file(url, file_name="9c1f.pdf", owner="Guest", creation=at(3)),
			make_file(url, file_name="Later.pdf", creation=at(5)),
		]
		cases = (
			("Offer.pdf", make_msg(creation=at(4))),
			("Offer.pdf", make_msg(creation=at(2))),
			("Later.pdf", make_msg(creation=at(6))),
			("First upload.pdf", make_msg(creation=at(4), owner="colleague@example.com")),
			# The file of a message from the phone app is saved after the message.
			("First upload.pdf", make_msg(creation=datetime(2026, 12, 1), owner="Guest")),
			("First upload.pdf", make_incoming(creation=at(4), owner="Guest")),
		)
		for file_name, msg in cases:
			with self.subTest(file_name=file_name, creation=msg["creation"], owner=msg["owner"]):
				row = self.get_row({**msg, "content_type": "document", "attach": url})
				self.assertEqual(row["file_name"], file_name)

	def test_media_message_without_file(self):
		for attach in (None, "", "javascript:alert(1)"):
			with self.subTest(attach=attach):
				row = self.get_row(make_incoming(content_type="document", attach=attach, message=None))

				self.assertEqual(row["message"], "[document]")
				self.assertEqual(row["media_url"], "")
				self.assertEqual(row["mime_type"], "")

	def test_media_message_keeps_its_caption_and_a_file_without_a_record(self):
		row = self.get_row(make_msg(content_type="image", attach="/files/gone.png", message="Look"))

		self.assertEqual(row["message"], "Look")
		self.assertEqual(row["media_url"], "/files/gone.png")
		self.assertEqual(row["file_name"], "")
		self.assertEqual(row["file_size"], 0)

	def test_file_address_that_crm_16_7_saved_as_text_is_not_shown(self):
		"""CRM 16.7 saved `message or attach`, so a file without a caption has its address as text."""
		reply = make_incoming(name="REPLY", creation=at(5), message_id="wamid.R", **reply_to("wamid.T"))
		for attach in ("/files/a.png", "/private/files/a.png", "https://bucket.example/a.png"):
			for record in (LEAD, "CRM-LEAD-2"):
				with self.subTest(attach=attach, record=record):
					target = make_msg(
						name="TARGET",
						message_id="wamid.T",
						content_type="image",
						attach=attach,
						message=attach,
						reference_name=record,
					)

					rows = self.get_rows(target, reply)

					self.assertEqual(rows[-1]["reply_message"], "[image]")
					if record == LEAD:
						self.assertEqual(rows[0]["message"], "")
						self.assertEqual(rows[0]["media_url"], attach)

	def test_reactions_of_both_sides(self):
		target = make_msg(name="TARGET", message_id="wamid.T")
		customer_before = reaction("👍", "wamid.T", 1)
		customer_now = reaction("❤️", "wamid.T", 3)
		ours = reaction("🙏", "wamid.T", 2, make=make_msg)

		rows = self.get_rows(target, customer_now, ours, customer_before)
		self.assertEqual([row["name"] for row in rows], ["TARGET"])
		self.assertCountEqual(
			rows[0]["reactions"],
			[{"emoji": "❤️", "direction": "Incoming"}, {"emoji": "🙏", "direction": "Outgoing"}],
		)

		(row,) = self.get_rows(target, customer_before, reaction("", "wamid.T", 4))
		self.assertEqual(row["reactions"], [])

		(row,) = self.get_rows(target, reaction("🔥", "wamid.T", 1, **{"from": OTHER_CUSTOMER}))
		self.assertEqual(row["reactions"], [])

	def test_reply(self):
		target = make_msg(name="TARGET", message_id="wamid.T", message="Price is 10")
		reply = make_incoming(name="REPLY", creation=at(5), message_id="wamid.R", **reply_to("wamid.T"))
		elsewhere = {**target, "reference_name": "CRM-LEAD-2"}

		row = self.get_rows(target, reply)[1]
		self.assertEqual(row["context_message_id"], "wamid.T")
		self.assertEqual(row["reply_message"], "Price is 10")
		self.assertEqual(row["reply_to"], "TARGET")
		self.assertEqual(row["reply_to_direction"], "Outgoing")

		(row,) = self.get_rows(elsewhere, reply)
		self.assertEqual(row["context_message_id"], "wamid.T")
		self.assertEqual(row["reply_message"], "Price is 10")
		self.assertEqual(row["reply_to"], "")
		self.assertEqual(row["reply_to_direction"], "Outgoing")

		for hidden in (None, {**elsewhere, "to": OTHER_CUSTOMER}):
			with self.subTest(target=hidden):
				(row,) = self.get_rows(*filter(None, [hidden]), reply)
				self.assertEqual(row["context_message_id"], "")
				self.assertEqual(row["reply_message"], "")
				self.assertEqual(row["reply_to"], "")

	def test_reply_to_a_message_without_text_quotes_its_kind(self):
		target = make_msg(
			name="TARGET", message_id="wamid.T", content_type="image", attach="/files/a.png", message=None
		)
		reply = make_incoming(name="REPLY", creation=at(5), message_id="wamid.R", **reply_to("wamid.T"))

		self.assertEqual(self.get_rows(target, reply)[1]["reply_message"], "[image]")

	def test_reply_to_a_template_quotes_its_text(self):
		self.tables["WhatsApp Templates"] = [
			make_template(template="Hi {{1}}, welcome to {{2}}!", header_type="IMAGE")
		]
		target = make_template_msg(
			name="TARGET",
			message_id="wamid.T",
			attach="/files/banner.png",
			template_parameters='["Asha", "Walue"]',
		)
		reply = make_incoming(name="REPLY", creation=at(5), message_id="wamid.R", **reply_to("wamid.T"))

		for place, record in (("same record", LEAD), ("other record", "CRM-LEAD-2")):
			with self.subTest(place=place):
				row = self.get_rows({**target, "reference_name": record}, reply)[-1]
				self.assertEqual(row["reply_message"], "Hi Asha, welcome to Walue!")

		row = self.get_rows({**target, "template": "gone-en"}, reply)[-1]
		self.assertEqual(row["reply_message"], "")
		self.assertEqual(row["context_message_id"], "wamid.T")

	def test_reply_to_an_archived_template_quotes_its_text(self):
		self.tables["WhatsApp Template Archive"] = [
			{"name": "ARCH-1", "snapshot": json.dumps({"template": "Hi {{1}}!"})}
		]
		target = make_template_msg(
			name="TARGET",
			message_id="wamid.T",
			template=None,
			template_archive="ARCH-1",
			template_parameters='["Asha"]',
			reference_name="CRM-LEAD-2",
		)
		reply = make_incoming(name="REPLY", creation=at(5), message_id="wamid.R", **reply_to("wamid.T"))

		(row,) = self.get_rows(target, reply)
		self.assertEqual(row["reply_message"], "Hi Asha!")
		self.frappe.log_error.assert_not_called()

	def test_other_records_need_read_permission(self):
		self.frappe.permissions.has_permission.side_effect = (
			lambda doctype, ptype="read", doc=None, **kwargs: doc != SECRET_DEAL
		)
		secret = {"reference_doctype": "CRM Deal", "reference_name": SECRET_DEAL}
		unlinked = {"reference_doctype": None, "reference_name": None}

		rows = self.get_rows(
			make_msg(name="TARGET", creation=at(1), message_id="wamid.T"),
			make_incoming(name="DENIED", creation=at(2), message_id="wamid.D", **reply_to("wamid.SECRET")),
			make_incoming(name="ALLOWED", creation=at(3), message_id="wamid.A", **reply_to("wamid.OPEN")),
			make_msg(name="S", message_id="wamid.SECRET", message="Confidential", **secret),
			make_msg(name="O", message_id="wamid.OPEN", message="Unlinked quote", **unlinked),
			reaction("👍", "wamid.T", 4, **unlinked),
			reaction("🔥", "wamid.T", 5, **secret),
		)

		self.assertEqual([row["name"] for row in rows], ["TARGET", "DENIED", "ALLOWED"])
		self.assertEqual(rows[0]["reactions"], [{"emoji": "👍", "direction": "Incoming"}])
		self.assertEqual(rows[1]["reply_message"], "")
		self.assertEqual(rows[1]["context_message_id"], "")
		self.assertEqual(rows[2]["reply_message"], "Unlinked quote")

	def test_deleted_record_hides_quote_and_reaction_without_an_error(self):
		self.frappe.db.exists.side_effect = lambda doctype, name: name != "CRM-DEAL-DELETED"
		deleted = {"reference_doctype": "CRM Deal", "reference_name": "CRM-DEAL-DELETED"}
		other_lead = {"reference_name": "CRM-LEAD-2"}

		rows = self.get_rows(
			make_msg(name="A", creation=at(1), message_id="wamid.A"),
			make_msg(name="B", creation=at(2), message_id="wamid.B"),
			make_incoming(name="C", creation=at(3), message_id="wamid.C", **reply_to("wamid.GONE")),
			make_incoming(name="D", creation=at(4), message_id="wamid.D", **reply_to("wamid.OK")),
			make_msg(name="GONE", message_id="wamid.GONE", message="Deleted quote", **deleted),
			make_msg(name="OK", message_id="wamid.OK", message="Visible quote", **other_lead),
			reaction("👍", "wamid.A", 5, **deleted),
			reaction("❤️", "wamid.B", 6, **other_lead),
		)

		self.frappe.log_error.assert_not_called()
		self.assertEqual(rows[0]["reactions"], [])
		self.assertEqual(rows[1]["reactions"], [{"emoji": "❤️", "direction": "Incoming"}])
		self.assertEqual(rows[2]["reply_message"], "")
		self.assertEqual(rows[3]["reply_message"], "Visible quote")
		for check in self.frappe.permissions.has_permission.call_args_list:
			self.assertIs(check.kwargs.get("print_logs"), False)

	def test_template_shows_its_text_with_the_sent_values(self):
		self.tables["WhatsApp Templates"] = [
			make_template(
				template="Hi {{1}}, welcome to {{2}}!",
				header="Hello {{1}}",
				header_type="TEXT",
				footer="Reply STOP to opt out",
			)
		]
		values = {"template_parameters": '["Asha", "Walue"]', "template_header_parameters": '["VIP"]'}

		row = self.get_row(make_template_msg(**values))

		self.assertEqual(row["template_name"], "welcome")
		self.assertEqual(row["template"], "Hi Asha, welcome to Walue!")
		self.assertEqual(row["header"], "Hello VIP")
		self.assertEqual(row["footer"], "Reply STOP to opt out")

		row = self.get_row(make_template_msg(template_parameters="{bad json"))
		self.assertEqual(row["template"], "Hi {{1}}, welcome to {{2}}!")

	def test_deleted_template_leaves_the_other_messages_alone(self):
		rows = self.get_rows(
			make_template_msg(name="GONE", creation=at(1), template="gone-en"),
			make_msg(name="TEXT", creation=at(2)),
		)

		self.assertEqual([row["name"] for row in rows], ["GONE", "TEXT"])
		self.assertEqual(rows[0]["template"], "")
		self.frappe.log_error.assert_not_called()

	def test_template_buttons(self):
		buttons = [
			{"button_type": "Visit Website", "button_label": "Open", "website_url": "https://walue.ai"},
			{"button_type": "Call Phone", "button_label": "Call us", "phone_number": "+911234567890"},
			{"button_type": "Quick Reply", "button_label": "Yes"},
		]
		shown = [
			{"button_type": "URL", "button_text": "Open", "url": "https://walue.ai", "phone_number": ""},
			{
				"button_type": "Phone Number",
				"button_text": "Call us",
				"url": "",
				"phone_number": "+911234567890",
			},
			{"button_type": "Quick Reply", "button_text": "Yes", "url": "", "phone_number": ""},
		]
		self.tables["WhatsApp Templates"] = [make_template()]
		self.tables["WhatsApp Button"] = [
			{"parent": "welcome-en", "parenttype": "WhatsApp Templates", "idx": idx, **button}
			for idx, button in reversed(list(enumerate(buttons, start=1)))
		] + [{"parent": "other-en", "parenttype": "WhatsApp Templates", "idx": 1, **buttons[2]}]
		self.tables["WhatsApp Template Archive"] = [
			{"name": "ARCH-1", "snapshot": json.dumps({"template": "Old", "buttons": buttons})}
		]

		self.assertEqual(get_template_buttons(["welcome-en"]), {"welcome-en": shown})
		self.assertEqual(self.get_row(make_template_msg())["buttons"], shown)
		self.assertEqual(
			self.get_row(make_template_msg(template=None, template_archive="ARCH-1"))["buttons"], shown
		)
		self.assertEqual(self.get_row(make_msg())["buttons"], [])

	def test_image_or_video_header_stands_above_the_text(self):
		for header_type, attach, start in (
			("IMAGE", "/files/banner.png", '<img src="/files/banner&#46;png"'),
			("VIDEO", "/files/intro.mp4", '<video src="/files/intro&#46;mp4" controls'),
		):
			with self.subTest(header_type=header_type):
				self.tables["WhatsApp Templates"] = [make_template(header_type=header_type)]
				row = self.get_row(make_template_msg(attach=attach))

				self.assertTrue(row["template"].startswith(start), row["template"])
				self.assertTrue(row["template"].endswith("Welcome text"))
				self.assertEqual(row["media_url"], "")
				self.assertEqual(row["mime_type"], "")

	def test_document_header_link(self):
		self.tables["WhatsApp Templates"] = [make_template(header_type="DOCUMENT")]
		attach = "/files/My_File *~` - 1.pdf"
		# `template_media.py` sends the name of the oldest file, so the chat shows that one.
		self.tables["File"] = [
			make_file(attach, file_name="My_File *~` - 1.pdf", creation=at(1)),
			make_file(attach, file_name="Later.pdf", creation=at(2)),
		]

		text = self.get_row(make_template_msg(attach=attach, creation=at(3)))["template"]

		self.assertNotIn("Later", text)
		self.assertTrue(text.startswith("<a "), text)
		self.assertTrue(text.endswith("Welcome text"))
		self.assertIn(" download ", text)
		self.assertNotIn("target", text)
		# The formatter of the page would turn these characters into markup.
		for raw, entity in (("_", "&#95;"), ("*", "&#42;"), ("~", "&#126;"), ("`", "&#96;")):
			self.assertNotIn(raw, text)
			self.assertIn(entity, text)
		self.assertNotIn("- ", text)
		self.assertNotIn("1. ", text)

	def test_document_header_escapes_html_in_the_file_name(self):
		self.tables["WhatsApp Templates"] = [make_template(header_type="DOCUMENT")]
		name = "<script>alert(1)</script>.pdf"
		self.tables["File"] = [make_file("/files/safe.pdf", file_name=name)]

		text = self.get_row(make_template_msg(attach="/files/safe.pdf"))["template"]

		self.assertNotIn("<script>", text)
		self.assertIn("&lt;script&gt;", text)

	def test_document_header_without_a_file_record_uses_the_address(self):
		self.tables["WhatsApp Templates"] = [make_template(header_type="DOCUMENT")]

		text = self.get_row(make_template_msg(attach="/files/Price%20List.pdf"))["template"]

		self.assertIn(">Price List&#46;pdf</a>", text)

	def test_archived_template_restores_text_header_footer_and_media(self):
		self.tables["WhatsApp Template Archive"] = [
			{
				"name": "ARCH-1",
				"snapshot": json.dumps(
					{
						"template_name": "welcome_brochure",
						"template": "Hi {{1}}, welcome to {{2}}!",
						"header": "Hello {{1}}",
						"header_type": "DOCUMENT",
						"footer": "Reply STOP to opt out",
					}
				),
			}
		]

		row = self.get_row(
			make_template_msg(
				template=None,
				template_archive="ARCH-1",
				attach="/files/brochure.pdf",
				template_parameters='["Asha", "Walue"]',
				template_header_parameters='["VIP"]',
			)
		)

		self.assertEqual(row["template_name"], "welcome_brochure")
		self.assertEqual(row["header"], "Hello VIP")
		self.assertEqual(row["footer"], "Reply STOP to opt out")
		self.assertIn("<a ", row["template"])
		self.assertTrue(row["template"].endswith("Hi Asha, welcome to Walue!"))

	def test_archived_template_with_bad_content_leaves_the_fields_empty(self):
		snapshots = {
			"bad JSON": "{not-valid-json",
			"wrong types": json.dumps({"template": 123, "header": ["x"], "header_type": 5, "footer": None}),
		}
		for case, snapshot in snapshots.items():
			with self.subTest(case=case):
				self.tables["WhatsApp Template Archive"] = [{"name": "ARCH-1", "snapshot": snapshot}]
				row = self.get_row(
					make_template_msg(
						template=None, template_archive="ARCH-1", attach="https://files.example/x.pdf"
					)
				)

				self.assertEqual(row["template"], "")
				self.assertEqual(row["header"], "")
				self.assertEqual(row["footer"], "")
				self.frappe.log_error.assert_not_called()

	def test_decoration_error_is_logged(self):
		with patch("whatsapp_standalone.chat_view._fill_live_templates", side_effect=RuntimeError("db down")):
			rows = self.get_rows(
				make_template_msg(name="A", creation=at(1)), make_msg(name="B", creation=at(2))
			)

		self.frappe.log_error.assert_called_once()
		self.assertEqual([row["name"] for row in rows], ["A", "B"])
		self.assertEqual(rows[0]["template"], "")
		for row in rows:
			self.assertEqual(set(row), PAGE_ROW_KEYS)

	def test_number_of_queries_does_not_grow_with_the_chat(self):
		def count_queries(size):
			self.tables["WhatsApp Templates"] = [
				make_template(name=f"template-{index}", header_type="DOCUMENT") for index in range(size)
			]
			messages = []
			for index in range(size):
				messages += [
					make_template_msg(
						name=f"T{index}",
						message_id=f"wamid.T{index}",
						template=f"template-{index}",
						attach=f"/files/{index}.pdf",
					),
					make_incoming(
						name=f"R{index}", message_id=f"wamid.R{index}", **reply_to(f"wamid.T{index}")
					),
				]
			self.frappe.get_all.reset_mock()
			self.assertEqual(len(self.get_rows(*messages)), 2 * size)
			return self.frappe.get_all.call_count

		self.assertEqual(count_queries(1), count_queries(8))
		self.frappe.db.get_value.assert_not_called()


class TestMapLinks(ChatTestCase):
	def decorate(self, **extra):
		"""Return the text that the page gets for one message."""
		return self.get_row(make_msg(**extra))["message"]

	def link(self, url):
		return f'<a href="{url}" rel="noopener noreferrer" style="text-decoration:underline">{url}</a>'

	def test_a_map_address_on_its_own_line_becomes_a_link(self):
		for coordinates in ("12.5,77.25", "-33.5,-70.25", "0,0"):
			with self.subTest(coordinates=coordinates):
				url = f"{MAPS_BASE_URL}{coordinates}"
				self.assertEqual(self.decorate(message=f"Office\n{url}"), f"Office\n{self.link(url)}")

	def test_text_that_is_not_exactly_a_map_address_is_left_alone(self):
		url = f"{MAPS_BASE_URL}12.5,77.25"
		for text in (
			"Hello",
			f'<a href="{url}">map</a>',
			f'{url}"onmouseover="x',
			f"{MAPS_BASE_URL}<script>",
			f"x{url}",
		):
			with self.subTest(text=text):
				self.assertEqual(self.decorate(message=text), text)

	def test_only_text_messages_are_changed(self):
		url = f"{MAPS_BASE_URL}12.5,77.25"
		self.assertEqual(self.decorate(message=url, content_type="document"), url)
		self.assertEqual(self.decorate(message=None), "[text]")


class TestPublishAfterCommit(unittest.TestCase):
	@patch("whatsapp_standalone.chat_view.frappe")
	def test_deleted_reference_is_never_loaded(self, mock_frappe):
		"""Loading a missing document puts "not found" in the user's messages, even with print_logs off."""
		mock_frappe.db.exists.return_value = None
		cache = {}

		allowed = has_reference_read_permission(
			{"reference_doctype": "CRM Lead", "reference_name": "CRM-LEAD-GONE"}, cache
		)

		self.assertFalse(allowed)
		mock_frappe.permissions.has_permission.assert_not_called()

	@patch("whatsapp_standalone.chat_view.frappe")
	def test_event_names_the_record_for_the_new_page(self, mock_frappe):
		"""CRM 16.7 compared `reference_name`, CRM 16.10 compares `reference_docname`."""
		fields = {"reference_doctype": "CRM Lead", "reference_name": LEAD}

		publish_after_commit(types.SimpleNamespace(get=fields.get))

		mock_frappe.publish_realtime.assert_called_once_with(
			"whatsapp_message",
			{"reference_doctype": "CRM Lead", "reference_name": LEAD, "reference_docname": LEAD},
			doctype="CRM Lead",
			docname=LEAD,
			after_commit=True,
		)

	@patch("whatsapp_standalone.chat_view.frappe")
	def test_no_event_without_a_record(self, mock_frappe):
		publish_after_commit(types.SimpleNamespace(get={"reference_doctype": "CRM Lead"}.get))

		mock_frappe.publish_realtime.assert_not_called()
