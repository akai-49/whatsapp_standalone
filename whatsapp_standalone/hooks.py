app_name = "whatsapp_standalone"
app_title = "WhatsApp Standalone"
app_publisher = "Kai"
app_description = "WhatsApp integration fixes and extensions for Frappe CRM"
app_email = "abhishek.dev.4949@gmail.com"
app_license = "mit"

# Apps
# ------------------

# required_apps = []

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "whatsapp_standalone",
# 		"logo": "/assets/whatsapp_standalone/logo.png",
# 		"title": "WhatsApp Standalone",
# 		"route": "/whatsapp_standalone",
# 		"has_permission": "whatsapp_standalone.api.permission.has_app_permission",
# 	}
# ]

# The dock, the rail down the left of the desk, is a document rather than a hook. Author it in
# Manage Dock on a developer-mode site and press Export to App, and it is written to
# `whatsapp_standalone/dock/whatsapp_standalone/whatsapp_standalone.json` for git to carry. An app that ships none has no
# rail: its sidebar gets a switcher in the header instead.
#
# A companion app, one that extends a host app rather than standing on its own, says so with
# `mount_on` on that same record, and its entries are appended to the host's rail. Mounting keeps
# the companion off the apps screen, so it takes precedence over any add_to_apps_screen above.

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/whatsapp_standalone/css/whatsapp_standalone.css"
# app_include_js = "/assets/whatsapp_standalone/js/whatsapp_standalone.js"

# include js, css files in header of web template
# web_include_css = "/assets/whatsapp_standalone/css/whatsapp_standalone.css"
# web_include_js = "/assets/whatsapp_standalone/js/whatsapp_standalone.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "whatsapp_standalone/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_kanban_js = {"doctype" : "public/js/doctype_kanban.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "whatsapp_standalone/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "whatsapp_standalone.utils.jinja_methods",
# 	"filters": "whatsapp_standalone.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "whatsapp_standalone.install.before_install"
# after_install = "whatsapp_standalone.install.after_install"
# `after_sync` runs after `sync_fixtures` on fresh install so Custom Field columns exist;
# `after_migrate` runs after `sync_fixtures` on site migrate.
after_sync = ["whatsapp_standalone.indexes.ensure_whatsapp_message_indexes"]
after_migrate = ["whatsapp_standalone.indexes.ensure_whatsapp_message_indexes"]

# Uninstallation
# ------------

# before_uninstall = "whatsapp_standalone.uninstall.before_uninstall"
# after_uninstall = "whatsapp_standalone.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "whatsapp_standalone.utils.before_app_install"
# after_app_install = "whatsapp_standalone.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "whatsapp_standalone.utils.before_app_uninstall"
# after_app_uninstall = "whatsapp_standalone.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "whatsapp_standalone.build.after_build"

# To hook into the build process of other apps
# The list of apps being built is passed as an argument

# after_app_build = "whatsapp_standalone.build.after_app_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "whatsapp_standalone.notifications.get_notification_config"

# Awesome Bar
# -----------
# Extra search results: list of dicts with label, description, route, index.
# route: ["List", "ToDo"], "/desk/docs/some/page", or "https://example.com"
# awesomebar_search = ["whatsapp_standalone.search.awesomebar_results"]

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"whatsapp_standalone.tasks.all"
# 	],
# 	"daily": [
# 		"whatsapp_standalone.tasks.daily"
# 	],
# 	"hourly": [
# 		"whatsapp_standalone.tasks.hourly"
# 	],
# 	"weekly": [
# 		"whatsapp_standalone.tasks.weekly"
# 	],
# 	"monthly": [
# 		"whatsapp_standalone.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "whatsapp_standalone.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
extend_doctype_class = {
	"File": [
		"whatsapp_standalone.media_files.WhatsAppMediaFileMixin",
	],
	"WhatsApp Message": [
		"whatsapp_standalone.template_media.WhatsAppMessageTemplateMediaMixin",
	],
	"WhatsApp Templates": [
		"whatsapp_standalone.template_sync.WhatsAppTemplatesDeletionMixin",
	],
}

# Overriding Methods
# ------------------------------
#
# Adds WhatsApp rows to the Activity tab of a CRM Lead or Deal. One app can wrap this method per site.
override_whitelisted_methods = {
	"crm.api.activities.get_activities": "whatsapp_standalone.activity_timeline.get_activities",
	"frappe_whatsapp.utils.webhook.webhook": "whatsapp_standalone.webhook_adapter.webhook",
	"frappe_whatsapp.frappe_whatsapp.doctype.whatsapp_templates.whatsapp_templates.fetch": "whatsapp_standalone.template_sync.fetch",
	# CRM 16.10 draws its chat with the screens of Frappe's own `whatsapp` app, and calls the methods of
	# that app. These entries answer the calls from `frappe_whatsapp`. Do not install both apps on a site.
	"crm.api.whatsapp.is_whatsapp_enabled": "whatsapp_standalone.chat_send.is_whatsapp_enabled",
	"whatsapp.whatsapp.api.messages.get_messages": "whatsapp_standalone.chat_view.get_messages",
	"whatsapp.whatsapp.api.messages.get_conversation": "whatsapp_standalone.chat_send.get_conversation",
	"whatsapp.whatsapp.api.messages.send_message": "whatsapp_standalone.chat_send.send_message",
	"whatsapp.whatsapp.api.messages.react_to_message": "whatsapp_standalone.chat_send.react_to_message",
	"whatsapp.whatsapp.api.messages.send_template": "whatsapp_standalone.chat_send.send_template",
	"whatsapp.whatsapp.doctype.wa_template.wa_template.get_sendable_templates": "whatsapp_standalone.chat_send.get_sendable_templates",
}
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "whatsapp_standalone.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["whatsapp_standalone.utils.before_request"]

doc_events = {
	"WhatsApp Notification Log": {
		"after_insert": "whatsapp_standalone.echoes.sync_message_echoes",
	},
	"Communication": {"before_insert": "whatsapp_standalone.email_linking.link_email_to_lead"},
	"WhatsApp Message": {
		"validate": "whatsapp_standalone.incoming_leads.link_outgoing_message",
		"after_insert": "whatsapp_standalone.incoming_leads.create_lead_for_incoming_message",
		"on_update": [
			"whatsapp_standalone.chat_view.publish_after_commit",
			"whatsapp_standalone.reply_alerts.record_interaction",
		],
	},
}
# `custom_crm` calls this hook, because its own override of `get_activities` can win over the one above.
crm_activity_extensions = ["whatsapp_standalone.activity_timeline.extend_activities"]

# Records shipped in whatsapp_standalone/fixtures; imported on install-app and every migrate.
fixtures = [
	{"dt": "CRM Lead Source", "filters": [["name", "=", "WhatsApp"]]},
	{"dt": "Notification", "filters": [["name", "=", "New WhatsApp Lead"]]},
	{
		"dt": "Custom Field",
		"filters": [
			[
				"name",
				"in",
				[
					"WhatsApp Message-failure_code",
					"WhatsApp Message-failure_reason",
					"WhatsApp Message-failed_at",
					"WhatsApp Message-template_archive",
				],
			]
		],
	},
]
# after_request = ["whatsapp_standalone.utils.after_request"]
after_request = ["whatsapp_standalone.crm_ui.inject_crm_assets"]

# Job Events
# ----------
# before_job = ["whatsapp_standalone.utils.before_job"]
# after_job = ["whatsapp_standalone.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"whatsapp_standalone.auth.validate"
# ]

# on_social_login = "whatsapp_standalone.auth.on_social_login"

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []
