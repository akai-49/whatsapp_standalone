"""Tests for injecting our stylesheet and chat script into `/crm` HTML responses."""

import hashlib
import os
import tempfile
import unittest
from types import SimpleNamespace

from whatsapp_standalone import hooks
from whatsapp_standalone.crm_ui import (
	SCRIPT_HREF,
	SCRIPT_TAG,
	STYLESHEET_HREF,
	STYLESHEET_TAG,
	inject_crm_assets,
	versioned_href,
)

SAMPLE_HTML = (
	"<!doctype html><html><head><title>Frappe CRM</title></head>"
	"<body><div id='app'></div></body></html>"
)
CSS_PATH = os.path.join(os.path.dirname(__file__), "public", "css", "crm_whatsapp_tab.css")
JS_PATH = os.path.join(os.path.dirname(__file__), "public", "js", "crm_whatsapp_chat.js")


class FakeResponse:
	"""Minimal stand-in for Werkzeug's `Response`."""

	def __init__(self, body=SAMPLE_HTML, status_code=200, mimetype="text/html", direct_passthrough=False):
		self.body = body
		self.status_code = status_code
		self.mimetype = mimetype
		self.direct_passthrough = direct_passthrough

	def get_data(self, as_text=False):
		return self.body if as_text else self.body.encode("utf-8")

	def set_data(self, data):
		self.body = data


class TestInjectCrmTabOrderCss(unittest.TestCase):
	def test_injects_stylesheet_for_crm_root_and_subroutes(self):
		for path in ("/crm", "/crm/leads/CRM-LEAD-1", "/crm/deals/CRM-DEAL-1"):
			with self.subTest(path=path):
				response = FakeResponse()
				inject_crm_assets(response=response, request=SimpleNamespace(path=path))
				self.assertIn(f"{STYLESHEET_TAG}\n{SCRIPT_TAG}\n</head>", response.body)

	def test_handles_uppercase_head_close_tag(self):
		response = FakeResponse(body="<HTML><HEAD></HEAD><BODY></BODY></HTML>")
		inject_crm_assets(response=response, request=SimpleNamespace(path="/crm"))
		self.assertEqual(response.body, f"<HTML><HEAD>{STYLESHEET_TAG}\n{SCRIPT_TAG}\n</HEAD><BODY></BODY></HTML>")

	def test_is_idempotent_if_already_injected(self):
		already = f"<html><head>{STYLESHEET_TAG}{SCRIPT_TAG}</head><body></body></html>"
		response = FakeResponse(body=already)
		inject_crm_assets(response=response, request=SimpleNamespace(path="/crm"))
		self.assertEqual(response.body, already)
		self.assertEqual(response.body.count(STYLESHEET_HREF), 1)
		self.assertEqual(response.body.count(SCRIPT_HREF), 1)

	def test_stylesheet_address_carries_the_version_of_the_shipped_file(self):
		"""Assets are cached for a year, so a changed file needs a new address."""
		with open(CSS_PATH, "rb") as css_file:
			digest = hashlib.sha256(css_file.read()).hexdigest()

		href = versioned_href(CSS_PATH)

		self.assertTrue(href.startswith(f"{STYLESHEET_HREF}?v="))
		self.assertTrue(digest.startswith(href.split("?v=")[1]))
		self.assertIn(f'href="{href}"', STYLESHEET_TAG)

	def test_stylesheet_address_changes_only_when_the_content_changes(self):
		with tempfile.TemporaryDirectory() as folder:
			path = os.path.join(folder, "style.css")
			hrefs = []
			for content in ("li {}", "li {}", "li { color: red; }", ""):
				with open(path, "w") as css_file:
					css_file.write(content)
				hrefs.append(versioned_href(path))

		self.assertEqual(hrefs[0], hrefs[1])
		self.assertEqual(len(set(hrefs)), 3)

	def test_does_not_add_a_second_link_beside_an_older_version(self):
		older = f'<html><head><link rel="stylesheet" href="{STYLESHEET_HREF}?v=older"><script src="{SCRIPT_HREF}?v=older"></script></head></html>'
		response = FakeResponse(body=older)
		inject_crm_assets(response=response, request=SimpleNamespace(path="/crm"))
		self.assertEqual(response.body, older)

	def test_skips_non_crm_routes(self):
		for path in ("/", "/app", "/crm-form/lead", "/api/method/crm.api.activities.get_activities", ""):
			with self.subTest(path=path):
				response = FakeResponse()
				inject_crm_assets(response=response, request=SimpleNamespace(path=path))
				self.assertEqual(response.body, SAMPLE_HTML)

	def test_skips_non_2xx_non_html_and_passthrough_responses(self):
		for kwargs in (
			{"status_code": 302},
			{"status_code": 404},
			{"status_code": 500},
			{"mimetype": "application/json", "body": '{"ok": true}'},
			{"mimetype": "text/css", "body": "body {}"},
			{"direct_passthrough": True},
		):
			with self.subTest(kwargs=kwargs):
				original = kwargs.get("body", SAMPLE_HTML)
				response = FakeResponse(**kwargs)
				inject_crm_assets(response=response, request=SimpleNamespace(path="/crm"))
				self.assertEqual(response.body, original)

	def test_handles_missing_head_tag_or_missing_request_or_response(self):
		response = FakeResponse(body="<div>no head</div>")
		inject_crm_assets(response=response, request=SimpleNamespace(path="/crm"))
		self.assertEqual(response.body, "<div>no head</div>")

		inject_crm_assets(response=None, request=SimpleNamespace(path="/crm"))
		inject_crm_assets(response=response, request=None)

	def test_css_asset_exists_and_orders_whatsapp_after_activity(self):
		with open(CSS_PATH) as css_file:
			css = css_file.read()

		self.assertIn('[id$="-trigger-details"]', css)
		self.assertIn('[id$="-trigger-activity"]', css)
		self.assertIn('[id$="-trigger-whatsapp"]', css)
		self.assertIn("order: -3;", css)
		self.assertIn("order: -2;", css)
		self.assertIn("order: -1;", css)

	def test_css_keeps_bullet_points_inside_whatsapp_bubble(self):
		with open(CSS_PATH) as css_file:
			css = css_file.read()

		self.assertIn(".activity", css)
		self.assertIn("li", css)
		self.assertIn("list-style-position: inside;", css)

	def test_script_address_carries_the_version_of_the_shipped_file(self):
		with open(JS_PATH, "rb") as js_file:
			digest = hashlib.sha256(js_file.read()).hexdigest()

		src = versioned_href(JS_PATH, SCRIPT_HREF)

		self.assertTrue(src.startswith(f"{SCRIPT_HREF}?v="))
		self.assertTrue(digest.startswith(src.split("?v=")[1]))
		self.assertEqual(SCRIPT_TAG, f'<script src="{src}" defer></script>')

	def test_adds_only_the_asset_that_is_missing(self):
		response = FakeResponse(body=f"<html><head>{STYLESHEET_TAG}</head></html>")
		inject_crm_assets(response=response, request=SimpleNamespace(path="/crm"))
		self.assertEqual(response.body, f"<html><head>{STYLESHEET_TAG}{SCRIPT_TAG}\n</head></html>")

	def test_the_registered_request_hook_is_this_function(self):
		self.assertEqual(hooks.after_request, ["whatsapp_standalone.crm_ui.inject_crm_assets"])


if __name__ == "__main__":
	unittest.main()
