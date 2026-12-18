"""WhatsApp template deletion and sync reconciliation for the standalone app."""

from urllib.parse import urlencode, urlsplit

import frappe
from frappe.integrations.utils import make_request
from frappe.model.delete_doc import get_dynamic_linked_docs, get_linked_docs

from whatsapp_standalone.template_archive import build_template_archive

ACCOUNT_DOCTYPE = "WhatsApp Account"
TEMPLATE_DOCTYPE = "WhatsApp Templates"
MESSAGE_DOCTYPE = "WhatsApp Message"
DELETE_LINK_METHOD = "Delete"
PENDING_DELETION_STATUS = "PENDING_DELETION"
BUTTON_TYPE_MAP = {
	"URL": "Visit Website",
	"PHONE_NUMBER": "Call Phone",
	"QUICK_REPLY": "Quick Reply",
	"FLOW": "Flow",
	"MPM": "Multi-Product Message",
	"CATALOG": "Catalog",
}


class WhatsAppTemplatesDeletionMixin:
	"""Delete a Meta template and archive linked messages before Frappe removes its local document."""

	def on_trash(self):
		"""Block non-message links, delete from Meta, then archive and detach linked messages.

		Side effects:
			May call Meta's DELETE endpoint, insert one `WhatsApp Template Archive` row,
			and update linked `WhatsApp Message` rows via `frappe.qb`.
		"""
		blockers = _get_blocking_links(self)
		if blockers:
			blocker = blockers[0]
			blocker_dt = blocker.get("reference_doctype") or ""
			blocker_dn = blocker.get("reference_docname") or ""
			template_label = getattr(self, "name", None) or getattr(self, "template_name", None) or ""
			frappe.throw(
				f"Cannot delete {TEMPLATE_DOCTYPE} {template_label} because it is linked with {blocker_dt} {blocker_dn}",
				exc=frappe.LinkExistsError,
			)
			return

		if not _delete_from_meta(self):
			return
		_archive_and_detach_messages(self)


def _get_blocking_links(template_doc) -> list[dict]:
	"""Return static and dynamic links pointing to `template_doc` from doctypes other than `WhatsApp Message`.

	Args:
		template_doc: the `WhatsApp Templates` document being deleted.

	Returns:
		List of link dicts (with `reference_doctype`, `reference_docname`) excluding
		`WhatsApp Message`.
	"""
	if not getattr(template_doc, "name", None):
		return []

	links = [
		*(get_linked_docs(template_doc, method=DELETE_LINK_METHOD) or []),
		*(get_dynamic_linked_docs(template_doc, method=DELETE_LINK_METHOD) or []),
	]
	return [link for link in links if link.get("reference_doctype") != MESSAGE_DOCTYPE]


def _delete_from_meta(template_doc) -> bool:
	"""Delete `template_doc` from Meta unless skipped, pending deletion, or already absent.

	Args:
		template_doc: the `WhatsApp Templates` document being deleted.

	Returns:
		True when deletion may continue locally; False if Meta or validation threw without raising.

	Side effects:
		Sends a DELETE request to Meta via `make_request`.
	"""
	if getattr(getattr(template_doc, "flags", None), "skip_meta_template_delete", False):
		return True
	if str(getattr(template_doc, "status", None) or "").strip().upper() == PENDING_DELETION_STATUS:
		return True

	account_name = getattr(template_doc, "whatsapp_account", None)
	template_name = getattr(template_doc, "actual_name", None) or getattr(template_doc, "template_name", None)
	if not account_name:
		frappe.throw("WhatsApp Account is required before deleting this template")
		return False
	if not template_name:
		frappe.throw("Template name is required before deleting this template")
		return False

	account = frappe.get_doc(ACCOUNT_DOCTYPE, account_name)
	token = account.get_password("token")
	if not token:
		frappe.throw("WhatsApp Account access token is missing")
		return False

	url = (
		f"{account.url}/{account.version}/{account.business_id}/message_templates?"
		f"{urlencode({'name': template_name})}"
	)
	headers = {
		"authorization": f"Bearer {token}",
		"content-type": "application/json",
	}

	frappe.flags.integration_request = None
	try:
		response = make_request("DELETE", url, headers=headers)
	except Exception as exc:
		error = _get_integration_error()
		if _is_template_not_found(error, exc):
			frappe.msgprint("Template was already deleted from Meta", alert=True)
			return True
		_throw_meta_error(error, exc)
		return False

	if not isinstance(response, dict) or response.get("success") is not True:
		error = response.get("error", {}) if isinstance(response, dict) else {}
		error = error if isinstance(error, dict) else {}
		if _is_template_not_found(error, RuntimeError("")):
			frappe.msgprint("Template was already deleted from Meta", alert=True)
			return True
		_throw_meta_error(
			error,
			RuntimeError("Meta did not confirm template deletion"),
		)
		return False

	return True


def _archive_and_detach_messages(template_doc) -> str | None:
	"""Archive `template_doc` and re-point linked `WhatsApp Message` rows without touching `modified`.

	Args:
		template_doc: the `WhatsApp Templates` document being deleted.

	Returns:
		The created `WhatsApp Template Archive` name, or `None` when no messages link to it.

	Side effects:
		Inserts one `WhatsApp Template Archive` record (`ignore_permissions=True`) and runs a
		single `frappe.qb` UPDATE setting `template = NULL` and `template_archive = <name>`.
	"""
	template_name = getattr(template_doc, "name", None)
	if not template_name or not frappe.db.exists(MESSAGE_DOCTYPE, {"template": template_name}):
		return None

	archive_doc = frappe.get_doc(build_template_archive(template_doc)).insert(ignore_permissions=True)
	message_table = frappe.qb.DocType(MESSAGE_DOCTYPE)
	(
		frappe.qb.update(message_table)
		.set(message_table.template, None)
		.set(message_table.template_archive, archive_doc.name)
		.where(message_table.template == template_name)
		.run()
	)
	return archive_doc.name


def _get_integration_error():
	"""Extract a Meta API error from Frappe's integration response, if available."""
	integration_request = getattr(frappe.flags, "integration_request", None)
	if not integration_request or not hasattr(integration_request, "json"):
		return {}
	try:
		response = integration_request.json()
	except (TypeError, ValueError, AttributeError):
		return {}
	error = response.get("error", {}) if isinstance(response, dict) else {}
	return error if isinstance(error, dict) else {}


def _is_template_not_found(error, exc):
	"""Return whether Meta reports that the template no longer exists."""
	text = " ".join(
		(
			str(exc),
			str(error.get("error_user_title", "")),
			str(error.get("error_user_msg", "")),
			str(error.get("message", "")),
		)
	).lower()
	return "message template not found" in text or "template not found" in text


def _throw_meta_error(error, exc):
	"""Raise a user-facing error when Meta does not confirm the requested operation."""
	frappe.throw(
		error.get("error_user_msg") or error.get("message") or str(exc),
		title=error.get("error_user_title") or "WhatsApp Template Operation Failed",
	)


@frappe.whitelist()
def fetch():
	"""Fetch templates once per active account and reconcile from those same responses."""
	for doctype, permission in (
		("WhatsApp Account", "read"),
		("WhatsApp Templates", "read"),
		("WhatsApp Templates", "create"),
		("WhatsApp Templates", "write"),
		("WhatsApp Templates", "delete"),
	):
		frappe.has_permission(doctype, permission, throw=True)

	accounts = frappe.get_list(
		"WhatsApp Account",
		filters={"status": "Active"},
		fields=["name", "url", "version", "business_id"],
	)

	for account in accounts:
		templates = _get_remote_templates(account)
		_sync_account_templates(account, templates)

	return "Successfully fetched templates from meta"


def _get_remote_templates(account):
	"""Fetch and validate every page of templates for one WhatsApp account."""
	account_doc = frappe.get_doc("WhatsApp Account", account.name)
	token = account_doc.get_password("token")
	if not token:
		frappe.throw(f"WhatsApp Account access token is missing for {account.name}")

	base_url = f"{account_doc.url}/{account_doc.version}/{account_doc.business_id}/message_templates"
	headers = {
		"authorization": f"Bearer {token}",
		"content-type": "application/json",
	}
	templates = []
	url = base_url
	seen_urls = set()

	while url:
		if url in seen_urls:
			frappe.throw(f"Meta returned a repeated pagination URL for {account.name}")
		seen_urls.add(url)

		response = make_request("GET", url, headers=headers)
		if not isinstance(response, dict) or not isinstance(response.get("data"), list):
			frappe.throw(f"Meta returned an invalid template list for {account.name}")

		for template in response["data"]:
			_validate_remote_template(template, account.name)
		templates.extend(response["data"])

		paging = response.get("paging")
		if paging is None:
			url = None
		elif not isinstance(paging, dict):
			frappe.throw(f"Meta returned invalid pagination data for {account.name}")
		else:
			if "next" not in paging or paging["next"] is None:
				url = None
			else:
				next_url = paging["next"]
				if not isinstance(next_url, str) or not next_url:
					frappe.throw(f"Meta returned an invalid pagination URL for {account.name}")
				if not _is_same_api_origin(base_url, next_url):
					frappe.throw(f"Meta returned an unexpected pagination URL for {account.name}")
				url = next_url

	return templates


def _validate_remote_template(template, account_name):
	"""Reject incomplete Meta rows before any local template data is changed."""
	if not isinstance(template, dict):
		frappe.throw(f"Meta returned an invalid template row for {account_name}")

	required_text_fields = ("name", "language", "status", "category", "id")
	if any(not isinstance(template.get(field), str) or not template[field] for field in required_text_fields):
		frappe.throw(f"Meta returned an incomplete template row for {account_name}")
	if not isinstance(template.get("components"), list):
		frappe.throw(f"Meta returned invalid template components for {account_name}")
	if any(
		not isinstance(component, dict) or not component.get("type") for component in template["components"]
	):
		frappe.throw(f"Meta returned an invalid template component for {account_name}")
	body_components = [component for component in template["components"] if component["type"] == "BODY"]
	if len(body_components) != 1 or not isinstance(body_components[0].get("text"), str):
		frappe.throw(f"Meta returned an incomplete template body for {account_name}")
	for component in template["components"]:
		if component["type"] == "BUTTONS" and (
			not isinstance(component.get("buttons"), list)
			or any(not isinstance(button, dict) for button in component["buttons"])
		):
			frappe.throw(f"Meta returned invalid template buttons for {account_name}")


def _is_same_api_origin(base_url, next_url):
	"""Prevent following pagination links that point outside Meta's configured API host."""
	if not isinstance(next_url, str):
		return False
	base = urlsplit(base_url)
	next_page = urlsplit(next_url)
	return next_page.scheme == base.scheme and next_page.netloc == base.netloc


def _sync_account_templates(account, remote_templates):
	"""Upsert templates and remove stale names using one account's complete remote listing."""
	templates_by_name = {}
	for template in remote_templates:
		templates_by_name.setdefault(template["name"], []).append(template)

	local_templates = frappe.get_list(
		"WhatsApp Templates",
		filters={"whatsapp_account": account.name},
		fields=["name", "actual_name", "template_name", "language_code"],
	)
	local_templates_by_name = {}
	for local in local_templates:
		name = local.actual_name or local.template_name
		if name:
			local_templates_by_name.setdefault(name, []).append(local)

	for name, variants in templates_by_name.items():
		active_variants = [
			template for template in variants if template["status"].upper() != PENDING_DELETION_STATUS
		]
		if active_variants:
			selected_template = _select_template_variant(
				active_variants,
				local_templates_by_name.get(name, []),
			)
			_upsert_template(
				account,
				selected_template,
				local_templates_by_name.get(name, []),
			)

	for local in local_templates:
		name = local.actual_name or local.template_name
		remote_variants = templates_by_name.get(name, [])
		if name and (
			not remote_variants
			or all(template["status"].upper() == PENDING_DELETION_STATUS for template in remote_variants)
		):
			_remove_local_template(local.name)


def _select_template_variant(variants, local_templates):
	"""Choose a stable active language variant, preferring the existing local language."""
	sorted_variants = sorted(
		variants,
		key=lambda template: (
			_normalize_language_code(template["language"]),
			template["language"],
		),
	)
	local_languages = {
		_normalize_language_code(local.language_code) for local in local_templates if local.language_code
	}
	return next(
		(
			template
			for template in sorted_variants
			if _normalize_language_code(template["language"]) in local_languages
		),
		sorted_variants[0],
	)


def _normalize_language_code(language_code):
	"""Normalize language-code casing and separators without dropping region subtags."""
	return str(language_code or "").replace("-", "_").casefold()


def _upsert_template(account, template, local_templates):
	"""Map the selected active Meta variant into the local Frappe template row."""
	matching_templates = [
		local
		for local in local_templates
		if _normalize_language_code(local.language_code) == _normalize_language_code(template["language"])
	]
	docname = next(
		(local.name for local in sorted(matching_templates, key=lambda local: local.name)),
		None,
	)
	if not docname and local_templates:
		docname = min(local_templates, key=lambda local: local.name).name

	if docname:
		doc = frappe.get_doc("WhatsApp Templates", docname)
		frappe.has_permission("WhatsApp Templates", "write", doc=doc, throw=True)
	else:
		doc = frappe.new_doc("WhatsApp Templates")
		doc.template_name = template["name"]
		doc.actual_name = template["name"]
		frappe.has_permission("WhatsApp Templates", "create", doc=doc, throw=True)

	doc.status = template["status"]
	doc.language_code = template["language"]
	doc.category = template["category"]
	doc.id = template["id"]
	doc.whatsapp_account = account.name
	doc.set("buttons", [])
	doc.header_type = None
	doc.header = None
	doc.footer = None
	doc.sample_values = None

	for component in template["components"]:
		component_type = component["type"]
		if component_type == "HEADER":
			doc.header_type = component.get("format")
			if component.get("format") == "TEXT":
				doc.header = component.get("text")
		elif component_type == "FOOTER":
			doc.footer = component.get("text")
		elif component_type == "BODY":
			doc.template = component.get("text")
			example = component.get("example")
			examples = example.get("body_text") if isinstance(example, dict) else None
			if examples and isinstance(examples[0], list):
				doc.sample_values = ",".join(examples[0])
		elif component_type == "BUTTONS":
			for sequence, button in enumerate(component.get("buttons", []), start=1):
				_append_template_button(doc, button, sequence)

	from frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates import (
		upsert_doc_without_hooks,
	)

	upsert_doc_without_hooks(doc, "WhatsApp Button", "buttons")


def _append_template_button(doc, button, sequence):
	"""Map a Meta button component into the Frappe child table format."""
	button_type = button.get("type")
	mapped_type = BUTTON_TYPE_MAP.get(button_type)
	if not mapped_type:
		frappe.log_error(
			"WhatsApp Fetch Error",
			f"Unknown WhatsApp Button Type: {button_type}",
		)
		return

	row = {
		"button_type": mapped_type,
		"button_label": button.get("text"),
		"sequence": sequence,
	}
	if button_type == "URL":
		website_url = button.get("url") or ""
		row["website_url"] = website_url
		row["url_type"] = "Dynamic" if "{{" in website_url else "Static"
		if button.get("example"):
			row["example_url"] = ",".join(button["example"])
	elif button_type == "PHONE_NUMBER":
		row["phone_number"] = button.get("phone_number")
	elif button_type == "FLOW":
		row["flow"] = button.get("flow")
	doc.append("buttons", row)


def _remove_local_template(template_docname):
	"""Delete an unlinked stale template through Frappe and skip only the duplicate Meta request."""
	try:
		frappe.delete_doc(
			"WhatsApp Templates",
			template_docname,
			flags={"skip_meta_template_delete": True},
		)
	except frappe.LinkExistsError as exc:
		frappe.logger("whatsapp_standalone").warning(
			"Retaining Meta-deleted WhatsApp template %s because it is linked: %s",
			template_docname,
			exc,
		)
