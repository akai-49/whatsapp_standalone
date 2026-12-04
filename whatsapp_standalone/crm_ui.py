"""Inject custom CRM UI styles and chat script into Frappe CRM SPA responses."""

import hashlib
import os

CRM_ROUTE_PREFIX = "/crm"
STYLESHEET_HREF = "/assets/whatsapp_standalone/css/crm_whatsapp_tab.css"
STYLESHEET_PATH = os.path.join(os.path.dirname(__file__), "public", "css", "crm_whatsapp_tab.css")
SCRIPT_HREF = "/assets/whatsapp_standalone/js/crm_whatsapp_chat.js"
SCRIPT_PATH = os.path.join(os.path.dirname(__file__), "public", "js", "crm_whatsapp_chat.js")
VERSION_LENGTH = 12


def versioned_href(asset_path: str, href: str = STYLESHEET_HREF) -> str:
	"""Return the asset address with a version taken from the content of `asset_path`.

	Site assets are served as immutable for a year, so browsers fetch a changed file
	only when its address changes.
	"""
	with open(asset_path, "rb") as asset_file:
		version = hashlib.sha256(asset_file.read()).hexdigest()[:VERSION_LENGTH]
	return f"{href}?v={version}"


STYLESHEET_TAG = f'<link rel="stylesheet" href="{versioned_href(STYLESHEET_PATH)}">'
SCRIPT_TAG = f'<script src="{versioned_href(SCRIPT_PATH, SCRIPT_HREF)}" defer></script>'
HTML_MIMETYPE = "text/html"
HEAD_CLOSE_TAG = "</head>"


def inject_crm_assets(response=None, request=None):
	"""Append our CRM stylesheet and chat script to `/crm` HTML responses.

	Registered as an `after_request` hook because Frappe CRM renders its SPA via a standalone
	`www/crm.html` that does not include Frappe's `app_include_css` or `web_include_css`.
	Injecting only these asset tags leaves CRM's hashed Vite assets untouched across upgrades.

	Args:
		response: Werkzeug response object from the request lifecycle.
		request: Werkzeug request object from the request lifecycle.

	Side effects: modifies `response` data in place for 2xx HTML responses under `/crm`.
	"""
	if not _should_inject(response, request):
		return

	html = response.get_data(as_text=True)
	if not isinstance(html, str):
		return

	head_close_index = html.lower().find(HEAD_CLOSE_TAG)
	if head_close_index == -1:
		return

	assets = "".join(
		f"{tag}\n"
		for href, tag in ((STYLESHEET_HREF, STYLESHEET_TAG), (SCRIPT_HREF, SCRIPT_TAG))
		if href not in html
	)
	if not assets:
		return

	response.set_data(f"{html[:head_close_index]}{assets}{html[head_close_index:]}")


def _should_inject(response, request):
	"""Return True when `response` is a 2xx HTML page served under `/crm`."""
	if response is None or request is None:
		return False

	path = getattr(request, "path", None) or ""
	if path != CRM_ROUTE_PREFIX and not path.startswith(f"{CRM_ROUTE_PREFIX}/"):
		return False

	status_code = getattr(response, "status_code", None)
	if not isinstance(status_code, int) or not (200 <= status_code < 300):
		return False

	mimetype = (getattr(response, "mimetype", None) or "").lower()
	if mimetype != HTML_MIMETYPE:
		return False

	return not getattr(response, "direct_passthrough", False)
