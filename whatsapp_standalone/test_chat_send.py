"""Tests for the calls of CRM's WhatsApp chat that open it and that send."""

import types
from unittest.mock import patch

import frappe

from whatsapp_standalone.chat_send import get_conversation, get_sendable_templates, is_whatsapp_enabled
from whatsapp_standalone.test_chat_view import CUSTOMER, LEAD, ChatTestCase, at, make_template

ACCOUNT = {"name": "Main", "status": "Active", "is_default_outgoing": 1}
OWNER = "ravi@example.com"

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
