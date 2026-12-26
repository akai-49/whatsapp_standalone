"""Tests for resolving User link fields in WhatsApp template parameters."""

import types
import unittest
from unittest.mock import MagicMock, patch

from whatsapp_standalone.template_params import populate_template_params


class FakeDoc:
	"""Stand-in `WhatsApp Message` or reference doc with `flags` and `.get()`."""

	def __init__(self, **values):
		self.__dict__.update(values)
		self.flags = types.SimpleNamespace()

	def get(self, key, default=None):
		return self.__dict__.get(key, default)

	def get_formatted(self, key):
		val = self.__dict__.get(key)
		return "" if val is None else str(val)


class TestPopulateTemplateParams(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.template_params.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)

		self.lead = FakeDoc(lead_owner="tester@example.com", first_name="Asha", company="Example Co")
		self.meta = MagicMock()
		self.meta.get_field.side_effect = lambda name: (
			types.SimpleNamespace(fieldtype="Link", options="User")
			if name == "lead_owner"
			else types.SimpleNamespace(fieldtype="Data", options=None)
		)
		self.frappe.get_meta.return_value = self.meta
		self.frappe.get_doc.return_value = self.lead

	def _mock_db(
		self, sample_values="Asha,Owner", field_names="first_name,lead_owner", full_name="Test Owner"
	):
		def get_value(doctype, name, fieldname, as_dict=False):
			if doctype == "WhatsApp Templates":
				return {"sample_values": sample_values, "field_names": field_names}
			if doctype == "User":
				return full_name
			return None

		self.frappe.db.get_value.side_effect = get_value

	def test_user_link_field_gives_users_full_name_and_non_user_keeps_get_formatted(self):
		self._mock_db()
		self.lead.get_formatted = MagicMock(side_effect=lambda k: f"fmt:{self.lead.get(k)}")
		doc = FakeDoc(
			type="Outgoing",
			use_template=1,
			template="welcome_tpl",
			body_param=None,
			reference_doctype="CRM Lead",
			reference_name="CRM-LEAD-1",
		)

		populate_template_params(doc)

		self.assertEqual(
			doc.flags.custom_ref_doc,
			{"first_name": "fmt:Asha", "lead_owner": "Test Owner"},
		)

	def test_empty_user_link_field_gives_same_value_as_get_formatted(self):
		self._mock_db(full_name="Should Not Be Used")
		self.lead.lead_owner = ""
		self.lead.get_formatted = MagicMock(side_effect=lambda k: "" if k == "lead_owner" else "fmt:Asha")
		doc = FakeDoc(
			type="Outgoing",
			use_template=1,
			template="welcome_tpl",
			body_param=None,
			reference_doctype="CRM Lead",
			reference_name="CRM-LEAD-1",
		)

		populate_template_params(doc)

		self.assertEqual(
			doc.flags.custom_ref_doc,
			{"first_name": "fmt:Asha", "lead_owner": ""},
		)

	def test_body_param_or_existing_custom_ref_doc_is_not_changed(self):
		self._mock_db()
		doc_with_body_param = FakeDoc(
			type="Outgoing",
			use_template=1,
			template="welcome_tpl",
			body_param='{"1": "Custom"}',
			reference_doctype="CRM Lead",
			reference_name="CRM-LEAD-1",
		)
		populate_template_params(doc_with_body_param)
		self.assertFalse(hasattr(doc_with_body_param.flags, "custom_ref_doc"))

		existing = {"first_name": "Preset", "lead_owner": "Preset Owner"}
		doc_with_custom = FakeDoc(
			type="Outgoing",
			use_template=1,
			template="welcome_tpl",
			body_param=None,
			reference_doctype="CRM Lead",
			reference_name="CRM-LEAD-1",
		)
		doc_with_custom.flags.custom_ref_doc = existing
		populate_template_params(doc_with_custom)
		self.assertIs(doc_with_custom.flags.custom_ref_doc, existing)

	def test_populates_when_template_set_without_use_template(self):
		self._mock_db()
		doc = FakeDoc(
			type="Outgoing",
			use_template=0,
			template="welcome_tpl",
			body_param=None,
			reference_doctype="CRM Lead",
			reference_name="CRM-LEAD-1",
		)

		populate_template_params(doc)

		self.assertEqual(
			doc.flags.custom_ref_doc,
			{"first_name": "Asha", "lead_owner": "Test Owner"},
		)

	def test_skips_when_message_id_already_set(self):
		self._mock_db()
		doc = FakeDoc(
			type="Outgoing",
			use_template=1,
			template="welcome_tpl",
			message_id="wamid.sent",
			body_param=None,
			reference_doctype="CRM Lead",
			reference_name="CRM-LEAD-1",
		)

		populate_template_params(doc)

		self.assertFalse(hasattr(doc.flags, "custom_ref_doc"))
		self.frappe.db.get_value.assert_not_called()
