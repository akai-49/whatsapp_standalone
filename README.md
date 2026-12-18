### WhatsApp Standalone

WhatsApp integration extensions for Frappe CRM: Business-app message sync (Coexistence), automatic leads from new WhatsApp numbers, Activity timeline rows, shared-mailbox email linking, and placing the WhatsApp tab after Activity.

### Installation

You can install this app using the [bench](https://github.com/frappe/bench) CLI:

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch version-16
bench install-app whatsapp_standalone
```

### Contributing

This app uses `pre-commit` for code formatting and linting. Please [install pre-commit](https://pre-commit.com/#installation) and enable it for this repository:

```bash
cd apps/whatsapp_standalone
pre-commit install
```

Pre-commit is configured to use the following tools for checking and formatting your code:

- ruff
- eslint
- prettier
- pyupgrade

### License

mit

### What it does

**WhatsApp tab right after Activity on Leads and Deals**

By default Frappe CRM places the `WhatsApp` tab near the end of the Lead and Deal tab bar. This app injects a lightweight stylesheet (`whatsapp_standalone/public/css/crm_whatsapp_tab.css`) and browser script (`whatsapp_standalone/public/js/crm_whatsapp_chat.js`) into `/crm` HTML responses via an `after_request` hook (`whatsapp_standalone/crm_ui.py`, `inject_crm_assets`) so `WhatsApp` appears immediately after `Activity` on both Leads and Deals (desktop and mobile), and keeps bullet list markers (`li`) inside WhatsApp message bubbles (`list-style-position: inside`), without modifying upstream `crm`. Both asset addresses end with a version taken from the file content (`?v=...`), because browsers keep site assets for one year. A changed asset gets a new address after a deploy.

The injected script (`crm_whatsapp_chat.js`) also fixes three WhatsApp chat UX issues in CRM (and depends on CRM's current markup, such as the message box placeholder, `.activity` rows, `[role="menuitem"]`, and `.grid-cols-12 button[title]`):

- Pressing `Enter` (without `Shift` or IME composition) in the WhatsApp message box prevents inserting a newline while keeping focus, and blocks sending when the trimmed message is blank.
- When CRM's timeline is sorted newest-first, scrolling the first `.activity` row into view is redirected to the last sibling `.activity` row so the latest WhatsApp message is shown.
- Choosing `Reply` from a message menu or picking an emoji from the emoji picker refocuses the WhatsApp message box after a short delay.

**Messages sent from the WhatsApp Business mobile app (Coexistence)**

In Coexistence mode Meta reports each message typed in the Business app as an `smb_message_echoes` webhook. `frappe_whatsapp` logs it but does not save it, so the message is missing from the CRM WhatsApp tab.

This app saves each echo as an outgoing `WhatsApp Message` (`whatsapp_standalone/echoes.py`, an `after_insert` hook on `WhatsApp Notification Log`). The message is not sent to Meta again. A one-time patch saves the echoes that are already in the log.

- Requirement: the Meta app must be subscribed to the `smb_message_echoes` webhook field.
- Supported: text messages, reactions (including removed reactions), replies (`context.id`), contacts, locations (formatted with a Google Maps link), stickers (saved as `image`), and media (`image`, `video`, `audio`, `document`, `sticker` downloaded from Graph API with MIME parameters stripped for file extensions; failed downloads still save the message row). Invalid or out-of-range echo timestamps keep the default `creation`, and changes with `"value": null` are ignored.
- Not supported yet: the `history` sync of older chats.

**Leads from incoming messages**

The first message from a number that is not yet a CRM Lead or CRM Deal creates a `CRM Lead` (`whatsapp_standalone/incoming_leads.py`, an `after_insert` hook on `WhatsApp Message`).

- The lead gets the sender's WhatsApp profile name (HTML removed, cut to 140 characters; the number if there is no usable name), `mobile_no` as `+<digits>`, source `WhatsApp` and status `New`.
- The message is linked to the lead (or the existing lead or deal). CRM links a message when it validates it, which is before the lead of a new number exists; without this link the first message is missing from the WhatsApp tab.
- A number is matched against `mobile_no` and `phone` of every Lead and Deal, ignoring spaces and the characters `+ - ( ) .`. A match means no new lead.
- A Redis lock per number makes the check and the insert one step. It is held until the request transaction commits, so two messages that arrive together cannot create two leads. Messages from one number in the same webhook share the lock. A message from another request waits at most 2 seconds for it; if it cannot get it, it is logged and skipped.
- A failure is rolled back and written to the Error Log as "WhatsApp lead create failed". The webhook still succeeds, so Meta does not retry.
- Messages saved as `Outgoing`, including Business-app echoes, never create a lead.
- Limit: a number is matched as a full digit string. A stored number without its country code is not matched.
- To change the source or the status, edit `LEAD_SOURCE` and `LEAD_STATUS` in `incoming_leads.py`. Keep `LEAD_SOURCE` equal to the source in the fixtures below.

Records shipped with the app (`whatsapp_standalone/fixtures/`):

- A `CRM Lead Source` named `WhatsApp`.
- A system `Notification` named `New WhatsApp Lead`. It fires when a `CRM Lead` is created with source `WhatsApp`, and goes to the `Sales Manager` role and the lead owner.

Frappe imports fixtures on `bench install-app` and again on every `bench migrate`. A change made to these two records in the UI is replaced by the next migrate. Edit the fixture files instead, or run `bench export-fixtures` after a UI change.

Requirements: Frappe CRM is installed, and the `New` lead status and the `Sales Manager` role exist. Without CRM the hook does nothing. Install CRM before this app: the fixtures need the CRM doctypes, and a bench without CRM has not been tested.

The notification reaches the lead owner only if the lead already has an owner when it is created. A lead created from a message has none, so at first only the `Sales Manager` role is notified.

Remove this module and its hook when Frappe CRM creates leads from WhatsApp messages by itself.

**WhatsApp and shared-mailbox email in the Activity timeline**

*WhatsApp* (`whatsapp_standalone/activity_timeline.py`): the Activity tab of a Lead or Deal shows a row for each WhatsApp message, and the Emails tab does not. The module wraps CRM's `crm.api.activities.get_activities` (`override_whitelisted_methods`). CRM runs first, so its permission check applies. The rows are plain text entries, the kind the page draws for "created this lead", so they are not email cards.

- Incoming: `Kai +919535450135 messaged walue.ai on WhatsApp: Hello`.
- Outgoing, from CRM or the Business app: `<CRM user or account name> sent a WhatsApp message to +919535450135: …`.
- A reaction: `… reacted 😂 to a WhatsApp message`. A message without text shows its type, for example `[image]`.
- A deal also shows the messages of its lead. The newest 200 messages are read (`MESSAGE_LIMIT`). Text is plain, on one line, and cut at 300 characters.
- An error while adding the rows is written to the Error Log as "WhatsApp activity rows failed", and the page still gets CRM's own entries.
- Limits: the row has the lead icon and no reply buttons, so reply from the WhatsApp tab. A new message shows after the page is refreshed. Only one app can override this CRM method on a site; `custom_crm` overrides the same method, so do not install both on one site.
- A one-time patch (`patches/remove_whatsapp_timeline_entries.py`) deletes the email-style entries an earlier version of this app made.
- Meta does not send replies to a WhatsApp Status for numbers connected to Cloud API (Coexistence), so they cannot appear.

*Email* (`whatsapp_standalone/email_linking.py`, a `before_insert` hook on `Communication`): an email of any email account that is not linked yet is linked to a `CRM Lead` by address. For a received email the sender is matched; for a sent one the recipients and cc.

- It links only when exactly one lead has such an address. With no match, or two leads on one address, the email stays unlinked.
- It runs before CRM's own handler, so CRM sees a linked email and does not create a second lead.
- Failures are written to the Error Log as "Email lead link failed"; mail is still saved.
- Limit: leads only. A deal's contact address is not matched, and mail that came in before this app was updated is not linked.

Remove the email module and its hook if CRM links shared-mailbox mail to leads by itself, and the activity module and its override if CRM shows WhatsApp in the timeline by itself.

**Webhook adapter (`whatsapp_standalone/webhook_adapter.py`)**

Overrides `frappe_whatsapp.utils.webhook.webhook` via `override_whitelisted_methods` (`allow_guest=True`) to harden Meta webhook ingestion:

- Splits multi-entry, multi-change, and multi-message/status payloads into single-item payloads, running each through upstream `post()` inside a database savepoint so one bad item does not drop the rest. When an item fails and is rolled back, its payload is stored as a `WhatsApp Notification Log` (non-raising) and included in the Error Log message.
- Normalises `contacts` and `location` messages into readable text, `sticker` messages with an `id` into `image` (so upstream downloads and CRM renders them), `unsupported` and unknown message types (including `sticker` without an `id`) into `[Unsupported message type: ...]`, missing `from` into `from_user_id`, and removed `reaction` events (missing `emoji`) into an empty emoji so `WhatsApp Message` and Activity rows record the removal.
- Skips retried messages whose `message_id` is already saved, and logs status callbacks for unknown `message_id`s without raising.
- Logs malformed or empty payloads to `WhatsApp Notification Log` and returns 200.

**Template parameters and media (`whatsapp_standalone/template_params.py`, `whatsapp_standalone/template_media.py`)**

Extends `WhatsApp Message` via `extend_doctype_class`:

- `populate_template_params` resolves `Link` fields pointing to `User` (such as `lead_owner`) to the user's `full_name` via `doc.flags.custom_ref_doc` whenever `template` is set and `message_id` is empty, leaving `body_param` and existing `custom_ref_doc` untouched.
- `WhatsAppMessageTemplateMediaMixin` populates `attach` from `template.sample` in `before_insert` (when `template` is set and `message_id` is empty), and in `notify` enforces the Marketing resend cooldown, replaces upstream's hardcoded `document.pdf` filename with `File.file_name` (or the decoded basename), and adds the `VIDEO` header component that upstream `send_template` omits.

**Template deletion and sync (`whatsapp_standalone/template_sync.py`)**

- Extends `WhatsApp Templates` without changing upstream `frappe_whatsapp`: deleting a local template sends the Meta DELETE request by template name, then allows Frappe to remove the document only after Meta accepts deletion or reports that the template no longer exists. Templates whose `status` is `PENDING_DELETION` (case-insensitive, surrounding whitespace ignored) and sync-cleanup deletions (`skip_meta_template_delete`) skip the Meta DELETE request and allow normal local deletion.
- Deleting a template that `WhatsApp Message` rows link to keeps those messages. Before anything else, the app checks for other links: a `WhatsApp Notification`, a `Bulk WhatsApp Message` or any non-message record that links to the template still blocks the delete (error names the record; no Meta request is sent). If only messages link to it, the app saves one `WhatsApp Template Archive` row (searchable metadata fields plus a `snapshot` JSON of the template: header, body, footer, buttons, status, category, language, Meta id, account), then clears `template` on those messages and sets their new read-only `template_archive` field in one query (their `modified` time is not changed). The CRM chat view (body, header, footer and media header) and reply quotes read the template text from the archive when the template is gone. Sending paths are unchanged: a deleted template cannot be sent. The same path runs for `PENDING_DELETION` templates and for sync cleanup; only the Meta request is skipped for them. A failed Meta delete creates no archive row and detaches nothing.
- The `template_archive` Custom Field and the `WhatsApp Template Archive` DocType are installed by `bench migrate`. Archive rows are read-only (System Manager); they cannot be created or edited by hand.
- A Meta deletion error such as an invalid token or permission failure keeps the Frappe document and shows the remote error; it is not treated as a successful local deletion.
- “Sync from Meta” requires read permission on `WhatsApp Account` and read, create, write, and delete permissions on `WhatsApp Templates`. Account and template listings respect user-level record permissions, and each existing template is checked for write permission before it is updated. Sync fetches all pages once per accessible active account, then uses that same complete response to update templates and reconcile deletions.
- Reconciliation is scoped to the account and template name. Because upstream requires `template_name` to be unique, only one language variant is stored per template name: an active existing language is retained when possible; otherwise the active variant with the normalized, lexicographically first language code is selected. Language-code case and hyphen/underscore differences are normalized without dropping region subtags.
- Local rows are removed only when a name is absent from Meta or every returned language variant is `PENDING_DELETION`. Frappe's document deletion lifecycle handles cleanup; if a local link prevents deletion, the row is retained and a warning is logged. Sync skips only the remote DELETE request for this local cleanup.
- A Meta API failure, incomplete page, or malformed response—including an invalid pagination cursor—leaves local rows unchanged for that account. A DELETE response must explicitly contain `success: true`; only the current request's clear “template not found” response is treated as already deleted, while other rejections or ambiguous responses block local deletion.

**CRM chat view (`whatsapp_standalone/chat_view.py`)**

Overrides `crm.api.whatsapp.get_whatsapp_messages` via `override_whitelisted_methods` and hooks `WhatsApp Message` `on_update`:

- Runs CRM's original `get_whatsapp_messages` first so CRM's permission checks apply unchanged.
- Prepends image, video, or document links above template bodies, escaping HTML and entity-encoding characters read by CRM's `formatWhatsAppMessage`.
- Turns standalone `https://maps.google.com/?q=<lat>,<lng>` links in non-template text messages into clickable underlined `<a>` links in the CRM chat.
- Resolves cross-record reactions (latest wins, empty removes) and reply quotes when the customer phone number matches and the current user has read permission on the row's reference document (unlinked rows allowed; deleted reference documents hide only that row and permission checks pass `print_logs=False` so `message_log` is untouched). Cross-record template quotes render `WhatsApp Templates.template` with `template_parameters`, `reply_message` is always a string (`[<content_type>]` or `""` when empty), and `reply_to` falls back to the replying message's `name` when the target is not in the returned list.
- Converts `None` to `""` for `message`, `reply_message` on reply rows, and `template` on `Template` rows (without adding absent keys), even if other decorations fail.
- Publishes the `whatsapp_message` realtime event with `after_commit=True` so CRM reloads after the transaction commits.

**Delivery failure reasons (`whatsapp_standalone/delivery_errors.py`)**

- Stores `failure_code`, `failure_reason`, and `failed_at` (Custom Field fixtures on `WhatsApp Message`) from Meta `failed` status webhooks, and clears them on `delivered` or `read`.
- Displays the failure reason under failed messages in the CRM chat view (replacing `/files/` or `/private/files/` paths on failed image/video messages so CRM renders the note).
- For code `131049` (per-user marketing template limit), shows a clear explanation and blocks resending Marketing templates (checked in `notify` when `template` is set and `message_id` is empty) to that number for `RESEND_WAIT_HOURS` (24 hours) unless an incoming message arrives at or after the latest matching `failed_at`.

**Database indexes (`whatsapp_standalone/indexes.py`)**

- Registers `ensure_whatsapp_message_indexes` on `after_sync` (runs after `sync_fixtures` on fresh install) and `after_migrate` (runs after `sync_fixtures` on site migrate) to idempotently create indexes on `WhatsApp Message` for `message_id`, `reply_to_message_id`, `(type, failure_code, failed_at)`, and `(type, creation)`, skipping any index whose columns are not yet present.

**Media file names (`whatsapp_standalone/media_files.py`)**

- Extends `File` via `extend_doctype_class` (`WhatsAppMediaFileMixin`) to strip trailing `; codecs=...` MIME parameters following a file extension from `file_name` in `before_insert` when `attached_to_doctype == "WhatsApp Message"`, so voice notes like `.ogg; codecs=opus` are saved as `.ogg` and served with the right `Content-Type`.

### Tests

The tests use stub modules, so no site is needed. Run them from the bench directory (the folder that holds `apps/` and `env/`):

```bash
env/bin/python -m unittest whatsapp_standalone.test_crm_ui whatsapp_standalone.test_echoes whatsapp_standalone.test_incoming_leads whatsapp_standalone.test_email_linking whatsapp_standalone.test_activity_timeline whatsapp_standalone.patches.test_remove_whatsapp_timeline_entries whatsapp_standalone.test_fixtures whatsapp_standalone.test_template_media whatsapp_standalone.test_webhook_adapter whatsapp_standalone.test_template_params whatsapp_standalone.test_chat_view whatsapp_standalone.test_delivery_errors whatsapp_standalone.test_indexes whatsapp_standalone.test_media_files whatsapp_standalone.test_template_sync
```
