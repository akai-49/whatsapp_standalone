"""Tests for WhatsApp template deletion and sync reconciliation."""

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

from whatsapp_standalone import hooks
from whatsapp_standalone.template_sync import (
	WhatsAppTemplatesDeletionMixin,
	_get_remote_templates,
	_sync_account_templates,
	fetch,
)


class FakeTemplateDocument:
	"""Stand-in template document supporting the fields used by the sync mapper."""

	def __init__(self):
		self.buttons = []

	def set(self, fieldname, value):
		setattr(self, fieldname, value)

	def append(self, fieldname, value):
		getattr(self, fieldname).append(SimpleNamespace(**value))


class FieldStub:
	"""Query-builder column stand-in: `column == value` returns a comparable predicate tuple."""

	def __init__(self, name):
		self.name = name

	def __eq__(self, other):
		if isinstance(other, FieldStub):
			return self is other
		return ("eq", self.name, other)

	def __hash__(self):
		return hash(self.name)


class FakeLinkExistsError(Exception):
	"""Stand-in for Frappe's LinkExistsError."""


class TestTemplateDeletion(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.template_sync.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)
		request_patcher = patch("whatsapp_standalone.template_sync.make_request")
		self.make_request = request_patcher.start()
		self.addCleanup(request_patcher.stop)
		linked_patcher = patch("whatsapp_standalone.template_sync.get_linked_docs", return_value=[])
		self.get_linked_docs = linked_patcher.start()
		self.addCleanup(linked_patcher.stop)
		dynamic_patcher = patch(
			"whatsapp_standalone.template_sync.get_dynamic_linked_docs", create=True, return_value=[]
		)
		self.get_dynamic_linked_docs = dynamic_patcher.start()
		self.addCleanup(dynamic_patcher.stop)
		self.frappe.db.exists.return_value = None
		self.account = SimpleNamespace(
			url="https://graph.facebook.com",
			version="v23.0",
			business_id="waba-123",
		)
		self.account.get_password = lambda field: "token-123"
		self.frappe.get_doc.return_value = self.account
		self.doc = SimpleNamespace(
			whatsapp_account="WABA Account",
			actual_name="edu_school_brochure",
			template_name="edu_school_brochure",
			id="template-123",
		)

	def test_delete_request_uses_template_name(self):
		self.make_request.return_value = {"success": True}

		WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		args = self.make_request.call_args.args
		self.assertEqual(args[0], "DELETE")
		self.assertIn("name=edu_school_brochure", args[1])
		self.assertNotIn("hsm_id=", args[1])

	def test_pending_deletion_skips_meta_request(self):
		for status in ("PENDING_DELETION", "pending_deletion", " PENDING_DELETION "):
			with self.subTest(status=status):
				self.doc.status = status

				WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

				self.make_request.assert_not_called()
				self.frappe.get_doc.assert_not_called()
				self.make_request.reset_mock()
				self.frappe.get_doc.reset_mock()

	def test_delete_success_false_surfaces_meta_error(self):
		self.make_request.return_value = {
			"success": False,
			"error": {"error_user_msg": "Template cannot be deleted"},
		}

		WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.frappe.throw.assert_called_once()
		self.assertEqual(
			self.frappe.throw.call_args.args[0],
			"Template cannot be deleted",
		)

	def test_ambiguous_delete_response_does_not_silently_succeed(self):
		self.make_request.return_value = {}

		WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.frappe.throw.assert_called_once()

	def test_already_deleted_template_is_allowed_locally(self):
		def raise_not_found(*args, **kwargs):
			self.frappe.flags.integration_request = SimpleNamespace(
				json=lambda: {"error": {"error_user_title": "Message Template Not Found"}}
			)
			raise RuntimeError("DELETE failed")

		self.make_request.side_effect = raise_not_found

		WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.frappe.throw.assert_not_called()

	def test_stale_not_found_response_does_not_hide_current_request_failure(self):
		self.frappe.flags.integration_request = SimpleNamespace(
			json=lambda: {"error": {"error_user_title": "Message Template Not Found"}}
		)
		self.make_request.side_effect = RuntimeError("Connection failed")

		def raise_frappe_error(message, **kwargs):
			raise RuntimeError(message)

		self.frappe.throw.side_effect = raise_frappe_error

		with self.assertRaisesRegex(RuntimeError, "Connection failed"):
			WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.frappe.throw.assert_called_once()
		self.assertIsNone(self.frappe.flags.integration_request)

	def test_not_found_error_response_is_idempotent(self):
		self.make_request.return_value = {
			"success": False,
			"error": {"error_user_title": "Message Template Not Found"},
		}

		WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.frappe.throw.assert_not_called()

	def test_missing_account_token_blocks_deletion(self):
		self.account.get_password = lambda field: None
		self.frappe.throw.side_effect = RuntimeError

		with self.assertRaises(RuntimeError):
			WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.frappe.throw.assert_called_once_with("WhatsApp Account access token is missing")

	def test_sync_delete_flag_skips_remote_request(self):
		self.doc.flags = SimpleNamespace(skip_meta_template_delete=True)

		WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.make_request.assert_not_called()
		self.frappe.get_doc.assert_not_called()


class TestTemplateArchiveOnDelete(unittest.TestCase):
	"""Tests for archiving linked messages and checking non-message blockers on delete."""

	def setUp(self):
		patcher = patch("whatsapp_standalone.template_sync.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)
		archive_patcher = patch("whatsapp_standalone.template_archive.frappe", new=self.frappe)
		archive_patcher.start()
		self.addCleanup(archive_patcher.stop)
		request_patcher = patch("whatsapp_standalone.template_sync.make_request")
		self.make_request = request_patcher.start()
		self.addCleanup(request_patcher.stop)
		linked_patcher = patch("whatsapp_standalone.template_sync.get_linked_docs", create=True, return_value=[])
		self.get_linked_docs = linked_patcher.start()
		self.addCleanup(linked_patcher.stop)
		dynamic_patcher = patch(
			"whatsapp_standalone.template_sync.get_dynamic_linked_docs", create=True, return_value=[]
		)
		self.get_dynamic_linked_docs = dynamic_patcher.start()
		self.addCleanup(dynamic_patcher.stop)

		self.frappe.LinkExistsError = FakeLinkExistsError
		self.frappe.utils.now_datetime.return_value = datetime(2026, 12, 18, 12, 0, 0)
		self.frappe.session.user = "Administrator"
		self.frappe.db.exists.return_value = None

		self.account = SimpleNamespace(
			url="https://graph.facebook.com",
			version="v23.0",
			business_id="waba-123",
		)
		self.account.get_password = lambda field: "token-123"

		doc_data = {
			"doctype": "WhatsApp Templates",
			"name": "edu_school_brochure-en",
			"whatsapp_account": "WABA Account",
			"actual_name": "edu_school_brochure",
			"template_name": "edu_school_brochure",
			"language_code": "en",
			"category": "UTILITY",
			"status": "APPROVED",
			"id": "template-123",
			"template": "Hello {{1}}",
		}
		self.doc = SimpleNamespace(**doc_data)
		self.doc.as_dict = lambda: dict(doc_data)

		self.table = SimpleNamespace(
			template=FieldStub("template"),
			template_archive=FieldStub("template_archive"),
		)
		self.frappe.qb.DocType.return_value = self.table
		self.update_chain = MagicMock()
		self.update_chain.set.return_value = self.update_chain
		self.update_chain.where.return_value = self.update_chain
		self.frappe.qb.update.return_value = self.update_chain

	def test_linked_messages_are_archived_and_detached(self):
		self.get_linked_docs.return_value = [
			{"doc": self.doc.name, "reference_doctype": "WhatsApp Message", "reference_docname": "MSG-1"}
		]
		self.frappe.db.exists.return_value = "MSG-1"
		archive_doc = SimpleNamespace(name="ARCH-001")
		archive_to_insert = MagicMock()
		archive_to_insert.insert.return_value = archive_doc
		self.frappe.get_doc.side_effect = [self.account, archive_to_insert]
		self.make_request.return_value = {"success": True}

		WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		archive_payload = self.frappe.get_doc.call_args_list[1].args[0]
		self.assertEqual(archive_payload["doctype"], "WhatsApp Template Archive")
		self.assertEqual(archive_payload["template_name"], "edu_school_brochure")
		archive_to_insert.insert.assert_called_once_with(ignore_permissions=True)
		self.frappe.qb.update.assert_called_once_with(self.table)
		self.assertEqual(
			self.update_chain.set.call_args_list,
			[
				call(self.table.template, None),
				call(self.table.template_archive, "ARCH-001"),
			],
		)
		self.update_chain.where.assert_called_once_with(("eq", "template", self.doc.name))
		self.update_chain.run.assert_called_once()

	def test_no_messages_creates_no_archive(self):
		self.frappe.get_doc.return_value = self.account
		self.make_request.return_value = {"success": True}

		WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.assertEqual(self.frappe.get_doc.call_count, 1)
		self.frappe.qb.update.assert_not_called()

	def test_notification_link_blocks_before_any_meta_call(self):
		self.get_linked_docs.return_value = [
			{"doc": self.doc.name, "reference_doctype": "WhatsApp Message", "reference_docname": "MSG-1"},
			{"doc": self.doc.name, "reference_doctype": "WhatsApp Notification", "reference_docname": "Notify Lead"},
		]
		self.frappe.db.exists.return_value = "MSG-1"
		self.frappe.throw.side_effect = lambda msg, exc=None, **kw: (_ for _ in ()).throw(
			(exc or RuntimeError)(msg)
		)

		with self.assertRaises(FakeLinkExistsError) as ctx:
			WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.assertIn("WhatsApp Notification", str(ctx.exception))
		self.assertIn("Notify Lead", str(ctx.exception))
		self.assertEqual(self.frappe.throw.call_args.kwargs.get("exc"), FakeLinkExistsError)
		self.make_request.assert_not_called()
		self.frappe.get_doc.assert_not_called()
		self.frappe.qb.update.assert_not_called()

	def test_dynamic_link_blocks_before_any_meta_call(self):
		self.get_dynamic_linked_docs.return_value = [
			{"doc": self.doc.name, "reference_doctype": "ToDo", "reference_docname": "TODO-1"}
		]
		self.frappe.db.exists.return_value = "MSG-1"
		self.frappe.throw.side_effect = lambda msg, exc=None, **kw: (_ for _ in ()).throw(
			(exc or RuntimeError)(msg)
		)

		with self.assertRaises(FakeLinkExistsError) as ctx:
			WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.assertIn("TODO-1", str(ctx.exception))
		self.make_request.assert_not_called()
		self.frappe.qb.update.assert_not_called()

	def test_meta_failure_leaves_messages_linked_and_no_archive(self):
		self.get_linked_docs.return_value = [
			{"doc": self.doc.name, "reference_doctype": "WhatsApp Message", "reference_docname": "MSG-1"}
		]
		self.frappe.db.exists.return_value = "MSG-1"
		self.frappe.get_doc.return_value = self.account
		self.make_request.return_value = {
			"success": False,
			"error": {"error_user_msg": "Meta rejected delete"},
		}
		self.frappe.throw.side_effect = RuntimeError("Meta rejected delete")

		with self.assertRaises(RuntimeError):
			WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.assertEqual(self.frappe.get_doc.call_count, 1)
		self.frappe.qb.update.assert_not_called()

	def test_template_not_found_still_archives(self):
		self.frappe.db.exists.return_value = "MSG-1"
		archive_doc = SimpleNamespace(name="ARCH-404")
		archive_to_insert = MagicMock()
		archive_to_insert.insert.return_value = archive_doc
		self.frappe.get_doc.side_effect = [self.account, archive_to_insert]
		self.make_request.return_value = {
			"success": False,
			"error": {"error_user_title": "Message Template Not Found"},
		}

		WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.frappe.throw.assert_not_called()
		archive_to_insert.insert.assert_called_once_with(ignore_permissions=True)
		self.update_chain.run.assert_called_once()

	def test_pending_deletion_archives_without_meta_call(self):
		self.doc.status = "PENDING_DELETION"
		self.frappe.db.exists.return_value = "MSG-1"
		archive_doc = SimpleNamespace(name="ARCH-PEND")
		archive_to_insert = MagicMock()
		archive_to_insert.insert.return_value = archive_doc
		self.frappe.get_doc.return_value = archive_to_insert

		WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.make_request.assert_not_called()
		archive_to_insert.insert.assert_called_once_with(ignore_permissions=True)
		self.update_chain.run.assert_called_once()

	def test_sync_cleanup_flag_archives_without_meta_call(self):
		self.doc.flags = SimpleNamespace(skip_meta_template_delete=True)
		self.frappe.db.exists.return_value = "MSG-1"
		archive_doc = SimpleNamespace(name="ARCH-SYNC")
		archive_to_insert = MagicMock()
		archive_to_insert.insert.return_value = archive_doc
		self.frappe.get_doc.return_value = archive_to_insert

		WhatsAppTemplatesDeletionMixin.on_trash(self.doc)

		self.make_request.assert_not_called()
		archive_to_insert.insert.assert_called_once_with(ignore_permissions=True)
		self.update_chain.run.assert_called_once()

	def test_detach_does_not_touch_modified(self):
		from whatsapp_standalone.template_sync import _archive_and_detach_messages

		self.frappe.db.exists.return_value = "MSG-1"
		archive_doc = SimpleNamespace(name="ARCH-MOD")
		archive_to_insert = MagicMock()
		archive_to_insert.insert.return_value = archive_doc
		self.frappe.get_doc.return_value = archive_to_insert

		result = _archive_and_detach_messages(self.doc)

		self.assertEqual(result, "ARCH-MOD")
		self.frappe.db.set_value.assert_not_called()
		updated_columns = [c.args[0] for c in self.update_chain.set.call_args_list]
		self.assertEqual(updated_columns, [self.table.template, self.table.template_archive])


class TestTemplateSync(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.template_sync.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)
		request_patcher = patch("whatsapp_standalone.template_sync.make_request")
		self.make_request = request_patcher.start()
		self.addCleanup(request_patcher.stop)
		linked_patcher = patch("whatsapp_standalone.template_sync.get_linked_docs", return_value=[])
		self.get_linked_docs = linked_patcher.start()
		self.addCleanup(linked_patcher.stop)
		dynamic_patcher = patch(
			"whatsapp_standalone.template_sync.get_dynamic_linked_docs", create=True, return_value=[]
		)
		self.get_dynamic_linked_docs = dynamic_patcher.start()
		self.addCleanup(dynamic_patcher.stop)
		self.frappe.db.exists.return_value = None
		self.account = SimpleNamespace(
			name="WABA Account",
			url="https://graph.facebook.com",
			version="v23.0",
			business_id="waba-123",
		)
		self.account.get_password = lambda field: "token-123"
		self.frappe.get_doc.return_value = self.account
		self.frappe.has_permission.return_value = True
		self.frappe.LinkExistsError = FakeLinkExistsError

	def test_fetch_rejects_user_without_required_permission_before_sync(self):
		self.frappe.has_permission.side_effect = [True, PermissionError("permission denied")]

		with self.assertRaises(PermissionError):
			fetch()

		self.frappe.has_permission.assert_has_calls(
			[
				call("WhatsApp Account", "read", throw=True),
				call("WhatsApp Templates", "read", throw=True),
			]
		)
		self.frappe.get_list.assert_not_called()
		self.make_request.assert_not_called()
		self.frappe.delete_doc.assert_not_called()

	def test_fetch_uses_one_paginated_listing_for_sync_and_cleanup(self):
		self.frappe.get_list.side_effect = [
			[self.account],
			[],
		]
		self.frappe.get_doc.side_effect = [
			self.account,
			FakeTemplateDocument(),
			FakeTemplateDocument(),
		]
		self.make_request.side_effect = [
			{
				"data": [remote_template("page_one")],
				"paging": {
					"next": "https://graph.facebook.com/v23.0/waba-123/message_templates?after=cursor"
				},
			},
			{"data": [remote_template("page_two")]},
		]
		template_doc = FakeTemplateDocument()
		self.frappe.new_doc.return_value = template_doc

		with patch(
			"frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates.upsert_doc_without_hooks"
		) as upsert:
			result = fetch()

		self.assertEqual(result, "Successfully fetched templates from meta")
		self.assertEqual(self.make_request.call_count, 2)
		self.assertEqual(upsert.call_count, 2)
		self.assertEqual(self.frappe.get_list.call_count, 2)
		self.frappe.has_permission.assert_has_calls(
			[
				call("WhatsApp Account", "read", throw=True),
				call("WhatsApp Templates", "read", throw=True),
				call("WhatsApp Templates", "create", throw=True),
				call("WhatsApp Templates", "write", throw=True),
				call("WhatsApp Templates", "delete", throw=True),
			]
		)

	def test_missing_or_none_pagination_cursor_ends_listing(self):
		for paging in ({}, {"next": None}):
			with self.subTest(paging=paging):
				self.make_request.return_value = {
					"data": [remote_template("page_one")],
					"paging": paging,
				}

				templates = _get_remote_templates(self.account)

				self.assertEqual([template["name"] for template in templates], ["page_one"])

	def test_invalid_falsey_pagination_cursors_are_rejected(self):
		self.frappe.throw.side_effect = RuntimeError

		for cursor in ("", [], False, 0):
			with self.subTest(cursor=cursor):
				self.make_request.return_value = {
					"data": [remote_template("page_one")],
					"paging": {"next": cursor},
				}

				with self.assertRaises(RuntimeError):
					_get_remote_templates(self.account)

	def test_malformed_pagination_prevents_fetch_reconciliation(self):
		self.frappe.get_list.side_effect = [[self.account], []]
		self.make_request.return_value = {
			"data": [remote_template("page_one")],
			"paging": {"next": []},
		}
		self.frappe.throw.side_effect = RuntimeError

		with patch(
			"frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates.upsert_doc_without_hooks"
		) as upsert:
			with self.assertRaises(RuntimeError):
				fetch()

		self.assertEqual(self.frappe.get_list.call_count, 1)
		self.frappe.delete_doc.assert_not_called()
		self.frappe.new_doc.assert_not_called()
		upsert.assert_not_called()

	def test_component_mapping_is_preserved_in_standalone_sync(self):
		self.frappe.get_list.return_value = []
		template_doc = FakeTemplateDocument()
		self.frappe.new_doc.return_value = template_doc
		template = remote_template(
			"edu_school_brochure",
			components=[
				{"type": "HEADER", "format": "TEXT", "text": "School brochure"},
				{"type": "BODY", "text": "Hello {{1}}", "example": {"body_text": [["Alex"]]}},
				{"type": "FOOTER", "text": "Walue.ai"},
				{
					"type": "BUTTONS",
					"buttons": [
						{
							"type": "URL",
							"text": "Visit website",
							"url": "https://walue.ai/{{1}}",
							"example": ["schools"],
						},
						{"type": "PHONE_NUMBER", "text": "Call", "phone_number": "+910000000000"},
						{"type": "QUICK_REPLY", "text": "Reply"},
					],
				},
			],
		)

		with patch(
			"frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates.upsert_doc_without_hooks"
		) as upsert:
			_sync_account_templates(self.account, [template])

		self.assertEqual(template_doc.header_type, "TEXT")
		self.assertEqual(template_doc.header, "School brochure")
		self.assertEqual(template_doc.template, "Hello {{1}}")
		self.assertEqual(template_doc.sample_values, "Alex")
		self.assertEqual(template_doc.footer, "Walue.ai")
		self.assertEqual(
			[button.button_type for button in template_doc.buttons],
			["Visit Website", "Call Phone", "Quick Reply"],
		)
		self.assertEqual(template_doc.buttons[0].url_type, "Dynamic")
		self.assertEqual(template_doc.buttons[0].example_url, "schools")
		self.assertEqual(template_doc.buttons[1].phone_number, "+910000000000")
		self.assertEqual(template_doc.whatsapp_account, self.account.name)
		upsert.assert_called_once_with(template_doc, "WhatsApp Button", "buttons")

	def test_language_code_difference_keeps_remote_template_name(self):
		local = SimpleNamespace(
			name="brochure-en",
			actual_name="brochure",
			template_name="brochure",
			language_code="en",
		)
		template_doc = FakeTemplateDocument()
		self.frappe.get_list.return_value = [local]
		self.frappe.get_doc.return_value = template_doc

		with patch(
			"frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates.upsert_doc_without_hooks"
		):
			_sync_account_templates(self.account, [remote_template("brochure", language="en_US")])

		self.assertEqual(template_doc.language_code, "en_US")
		self.frappe.delete_doc.assert_not_called()

	def test_active_language_variant_keeps_name_with_pending_variant(self):
		self.frappe.get_list.return_value = [
			SimpleNamespace(
				name="brochure-en",
				actual_name="brochure",
				template_name="brochure",
				language_code="en",
			)
		]
		self.frappe.get_doc.return_value = FakeTemplateDocument()
		templates = [
			remote_template("brochure", language="en", status="APPROVED"),
			remote_template("brochure", language="fr", status="PENDING_DELETION"),
		]

		with patch(
			"frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates.upsert_doc_without_hooks"
		):
			_sync_account_templates(self.account, templates)

		self.frappe.delete_doc.assert_not_called()

	def test_all_pending_variants_remove_the_local_template(self):
		self.frappe.get_list.return_value = [
			SimpleNamespace(
				name="brochure-en",
				actual_name="brochure",
				template_name="brochure",
				language_code="en",
			)
		]

		_sync_account_templates(
			self.account,
			[
				remote_template("brochure", language="en", status="PENDING_DELETION"),
				remote_template("brochure", language="fr", status="PENDING_DELETION"),
			],
		)

		self.frappe.delete_doc.assert_called_once_with(
			"WhatsApp Templates",
			"brochure-en",
			flags={"skip_meta_template_delete": True},
		)

	def test_same_name_in_other_account_is_not_removed(self):
		other_account = SimpleNamespace(
			name="Other WABA",
			url=self.account.url,
			version=self.account.version,
			business_id="waba-456",
		)
		other_account.get_password = lambda field: "other-token"
		current_local = SimpleNamespace(
			name="brochure-current",
			actual_name="brochure",
			template_name="brochure",
			language_code="en",
		)
		other_local = SimpleNamespace(
			name="brochure-other",
			actual_name="brochure",
			template_name="brochure",
			language_code="en",
		)
		self.frappe.get_list.side_effect = [
			[self.account, other_account],
			[current_local],
			[other_local],
		]
		self.frappe.get_doc.side_effect = [
			self.account,
			other_account,
			FakeTemplateDocument(),
		]
		self.make_request.side_effect = [
			{"data": []},
			{"data": [remote_template("brochure")]},
		]

		with patch(
			"frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates.upsert_doc_without_hooks"
		):
			fetch()

		self.frappe.delete_doc.assert_called_once_with(
			"WhatsApp Templates",
			"brochure-current",
			flags={"skip_meta_template_delete": True},
		)

	def test_linked_template_is_retained_and_warning_is_logged(self):
		self.frappe.get_list.return_value = [
			SimpleNamespace(
				name="linked-template",
				actual_name="linked_template",
				template_name="linked_template",
				language_code="en",
			)
		]
		self.frappe.delete_doc.side_effect = FakeLinkExistsError("template is linked")

		_sync_account_templates(self.account, [])

		self.frappe.delete_doc.assert_called_once_with(
			"WhatsApp Templates",
			"linked-template",
			flags={"skip_meta_template_delete": True},
		)
		self.frappe.logger.assert_called_once_with("whatsapp_standalone")
		self.frappe.logger.return_value.warning.assert_called_once()

	def test_existing_template_requires_document_write_permission(self):
		local = SimpleNamespace(
			name="brochure-en",
			actual_name="brochure",
			template_name="brochure",
			language_code="en",
		)
		self.frappe.get_list.return_value = [local]
		template_doc = FakeTemplateDocument()
		self.frappe.get_doc.return_value = template_doc
		self.frappe.has_permission.side_effect = PermissionError("write denied")

		with patch(
			"frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates.upsert_doc_without_hooks"
		) as upsert:
			with self.assertRaisesRegex(PermissionError, "write denied"):
				_sync_account_templates(self.account, [remote_template("brochure", language="en")])

		self.frappe.has_permission.assert_called_once_with(
			"WhatsApp Templates",
			"write",
			doc=template_doc,
			throw=True,
		)
		upsert.assert_not_called()

	def test_non_link_deletion_error_is_not_suppressed(self):
		self.frappe.get_list.return_value = [
			SimpleNamespace(
				name="stale-template",
				actual_name="stale_template",
				template_name="stale_template",
				language_code="en",
			)
		]
		self.frappe.delete_doc.side_effect = RuntimeError("delete failed")

		with self.assertRaisesRegex(RuntimeError, "delete failed"):
			_sync_account_templates(self.account, [])

	def test_language_selection_is_stable_when_remote_order_changes(self):
		selected_languages = []
		for templates in (
			[remote_template("brochure", language="fr"), remote_template("brochure", language="en")],
			[remote_template("brochure", language="en"), remote_template("brochure", language="fr")],
		):
			self.frappe.get_list.return_value = []
			template_doc = FakeTemplateDocument()
			self.frappe.new_doc.return_value = template_doc

			with patch(
				"frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates.upsert_doc_without_hooks"
			) as upsert:
				_sync_account_templates(self.account, templates)

			selected_languages.append(upsert.call_args.args[0].language_code)

		self.assertEqual(selected_languages, ["en", "en"])

	def test_existing_variant_matches_hyphen_and_underscore_language_codes(self):
		local = SimpleNamespace(
			name="brochure-en",
			actual_name="brochure",
			template_name="brochure",
			language_code="en-GB",
		)
		self.frappe.get_list.return_value = [local]
		template_doc = FakeTemplateDocument()
		self.frappe.get_doc.return_value = template_doc

		with patch(
			"frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates.upsert_doc_without_hooks"
		) as upsert:
			_sync_account_templates(
				self.account,
				[
					remote_template("brochure", language="en_US"),
					remote_template("brochure", language="en_GB"),
				],
			)

		self.assertEqual(upsert.call_count, 1)
		self.assertEqual(template_doc.language_code, "en_GB")

	def test_failed_second_page_does_not_mutate_local_templates(self):
		self.frappe.get_list.return_value = [self.account]
		self.make_request.side_effect = [
			{
				"data": [remote_template("page_one")],
				"paging": {
					"next": "https://graph.facebook.com/v23.0/waba-123/message_templates?after=cursor"
				},
			},
			RuntimeError("Meta unavailable"),
		]
		self.frappe.throw.side_effect = RuntimeError

		with self.assertRaises(RuntimeError):
			fetch()

		self.assertEqual(self.make_request.call_count, 2)
		self.frappe.delete_doc.assert_not_called()
		self.frappe.new_doc.assert_not_called()
		self.assertEqual(self.frappe.get_list.call_count, 1)

	def test_meta_error_for_an_account_is_not_silently_ignored(self):
		self.frappe.get_list.return_value = [self.account]
		self.make_request.side_effect = RuntimeError("Meta unavailable")

		with self.assertRaisesRegex(RuntimeError, "Meta unavailable"):
			fetch()

	def test_template_fetch_override_and_mixin_are_registered(self):
		self.assertIn(
			"whatsapp_standalone.template_sync.WhatsAppTemplatesDeletionMixin",
			hooks.extend_doctype_class["WhatsApp Templates"],
		)
		self.assertEqual(
			hooks.override_whitelisted_methods[
				"frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates.fetch"
			],
			"whatsapp_standalone.template_sync.fetch",
		)


def remote_template(name, language="en", status="APPROVED", components=None):
	"""Build a minimal valid Meta template response for tests."""
	return {
		"name": name,
		"language": language,
		"status": status,
		"category": "UTILITY",
		"id": f"template-{name}-{language}",
		"components": components or [{"type": "BODY", "text": "Requested template"}],
	}
