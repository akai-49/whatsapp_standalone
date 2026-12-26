"""Tests for the calls of CRM's WhatsApp chat that open it and that send."""

import types
from unittest.mock import patch

import frappe

from whatsapp_standalone.chat_send import (
	get_conversation,
	get_sendable_templates,
	is_whatsapp_enabled,
	react_to_message,
	send_message,
	send_template,
)
from whatsapp_standalone.test_chat_view import (
	CUSTOMER,
	DEAL,
	LEAD,
	OTHER_CUSTOMER,
	ChatTestCase,
	at,
	make_incoming,
	make_msg,
	make_template,
)

ACCOUNT = {"name": "Main", "status": "Active", "is_default_outgoing": 1}
OWNER = "ravi@example.com"
FILE_URL = "/private/files/offer.pdf"
ON_LEAD = {"reference_doctype": "CRM Lead", "reference_docname": LEAD}

# Every key that the template dialog of CRM 16.10 reads.
PAGE_TEMPLATE_KEYS = {
	"name",
	"template_label",
	"template_name",
	"language",
	"header_text",
	"message",
	"footer",
	"buttons",
}


class FakeLead:
	"""A lead with the methods of `Document` that this app uses."""

	doctype = "CRM Lead"

	def __init__(self, **values):
		self.values = values

	def get(self, fieldname):
		return self.values.get(fieldname)

	def get_formatted(self, fieldname):
		return str(self.values.get(fieldname) or "")


def make_sendable(minute=0, **extra):
	"""An approved `WhatsApp Templates` row for leads, from the account that sends."""
	base = {
		"modified": at(minute),
		"actual_name": None,
		"language_code": "en",
		"status": "APPROVED",
		"for_doctype": "CRM Lead",
		"whatsapp_account": "Main",
		"sample_values": None,
		"field_names": None,
	}
	return make_template(**{**base, **extra})


class SendTestCase(ChatTestCase):
	"""A site with one active account, one lead and its owner."""

	def setUp(self):
		super().setUp()
		for module in ("chat_send", "template_params"):
			patcher = patch(f"whatsapp_standalone.{module}.frappe", new=self.frappe)
			patcher.start()
			self.addCleanup(patcher.stop)

		self.frappe.db.exists.side_effect = lambda doctype, name: self.tables.get_value(doctype, name, "name")
		self.tables["DocType"] = [{"name": "WhatsApp Account"}]
		self.tables["WhatsApp Account"] = [ACCOUNT]
		self.tables["User"] = [{"name": OWNER, "full_name": "Ravi Kumar"}]
		self.frappe.get_doc.return_value = FakeLead(lead_name="Asha", lead_owner=OWNER)
		self.frappe.get_meta.return_value.get_field = {
			"lead_name": types.SimpleNamespace(fieldtype="Data", options=None),
			"lead_owner": types.SimpleNamespace(fieldtype="Link", options="User"),
		}.get


class TestIsWhatsappEnabled(SendTestCase):
	def test_enabled_needs_an_active_default_outgoing_account(self):
		self.assertIs(is_whatsapp_enabled(), True)

		for change in ({"is_default_outgoing": 0}, {"status": "Inactive"}):
			with self.subTest(change=change):
				self.tables["WhatsApp Account"] = [{**ACCOUNT, **change}]
				self.assertIs(is_whatsapp_enabled(), False)

	def test_site_without_frappe_whatsapp(self):
		self.tables["DocType"] = []
		self.tables["WhatsApp Account"] = None  # A query on a table that is not there raises.

		self.assertIs(is_whatsapp_enabled(), False)


class TestGetConversation(SendTestCase):
	def test_conversation_returns_the_account_name_only(self):
		self.assertEqual(get_conversation("CRM Lead", LEAD, CUSTOMER), {"account": "Main"})

		self.tables["WhatsApp Account"] = []
		self.assertEqual(get_conversation("CRM Lead", LEAD, CUSTOMER), {"account": None})

	def test_conversation_needs_access(self):
		with self.assertRaises(frappe.ValidationError):
			get_conversation("User", "Administrator", CUSTOMER)
		for guard in (self.validate_access, self.frappe.has_permission):
			with self.subTest(guard=guard):
				guard.side_effect = frappe.PermissionError
				with self.assertRaises(frappe.PermissionError):
					get_conversation("CRM Lead", LEAD, CUSTOMER)
				guard.side_effect = None


class TestGetSendableTemplates(SendTestCase):
	def test_only_sendable_templates(self):
		self.tables["WhatsApp Templates"] = [
			make_sendable(1, name="old"),
			make_sendable(3, name="new"),
			make_sendable(2, name="for-every-doctype", for_doctype=None, whatsapp_account=None),
			make_sendable(4, name="pending", status="PENDING"),
			make_sendable(4, name="rejected", status="REJECTED"),
			make_sendable(4, name="for-deals", for_doctype="CRM Deal"),
			make_sendable(4, name="of-another-account", whatsapp_account="Second"),
		]

		templates = get_sendable_templates("CRM Lead", LEAD)

		self.assertEqual([row["name"] for row in templates], ["new", "for-every-doctype", "old"])

	def test_template_shows_the_values_of_the_lead(self):
		self.tables["WhatsApp Templates"] = [
			make_sendable(
				2,
				name="fields",
				template="Hi {{1}}, I am {{2}}",
				sample_values="Name,Owner",
				field_names="lead_name, lead_owner",
			),
			make_sendable(1, name="samples", template="Hi {{1}}", sample_values="lead_name"),
			make_sendable(0, name="no-samples", template="Hi {{1}}", field_names="lead_name"),
		]

		texts = [row["message"] for row in get_sendable_templates("CRM Lead", LEAD)]

		# Without sample values `frappe_whatsapp` sends no values, so the preview shows none.
		self.assertEqual(texts, ["Hi Asha, I am Ravi Kumar", "Hi Asha", "Hi {{1}}"])

	def test_template_keys(self):
		self.tables["WhatsApp Templates"] = [
			make_sendable(actual_name="welcome_v2", header="Hello", footer="Bye", language_code="en_US")
		]
		self.tables["WhatsApp Button"] = [
			{
				"parent": "welcome-en",
				"parenttype": "WhatsApp Templates",
				"idx": 1,
				"button_type": "Quick Reply",
				"button_label": "Yes",
			}
		]

		(template,) = get_sendable_templates("CRM Lead", LEAD)

		self.assertEqual(
			template,
			{
				"name": "welcome-en",
				"template_label": "welcome",
				"template_name": "welcome_v2",
				"language": "en_US",
				"header_text": "Hello",
				"message": "Welcome text",
				"footer": "Bye",
				"buttons": [
					{"button_type": "Quick Reply", "button_text": "Yes", "url": "", "phone_number": ""}
				],
			},
		)
		self.assertEqual(set(template), PAGE_TEMPLATE_KEYS)

	def test_no_lead_name(self):
		self.tables["WhatsApp Templates"] = [
			make_sendable(template="Hi {{1}}", sample_values="Name", field_names="lead_name")
		]

		(template,) = get_sendable_templates("CRM Lead")

		self.assertEqual(template["message"], "Hi {{1}}")

	def test_templates_need_access(self):
		self.frappe.has_permission.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			get_sendable_templates("CRM Lead", LEAD)

		self.validate_access.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			get_sendable_templates("CRM Lead")

	def test_no_template_and_no_account(self):
		self.assertEqual(get_sendable_templates("CRM Lead", LEAD), [])

		self.tables["WhatsApp Account"] = []
		self.tables["WhatsApp Templates"] = [make_sendable()]
		self.assertEqual(get_sendable_templates("CRM Lead", LEAD), [])

	def test_number_of_queries_does_not_grow_with_the_templates(self):
		def count_queries(size):
			self.tables["WhatsApp Templates"] = [
				make_sendable(index, name=f"t{index}", sample_values="Owner", field_names="lead_owner")
				for index in range(size)
			]
			self.frappe.get_all.reset_mock()
			self.frappe.db.get_value.reset_mock()
			self.assertEqual(len(get_sendable_templates("CRM Lead", LEAD)), size)
			return self.frappe.get_all.call_count + self.frappe.db.get_value.call_count

		self.assertEqual(count_queries(1), count_queries(8))


class FakeMessage:
	"""A new `WhatsApp Message`. Its insert is where `frappe_whatsapp` sends."""

	name = "MSG-NEW"

	def __init__(self, values, test):
		self.values = values
		self.test = test

	def insert(self, **options):
		if self.test.meta_error:
			raise self.test.meta_error
		self.test.sent.append((self.values, options))


class SendCallTestCase(SendTestCase):
	"""Records what is sent. Meta accepts it, unless `meta_error` is set."""

	def setUp(self):
		super().setUp()
		patcher = patch("whatsapp_standalone.media_files.frappe", new=self.frappe)
		patcher.start()
		self.addCleanup(patcher.stop)
		for error in ("DoesNotExistError", "PermissionError"):
			setattr(self.frappe, error, getattr(frappe, error))

		self.sent = []
		self.meta_error = None
		self.frappe.get_doc.side_effect = self.fake_get_doc
		self.tables["CRM Lead"] = [{"name": LEAD}]
		self.tables["CRM Deal"] = [{"name": DEAL}]
		self.tables["File"] = [{"name": "FILE-1", "file_url": FILE_URL, "creation": at(0)}]
		self.tables["WhatsApp Message"] = [make_incoming(name="ASKED"), make_msg(name="ANSWERED")]
		self.tables["WhatsApp Templates"] = [make_sendable(), make_sendable(name="old", status="PAUSED")]

	def fake_get_doc(self, source, name=None):
		"""Return a new message for a dict, else a record with the fields of its row."""
		if isinstance(source, dict):
			return FakeMessage(source, self)
		(row,) = (row for row in self.tables[source] if row["name"] == name)
		return types.SimpleNamespace(**row)

	def assert_sent(self, **values):
		"""Check that one message was saved, with exactly these values besides the usual ones."""
		usual = {
			"doctype": "WhatsApp Message",
			"type": "Outgoing",
			"message_type": "Manual",
			"content_type": "text",
			"to": CUSTOMER,
			"reference_doctype": "CRM Lead",
			"reference_name": LEAD,
		}
		self.assertEqual(self.sent, [({**usual, **values}, {"ignore_permissions": True})])
		self.sent.clear()

	def assert_refused(self, error, text, call, *args, **kwargs):
		"""Check that `call` raises exactly this error, and that nothing was sent."""
		with self.assertRaises(error) as raised:
			call(*args, **kwargs)
		self.assertIs(type(raised.exception), error)
		if text is not None:
			self.assertEqual(str(raised.exception), text)
		self.assertEqual(self.sent, [])


class TestSendMessage(SendCallTestCase):
	def test_text(self):
		name = send_message(to=CUSTOMER, message="Hello", account="Another", **ON_LEAD)

		self.assertEqual(name, "MSG-NEW")
		self.assert_sent(message="Hello")

	def test_empty_message(self):
		for message in ("", "  \n", None):
			with self.subTest(message=message):
				self.assert_refused(
					frappe.ValidationError,
					"Cannot send an empty message.",
					send_message,
					to=CUSTOMER,
					message=message,
					**ON_LEAD,
				)

	def test_file(self):
		for content_type in ("image", "video", "audio", "document"):
			# Without a caption the text stays empty. The address of the file is not a text.
			for caption in ("Our offer", ""):
				with self.subTest(content_type=content_type, caption=caption):
					send_message(CUSTOMER, caption, FILE_URL, content_type, **ON_LEAD)
					self.assert_sent(content_type=content_type, attach=FILE_URL, message=caption)

		for content_type in ("text", "flow", "", None):
			with self.subTest(content_type=content_type):
				self.assert_refused(
					frappe.ValidationError,
					f"Unsupported file type: {content_type}",
					send_message,
					CUSTOMER,
					"Our offer",
					FILE_URL,
					content_type,
					**ON_LEAD,
				)

	def test_type_of_a_text_is_always_text(self):
		send_message(CUSTOMER, "Hello", content_type="image", **ON_LEAD)

		self.assert_sent(message="Hello")

	def test_file_that_is_missing_or_not_readable(self):
		def send(url):
			return send_message(CUSTOMER, "", url, "document", **ON_LEAD)

		missing = "/private/files/x.pdf"
		error = "No File found for attachment '{0}'."
		self.assert_refused(frappe.DoesNotExistError, error.format(missing), send, missing)

		self.frappe.has_permission.side_effect = lambda doctype, *args, **kwargs: doctype != "File"
		self.assert_refused(frappe.DoesNotExistError, error.format(FILE_URL), send, FILE_URL)

	def test_no_reference_or_no_permission(self):
		for reference in ((None, None), ("CRM Lead", None), ("CRM Lead", ""), ("User", "Administrator")):
			with self.subTest(reference=reference):
				self.assert_refused(
					frappe.ValidationError,
					"WhatsApp chats belong to a lead or a deal.",
					send_message,
					to=CUSTOMER,
					message="Hello",
					reference_doctype=reference[0],
					reference_docname=reference[1],
				)
		for guard in (self.validate_access, self.frappe.has_permission):
			with self.subTest(guard=guard):
				guard.side_effect = frappe.PermissionError
				self.assert_refused(frappe.PermissionError, None, send_message, CUSTOMER, "Hello", **ON_LEAD)
				guard.side_effect = None

	def test_reply(self):
		for target in ("ASKED", "ANSWERED"):
			with self.subTest(target=target):
				send_message(CUSTOMER, "Yes", reply_to=target, **ON_LEAD)
				self.assert_sent(message="Yes", is_reply=1, reply_to_message_id="wamid.1")

		send_message(CUSTOMER, "", FILE_URL, "image", reply_to="ASKED", **ON_LEAD)
		self.assert_sent(
			content_type="image", attach=FILE_URL, message="", is_reply=1, reply_to_message_id="wamid.1"
		)

	def test_reply_goes_to_the_number_of_the_quoted_message(self):
		self.tables["WhatsApp Message"] = [make_incoming(name="OLD", **{"from": f"+{OTHER_CUSTOMER}"})]

		send_message(CUSTOMER, "Yes", reply_to="OLD", **ON_LEAD)

		self.assert_sent(message="Yes", is_reply=1, reply_to_message_id="wamid.1", to=OTHER_CUSTOMER)


class TestReactToMessage(SendCallTestCase):
	def test_reaction(self):
		self.tables["WhatsApp Message"] = [
			make_incoming(name="ASKED", reference_doctype="CRM Deal", reference_name=DEAL),
			make_msg(name="ANSWERED", to="+91 98765-43210", message_id="wamid.2"),
		]

		self.assertEqual(react_to_message("ASKED", "👍"), "MSG-NEW")
		self.assert_sent(
			content_type="reaction",
			message="👍",
			reply_to_message_id="wamid.1",
			reference_doctype="CRM Deal",
			reference_name=DEAL,
		)
		react_to_message("ANSWERED", "")
		self.assert_sent(content_type="reaction", message="", reply_to_message_id="wamid.2")

	def test_reaction_needs_a_sales_role(self):
		self.validate_access.side_effect = frappe.PermissionError

		self.assert_refused(frappe.PermissionError, None, react_to_message, "ASKED", "👍")
		self.frappe.db.get_value.assert_not_called()


class TestTargetOfReplyAndReaction(SendCallTestCase):
	def assert_target_refused(self, error, text):
		"""Check that a reply and a reaction to the message `ASKED` both give this error."""
		calls = {
			"reply to": lambda: send_message(CUSTOMER, "Yes", reply_to="ASKED", **ON_LEAD),
			"react to": lambda: react_to_message("ASKED", "👍"),
		}
		for action, call in calls.items():
			with self.subTest(action=action):
				self.assert_refused(error, text.format(action), call)

	def test_missing_target(self):
		self.tables["WhatsApp Message"] = []

		self.assert_target_refused(frappe.DoesNotExistError, "Referenced WhatsApp message does not exist.")

	def test_target_that_the_user_may_not_read(self):
		text = "Not permitted to access the referenced WhatsApp message."
		self.frappe.permissions.has_permission.return_value = False
		self.assert_target_refused(frappe.PermissionError, text)

		self.frappe.permissions.has_permission.return_value = True
		for reference in ((None, None), ("CRM Lead", None), ("Supplier", "SUP-1"), ("CRM Lead", "DELETED")):
			with self.subTest(reference=reference):
				self.tables["WhatsApp Message"] = [
					make_incoming(name="ASKED", reference_doctype=reference[0], reference_name=reference[1])
				]
				self.assert_target_refused(frappe.PermissionError, text)

	def test_target_without_a_whatsapp_id(self):
		for status, shown in (("Failed", "Failed"), (None, "Pending"), ("", "Pending")):
			with self.subTest(status=status):
				self.tables["WhatsApp Message"] = [make_msg(name="ASKED", message_id=None, status=status)]
				self.assert_target_refused(
					frappe.ValidationError,
					"Cannot {0} message ASKED: WhatsApp has not acknowledged it yet (status " + shown + ").",
				)


class TestSendTemplate(SendCallTestCase):
	def test_template(self):
		self.assertEqual(send_template("welcome-en", CUSTOMER, account="Another", **ON_LEAD), "MSG-NEW")

		self.assert_sent(
			message_type="Template", use_template=1, template="welcome-en", message="Template message"
		)

	def test_template_outside_the_list(self):
		for template in ("old", "deleted", ""):
			with self.subTest(template=template):
				self.assert_refused(
					frappe.ValidationError,
					"This template cannot be sent from here.",
					send_template,
					template,
					CUSTOMER,
					**ON_LEAD,
				)

	def test_template_needs_access(self):
		self.assert_refused(
			frappe.ValidationError,
			"WhatsApp chats belong to a lead or a deal.",
			send_template,
			"welcome-en",
			CUSTOMER,
		)
		self.frappe.has_permission.side_effect = frappe.PermissionError
		self.assert_refused(frappe.PermissionError, None, send_template, "welcome-en", CUSTOMER, **ON_LEAD)


class TestEverySend(SendCallTestCase):
	def test_error_of_meta_reaches_the_user(self):
		self.meta_error = frappe.ValidationError("Failed to send message Re-engagement message")

		for call in (
			lambda: send_message(CUSTOMER, "Hello", **ON_LEAD),
			lambda: react_to_message("ASKED", "👍"),
			lambda: send_template("welcome-en", CUSTOMER, **ON_LEAD),
		):
			self.assert_refused(frappe.ValidationError, str(self.meta_error), call)

	def test_only_a_post_request_can_send(self):
		for call in (send_message, react_to_message, send_template):
			with self.subTest(call=call.__name__):
				self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[call], ("POST",))
