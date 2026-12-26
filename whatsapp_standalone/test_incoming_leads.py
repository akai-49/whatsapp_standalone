"""Tests for the link between WhatsApp messages and leads. `frappe` is mocked; no site is used.

The lookup of a number runs its real queries, on an SQLite database in memory.
"""

import re
import sqlite3
import unittest
from unittest.mock import MagicMock, patch

from redis.exceptions import ConnectionError as RedisConnectionError

from whatsapp_standalone import hooks
from whatsapp_standalone.incoming_leads import (
	create_lead_for_incoming_message,
	find_record_for,
	link_outgoing_message,
)
from whatsapp_standalone.test_chat_view import at

SITE = "example.test"
NUMBER = "919876543210"
OTHER_NUMBER = "15550001111"
ERROR_TITLE = "WhatsApp lead create failed"
LINK_ERROR_TITLE = "WhatsApp message link failed"
NEW_LEAD_NAME = "CRM-LEAD-NEW"
EXISTING_NAME = "EXISTING"
NAME_MAX_LENGTH = 140


class FakeMessage:
	"""Stand-in `WhatsApp Message`; `from` is a Python keyword, so it is read through `get`."""

	def __init__(self, **values):
		self.__dict__.update(values)

	def get(self, key, default=None):
		return self.__dict__.get(key, default)

	def update(self, values):
		self.__dict__.update(values)


def make_message(sender=NUMBER, message_type="Incoming", profile_name="Asha", **extra):
	return FakeMessage(
		**{"name": "MSG-1", "type": message_type, "from": sender, "profile_name": profile_name, **extra}
	)


def make_outgoing(to=NUMBER, **extra):
	return FakeMessage(**{"name": "MSG-1", "type": "Outgoing", "to": to, **extra})


class SqlTables:
	"""The columns that the number lookup reads, in SQLite, behind the calls of `frappe.db`."""

	def __init__(self):
		self.connection = sqlite3.connect(":memory:")
		self.connection.executescript(
			"""create table `tabCRM Lead` (name, mobile_no, phone);
			create table `tabCRM Deal` (name, mobile_no, phone);
			create table `tabWhatsApp Message`
				(creation, type, `from`, `to`, reference_doctype, reference_name);"""
		)

	def add(self, doctype, **values):
		"""Insert one row."""
		columns = ", ".join(f"`{column}`" for column in values)
		marks = ", ".join("?" for _ in values)
		self.connection.execute(
			f"insert into `tab{doctype}` ({columns}) values ({marks})", tuple(values.values())
		)

	def sql(self, query, values):
		"""Answer like `frappe.db.sql`."""
		return tuple(self.connection.execute(query.replace("%s", "?"), values))

	def exists(self, doctype, name):
		"""Answer like `frappe.db.exists`."""
		return name if self.sql(f"select name from `tab{doctype}` where name = %s", (name,)) else None


class LookupTestCase(unittest.TestCase):
	"""Runs the number lookup on leads, deals and messages in SQLite."""

	def setUp(self):
		patcher = patch("whatsapp_standalone.incoming_leads.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)
		self.frappe.get_installed_apps.return_value = ["frappe", "crm"]
		self.frappe.get_traceback.return_value = "traceback"
		self.start_again()

	def start_again(self):
		"""Empty all tables."""
		self.tables = SqlTables()
		self.addCleanup(self.tables.connection.close)
		self.frappe.db.sql.side_effect = self.tables.sql
		self.frappe.db.exists.side_effect = self.tables.exists

	def add_chat(self, minute, doctype, name, **values):
		"""Save a message of `NUMBER` that is linked to a record."""
		values = {"type": "Incoming", "from": NUMBER, **values}
		self.tables.add(
			"WhatsApp Message",
			creation=str(at(minute)),
			reference_doctype=doctype,
			reference_name=name,
			**values,
		)


class TestFindRecordFor(LookupTestCase):
	def test_number_in_any_format_and_column(self):
		for doctype in ("CRM Lead", "CRM Deal"):
			for column in ("mobile_no", "phone"):
				for stored in (NUMBER, "+91 98765 43210", "+91-98765-43210", "(91) 98765.43210"):
					with self.subTest(doctype=doctype, column=column, stored=stored):
						self.start_again()
						self.tables.add(doctype, name="OTHER", **{column: OTHER_NUMBER})
						self.tables.add(doctype, name="MATCH", **{column: stored})
						self.assertEqual(find_record_for(make_message()), (doctype, "MATCH"))
						self.assertEqual(
							find_record_for(make_outgoing("+91 98765-43210")), (doctype, "MATCH")
						)

	def test_answer_goes_to_the_lead_with_the_chat(self):
		for name in ("LEAD-1", "LEAD-2"):
			self.tables.add("CRM Lead", name=name, mobile_no=NUMBER)
		self.tables.add("CRM Deal", name="DEAL-1", mobile_no=NUMBER)
		steps = (
			("no chat yet", {}, ("CRM Lead", "LEAD-1")),
			(
				"sent to lead 2",
				{"type": "Outgoing", "from": None, "to": "+91 98765 43210"},
				("CRM Lead", "LEAD-2"),
			),
			("received on the deal", {}, ("CRM Deal", "DEAL-1")),
			("received on lead 1", {"from": "+91 98765-43210"}, ("CRM Lead", "LEAD-1")),
			("received on lead 2", {}, ("CRM Lead", "LEAD-2")),
		)
		for minute, (label, values, record) in enumerate(steps):
			with self.subTest(label):
				if minute:
					self.add_chat(minute, *record, **values)
				self.assertEqual(find_record_for(make_message()), record)
				self.assertEqual(find_record_for(make_outgoing()), record)

	def test_messages_that_do_not_decide_the_lead(self):
		self.tables.add("CRM Lead", name="LEAD-1", mobile_no=NUMBER)
		self.tables.add("CRM Lead", name="LEAD-2", mobile_no=NUMBER)
		self.add_chat(1, "CRM Lead", "LEAD-2")
		cases = {
			"newest message is older": (0, "CRM Lead", "LEAD-1", {}),
			"message of another number": (2, "CRM Lead", "LEAD-1", {"from": OTHER_NUMBER}),
			"our own number as the sender": (
				3,
				"CRM Lead",
				"LEAD-1",
				{"type": "Outgoing", "to": OTHER_NUMBER},
			),
			"our own number as the receiver": (4, "CRM Lead", "LEAD-1", {"from": OTHER_NUMBER, "to": NUMBER}),
			"message of an invoice": (5, "Sales Invoice", "INV-1", {}),
			"message without a record": (6, None, None, {}),
			"message with half a link": (7, "CRM Lead", "", {}),
		}
		for label, (minute, doctype, name, values) in cases.items():
			with self.subTest(label):
				self.add_chat(minute, doctype, name, **values)
				self.assertEqual(find_record_for(make_message()), ("CRM Lead", "LEAD-2"))

	def test_deleted_lead_does_not_get_the_message(self):
		self.add_chat(1, "CRM Lead", "DELETED")
		self.assertIsNone(find_record_for(make_message()))

		self.tables.add("CRM Lead", name="LEAD-1", mobile_no=NUMBER)
		self.assertEqual(find_record_for(make_message()), ("CRM Lead", "LEAD-1"))

	def test_no_number_or_no_crm(self):
		self.tables.add("CRM Lead", name="NO-NUMBER", mobile_no="", phone="")
		self.tables.add("CRM Lead", name="LEAD-1", mobile_no=NUMBER)
		for number in (None, "", "  ", "+-", "abc", 919876543210, [NUMBER], OTHER_NUMBER, NUMBER[2:]):
			with self.subTest(number=number):
				self.assertIsNone(find_record_for(make_message(sender=number)))
				self.assertIsNone(find_record_for(make_outgoing(number)))

		self.frappe.get_installed_apps.return_value = ["frappe"]
		self.assertIsNone(find_record_for(make_message()))


class TestLinkOutgoingMessage(LookupTestCase):
	def setUp(self):
		super().setUp()
		self.tables.add("CRM Lead", name="LEAD-1", mobile_no="+91 98765 43210")

	def test_hook_runs_before_the_message_is_saved(self):
		self.assertEqual(
			hooks.doc_events["WhatsApp Message"]["validate"],
			"whatsapp_standalone.incoming_leads.link_outgoing_message",
		)

	def test_outgoing_message_gets_its_lead(self):
		message = make_outgoing()

		link_outgoing_message(message, "validate")

		self.assertEqual((message.reference_doctype, message.reference_name), ("CRM Lead", "LEAD-1"))
		# The message is not saved yet, so the link must be on the document.
		self.frappe.db.set_value.assert_not_called()

	def test_messages_that_stay_as_they_are(self):
		linked = {"reference_doctype": "CRM Lead", "reference_name": "LEAD-9"}
		cases = {
			# An incoming message gets its lead after the insert, under a lock.
			"incoming": make_message(),
			"already linked": make_outgoing(**linked),
			"linked to an invoice": make_outgoing(reference_doctype="Sales Invoice", reference_name="INV-1"),
			"no number": make_outgoing(None),
			"unknown number": make_outgoing(OTHER_NUMBER),
		}
		for label, message in cases.items():
			with self.subTest(label):
				before = dict(message.__dict__)
				link_outgoing_message(message)
				self.assertEqual(message.__dict__, before)
		self.frappe.get_doc.assert_not_called()

	def test_error_does_not_stop_a_sent_message(self):
		# Meta has the message already. An exception would only lose our copy of it.
		self.frappe.db.sql.side_effect = RuntimeError("db down")
		message = make_outgoing()

		link_outgoing_message(message)

		self.assertIsNone(message.get("reference_name"))
		self.frappe.log_error.assert_called_once_with(title=LINK_ERROR_TITLE, message="traceback")


class TestCreateLeadForIncomingMessage(unittest.TestCase):
	def setUp(self):
		patcher = patch("whatsapp_standalone.incoming_leads.frappe")
		self.frappe = patcher.start()
		self.addCleanup(patcher.stop)

		self.events = []
		self.after_commit = []
		self.after_rollback = []
		self.frappe.local.site = SITE
		self.frappe.flags = {}
		self.frappe.get_installed_apps.return_value = ["frappe", "crm"]
		self.frappe.get_traceback.return_value = "traceback"
		self.frappe.utils.strip_html.side_effect = lambda text: re.sub(r"<[^>]*>", "", text)
		self.frappe.db.sql.side_effect = self._sql
		self.frappe.db.after_commit.add.side_effect = self.after_commit.append
		self.frappe.db.after_rollback.add.side_effect = self.after_rollback.append
		self.frappe.get_doc.side_effect = self._get_doc

		self.lock = MagicMock()
		self.lock.acquire.side_effect = lambda *a, **k: self.events.append("acquire") or True
		self.lock.release.side_effect = lambda: self.events.append("release")
		self.frappe.cache.lock.return_value = self.lock

		self.existing_in = set()  # doctypes that already hold the number
		self.inserted = []

	def _sql(self, query, values=None, *args, **kwargs):
		self.events.append("sql")
		return [(EXISTING_NAME,)] if any(f"`tab{doctype}`" in query for doctype in self.existing_in) else []

	def _get_doc(self, values):
		doc = MagicMock(values=values)
		doc.name = NEW_LEAD_NAME
		doc.insert.side_effect = lambda **kwargs: self.events.append("insert") or self.inserted.append(values)
		return doc

	def run_handler(self, message):
		create_lead_for_incoming_message(message)

	def commit(self):
		"""Run the callbacks `frappe.db.commit` would run."""
		for callback in self.after_commit:
			callback()

	def rollback(self):
		"""Run the callbacks a full `frappe.db.rollback` would run."""
		for callback in self.after_rollback:
			callback()

	def assert_skipped(self):
		self.frappe.cache.lock.assert_not_called()
		self.frappe.get_doc.assert_not_called()

	# --- inputs that must be ignored -------------------------------------------------

	def test_non_incoming_messages_are_ignored(self):
		for message_type in ("Outgoing", "", None, "incoming"):
			with self.subTest(message_type=message_type):
				self.run_handler(make_message(message_type=message_type))
				self.assert_skipped()

	def test_senders_without_digits_are_ignored(self):
		for sender in (None, "", "   ", "+-", "abc", 123456, ["919876543210"], {}):
			with self.subTest(sender=sender):
				self.run_handler(make_message(sender=sender))
				self.assert_skipped()

	def test_echo_saved_as_outgoing_does_not_create_a_lead(self):
		self.run_handler(make_message(message_type="Outgoing"))
		self.assert_skipped()

	def test_nothing_happens_when_crm_is_not_installed(self):
		self.frappe.get_installed_apps.return_value = ["frappe"]

		self.run_handler(make_message())

		self.assert_skipped()
		self.frappe.db.sql.assert_not_called()
		self.frappe.log_error.assert_not_called()

	# --- lead values -----------------------------------------------------------------

	def test_new_number_creates_a_lead_with_source_and_status(self):
		self.run_handler(make_message())

		self.assertEqual(
			self.inserted,
			[
				{
					"doctype": "CRM Lead",
					"first_name": "Asha",
					"mobile_no": "+919876543210",
					"source": "WhatsApp",
					"status": "New",
				}
			],
		)

	def test_lead_is_inserted_without_permission_checks(self):
		docs = []

		def get_doc(values):
			doc = MagicMock()
			docs.append(doc)
			return doc

		self.frappe.get_doc.side_effect = get_doc
		self.run_handler(make_message())
		docs[0].insert.assert_called_once_with(ignore_permissions=True)

	def test_formatted_numbers_are_reduced_to_digits(self):
		for sender in ("+91 98765-43210", "(91) 98765 43210", " 919876543210 ", "+919876543210"):
			with self.subTest(sender=sender):
				self.inserted.clear()
				self.run_handler(make_message(sender=sender))
				self.assertEqual(self.inserted[0]["mobile_no"], "+919876543210")

	def test_first_name_falls_back_to_the_number(self):
		for profile_name in (None, "", "   ", "\t\n", "<b></b>", "<script>", 42):
			with self.subTest(profile_name=profile_name):
				self.inserted.clear()
				self.run_handler(make_message(profile_name=profile_name))
				self.assertEqual(self.inserted[0]["first_name"], NUMBER)

	def test_first_name_is_a_plain_name_that_fits_the_field(self):
		for profile_name, expected in (
			("  Asha  ", "Asha"),
			("Zoë 😀 李", "Zoë 😀 李"),
			("<b>Asha</b>", "Asha"),
			("A" * 500, "A" * NAME_MAX_LENGTH),
			("A" * NAME_MAX_LENGTH, "A" * NAME_MAX_LENGTH),
			("A" * (NAME_MAX_LENGTH + 1), "A" * NAME_MAX_LENGTH),
		):
			with self.subTest(profile_name=profile_name[:20]):
				self.inserted.clear()
				self.run_handler(make_message(profile_name=profile_name))
				self.assertEqual(self.inserted[0]["first_name"], expected)

	# --- duplicates ------------------------------------------------------------------

	def test_existing_lead_or_deal_prevents_a_new_lead(self):
		for doctypes in ({"CRM Lead"}, {"CRM Deal"}, {"CRM Lead", "CRM Deal"}):
			with self.subTest(doctypes=sorted(doctypes)):
				self.existing_in = doctypes
				self.frappe.get_doc.reset_mock()
				self.run_handler(make_message())
				self.frappe.get_doc.assert_not_called()

	def test_match_query_strips_separators_in_both_number_columns(self):
		# The comparison runs in SQL, so the query shape is what is verified here: stored values
		# such as "+91 90195 32735", "+91-98765-43210" and "(91) 98765.43210" are reduced to
		# digits the same way, in `mobile_no` and in `phone`.
		self.run_handler(make_message())

		queries = [call.args[0] for call in self.frappe.db.sql.call_args_list]
		self.assertEqual(len(queries), 3)
		for query in queries[1:]:  # The first one looks at the messages.
			for column in ("mobile_no", "phone"):
				with self.subTest(column=column):
					expression = column
					for separator in (" ", "+", "-", "(", ")", "."):
						expression = f"replace({expression}, '{separator}', '')"
					self.assertIn(f"{expression} = %s", query)
			self.assertIn("limit 1", query.lower())
		self.assertTrue(any("`tabCRM Lead`" in query for query in queries))
		self.assertTrue(any("`tabCRM Deal`" in query for query in queries))

	def test_number_is_passed_as_a_bind_parameter(self):
		payload = "1'; DROP TABLE `tabCRM Lead`;--"
		self.run_handler(make_message(sender=payload))

		self.assertEqual(self.frappe.db.sql.call_count, 3)
		for call in self.frappe.db.sql.call_args_list:
			self.assertNotIn("DROP", call.args[0])
			self.assertEqual(call.args[1], ("1", "1"))

	def test_number_already_a_lead_never_gets_a_second_lead(self):
		self.run_handler(make_message())
		self.assertEqual(len(self.inserted), 1)

		self.existing_in = {"CRM Lead"}
		self.run_handler(make_message())
		self.assertEqual(len(self.inserted), 1)

	# --- linking the message to the lead ----------------------------------------------

	def assert_linked(self, doctype, name):
		self.frappe.db.set_value.assert_called_once_with(
			"WhatsApp Message",
			"MSG-1",
			{"reference_doctype": doctype, "reference_name": name},
			update_modified=False,
		)

	def test_new_lead_is_linked_to_the_message(self):
		message = make_message()

		self.run_handler(message)

		self.assert_linked("CRM Lead", NEW_LEAD_NAME)
		self.assertEqual((message.reference_doctype, message.reference_name), ("CRM Lead", NEW_LEAD_NAME))

	def test_existing_record_is_linked_to_an_unlinked_message(self):
		for doctypes, expected in (
			({"CRM Lead"}, "CRM Lead"),
			({"CRM Deal"}, "CRM Deal"),
			({"CRM Lead", "CRM Deal"}, "CRM Lead"),
		):
			with self.subTest(doctypes=sorted(doctypes)):
				self.frappe.db.set_value.reset_mock()
				self.existing_in = doctypes
				self.run_handler(make_message())
				self.assert_linked(expected, EXISTING_NAME)

	def test_message_that_already_has_a_reference_is_not_relinked(self):
		for existing_in in (set(), {"CRM Lead"}):
			with self.subTest(existing_in=sorted(existing_in)):
				self.existing_in = existing_in
				self.run_handler(make_message(reference_doctype="CRM Deal", reference_name="DEAL-1"))
				self.frappe.db.set_value.assert_not_called()

	def test_failed_insert_links_nothing(self):
		self.frappe.get_doc.side_effect = lambda values: MagicMock(
			insert=MagicMock(side_effect=ValueError("boom"))
		)

		self.run_handler(make_message())

		self.frappe.db.set_value.assert_not_called()

	# --- locking ---------------------------------------------------------------------

	def test_lock_name_holds_the_site_and_the_number(self):
		self.run_handler(make_message())

		name = self.frappe.cache.lock.call_args.args[0]
		self.assertIn(SITE, name)
		self.assertIn(NUMBER, name)

	def test_check_and_insert_happen_while_the_lock_is_held(self):
		self.run_handler(make_message())
		self.assertEqual(self.events, ["acquire", "sql", "sql", "sql", "insert"])

	def test_lock_is_held_until_the_transaction_commits(self):
		# Until the commit the new lead is invisible to other requests; an earlier release would
		# let a second message from the same number miss it and create a duplicate.
		self.run_handler(make_message())
		self.lock.release.assert_not_called()

		self.commit()

		self.assertEqual(self.events[-1], "release")
		self.lock.release.assert_called_once()

	def test_lock_is_released_after_a_rollback_too(self):
		self.run_handler(make_message())

		self.rollback()

		self.lock.release.assert_called_once()

	def test_lock_is_released_after_the_check_finds_a_lead(self):
		self.existing_in = {"CRM Lead"}
		self.run_handler(make_message())
		self.assertEqual(self.events, ["acquire", "sql", "sql"])

		self.commit()

		self.assertEqual(self.events, ["acquire", "sql", "sql", "release"])

	def test_second_message_in_one_request_reuses_the_held_lock(self):
		self.lock.acquire.side_effect = [True, False]

		self.run_handler(make_message())
		self.existing_in = {"CRM Lead"}
		second = make_message(name="MSG-2")
		self.run_handler(second)

		self.assertEqual(self.lock.acquire.call_count, 1)
		self.assertEqual(second.reference_name, EXISTING_NAME)
		self.frappe.log_error.assert_not_called()

	def test_lock_is_taken_again_after_the_transaction_ends(self):
		for end in (self.commit, self.rollback):
			with self.subTest(end=end.__name__):
				self.lock.acquire.reset_mock()
				self.after_commit.clear()
				self.after_rollback.clear()
				self.run_handler(make_message())
				end()
				self.run_handler(make_message())
				self.assertEqual(self.lock.acquire.call_count, 2)
				end()

	def test_lock_that_cannot_be_acquired_skips_the_insert_and_is_logged(self):
		self.lock.acquire.side_effect = lambda *a, **k: self.events.append("acquire") or False

		self.run_handler(make_message())

		self.assertEqual(self.events, ["acquire"])
		self.assertEqual(self.after_commit + self.after_rollback, [])
		self.lock.release.assert_not_called()
		self.assertEqual(self.inserted, [])
		self.frappe.log_error.assert_called_once()

	def test_redis_error_on_release_does_not_raise_or_undo_the_lead(self):
		self.lock.release.side_effect = RedisConnectionError("redis down")

		self.run_handler(make_message())
		self.commit()

		self.frappe.db.rollback.assert_not_called()
		self.assertEqual(len(self.inserted), 1)

	# --- failures --------------------------------------------------------------------

	def test_failed_insert_is_rolled_back_logged_and_never_raised(self):
		self.frappe.get_doc.side_effect = lambda values: MagicMock(
			insert=MagicMock(side_effect=ValueError("boom"))
		)

		self.run_handler(make_message())

		self.frappe.db.savepoint.assert_called_once()
		self.frappe.db.rollback.assert_called_once_with(save_point=self.frappe.db.savepoint.call_args.args[0])
		self.frappe.log_error.assert_called_once_with(title=ERROR_TITLE, message="traceback")
		self.lock.release.assert_not_called()

		self.commit()

		self.lock.release.assert_called_once()

	def test_database_error_during_the_check_is_logged_and_never_raised(self):
		self.frappe.db.sql.side_effect = RuntimeError("db down")

		self.run_handler(make_message())

		self.frappe.log_error.assert_called_once_with(title=ERROR_TITLE, message="traceback")
		self.frappe.get_doc.assert_not_called()

		self.commit()

		self.lock.release.assert_called_once()

	def test_redis_failure_is_logged_and_never_raised(self):
		self.frappe.cache.lock.side_effect = ConnectionError("redis down")

		self.run_handler(make_message())

		self.frappe.log_error.assert_called_once_with(title=ERROR_TITLE, message="traceback")
		self.frappe.get_doc.assert_not_called()

	def test_handler_never_commits(self):
		self.run_handler(make_message())
		self.frappe.db.commit.assert_not_called()


if __name__ == "__main__":
	unittest.main()
