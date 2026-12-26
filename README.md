### WhatsApp Standalone

WhatsApp extensions for Frappe CRM 16.10 and `frappe_whatsapp`: the WhatsApp chat on leads and deals, sync of the messages from the Business app (Coexistence), automatic leads from new numbers, Activity timeline rows, and shared-mailbox email linking.

### Installation

You can install this app using the [bench](https://github.com/frappe/bench) CLI:

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch version-16
bench install-app whatsapp_standalone
```

Install [Frappe CRM](https://github.com/frappe/crm) and [`frappe_whatsapp`](https://github.com/shridarpatil/frappe_whatsapp) on the site first. Do not install Frappe's own `whatsapp` app on the same site, because this app answers the calls of that app.

This app is a temporary solution until `msuite_whatsapp` takes over WhatsApp on the site. Install `msuite_whatsapp` first, because it copies the messages of the site. Then uninstall this app. Both apps answer the same calls of CRM and the webhook of Meta, and Frappe uses only the app that was installed last. While both are installed, the Activity tab can show a message twice.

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

**WhatsApp chat on Leads and Deals (`whatsapp_standalone/chat_view.py`, `whatsapp_standalone/chat_send.py`)**

CRM 16.10 draws its WhatsApp chat with the screens of Frappe's own `whatsapp` app, and shows the tab only with that app. A site with `frappe_whatsapp` has no tab. This app answers the server calls of these screens from the records of `frappe_whatsapp` (`override_whitelisted_methods`). It changes no upstream app and needs no other frontend.

| Call of the chat | What this app does |
|---|---|
| `crm.api.whatsapp.is_whatsapp_enabled` | Shows the tab when an active `WhatsApp Account` has **Is Default Outgoing**. |
| `whatsapp.whatsapp.api.messages.get_messages` | Returns the messages of the lead or deal. The page of a deal also asks for its lead, and gets those messages if the user may read the lead. |
| `whatsapp.whatsapp.api.messages.get_conversation` | Returns the account that the chat sends from. |
| `whatsapp.whatsapp.api.messages.send_message` | Sends a text, a file with a caption, or a reply. |
| `whatsapp.whatsapp.api.messages.react_to_message` | Sends a reaction, or takes it back. |
| `whatsapp.whatsapp.doctype.wa_template.wa_template.get_sendable_templates` | Lists the templates for the record, with its values in the text. |
| `whatsapp.whatsapp.api.messages.send_template` | Sends one of these templates. |

*Access.* The user needs the role `Sales User`, `Sales Manager` or `System Manager`, and the read permission on the lead or deal.

*Read.*

- A template shows its header, text, footer and buttons, with the values that were sent. Its image, video or document is above the text. The text of a deleted template comes from the `WhatsApp Template Archive`.
- A reply shows its quote, and a message shows the newest reaction of each side. A quote or a reaction from another record shows only if the phone number is the same and the user may read that record.
- A `https://maps.google.com/?q=<lat>,<lng>` address in a text is a link.
- An error in these additions goes to the Error Log as "WhatsApp chat view decoration failed". The chat still shows the messages.
- Each saved `WhatsApp Message` of a record sends the realtime event `whatsapp_message` after the commit, so an open chat shows it without a reload.

*Send.*

- Messages go out through `frappe_whatsapp`, from the default outgoing account.
- The template list has the approved templates of this account. **For DocType** of the template is the DocType of the record, or empty.
- A reply goes to the number of the quoted message, because the record can have another number by now.
- `frappe_whatsapp` saves a message only after Meta accepts it. If Meta refuses it, the user sees the reason of Meta. If Meta does not answer, the user sees "WhatsApp did not answer. Try again later."

*Limits.*

- The chat needs CRM 16.10. An older CRM calls other methods.
- CRM shows a notice when the customer did not write for 24 hours, but it does not stop a text. Meta does not deliver such a text. Send a template.
- An audio file goes without its caption, and the chat does not show the caption.
- A sent template has no tick until Meta reports its status.
- **Create** in the template dialog opens the CRM settings without a WhatsApp page, because that page belongs to Frappe's `whatsapp` app. Create a template in Desk (`WhatsApp Templates`).
- A CRM automation does not start from a WhatsApp message.

**Tab order and style (`whatsapp_standalone/crm_ui.py`)**

An `after_request` hook (`inject_crm_assets`) adds a stylesheet and a script to the `/crm` page, without a change in `crm`:

- `public/css/crm_whatsapp_tab.css` puts the `WhatsApp` tab right after `Activity`, on desktop and mobile. It also shows the bullets of a list, and gives the player of a voice note its normal width. These two rules count only in the chat, not in comments or calls.
- `public/js/crm_whatsapp_chat.js` opens the chat at the newest message when the CRM setting is **Newest First**. CRM alone scrolls to the oldest message then.

Both files depend on the markup of CRM 16.10 (`[role="tablist"]`, `[role="log"]`, `.activity`). Their addresses end with a version from the file content (`?v=...`), because browsers keep site assets for one year. A changed file gets a new address after a deploy.

**CRM bell and waiting time (`whatsapp_standalone/reply_alerts.py`)**

CRM 16.10 rings its bell when a customer writes, and shows how long a customer waits for an answer. It does this for emails and for the messages of Frappe's own `whatsapp` app. An `on_update` hook on `WhatsApp Message` does the same for `frappe_whatsapp`:

- It saves the time of the message on the lead or deal (`last_inbound_at`, `last_outbound_at`), through `crm.api.interactions.record`.
- A message from a customer rings the bell of each assigned user, or of the owner when nobody is assigned. A click opens the WhatsApp tab.
- A reaction does not count.
- A failure goes to the Error Log as "WhatsApp reply alert failed". The message stays.

**Messages sent from the WhatsApp Business mobile app (Coexistence)**

In Coexistence mode Meta reports each message typed in the Business app as an `smb_message_echoes` webhook. `frappe_whatsapp` logs it but does not save it, so the message is missing from the CRM WhatsApp tab.

This app saves each echo as an outgoing `WhatsApp Message` (`whatsapp_standalone/echoes.py`, an `after_insert` hook on `WhatsApp Notification Log`). The message is not sent to Meta again. A one-time patch saves the echoes that are already in the log.

- Requirement: the Meta app must be subscribed to the `smb_message_echoes` webhook field.
- Supported: text messages, reactions (including removed reactions), replies (`context.id`), contacts, locations (formatted with a Google Maps link), stickers (saved as `image`), and media (`image`, `video`, `audio`, `document`, `sticker` downloaded from Graph API with MIME parameters stripped for file extensions; failed downloads still save the message row). Invalid or out-of-range echo timestamps keep the default `creation`, and changes with `"value": null` are ignored.
- Not supported yet: the `history` sync of older chats.

**Links to leads and deals, and new leads (`whatsapp_standalone/incoming_leads.py`)**

Each WhatsApp message is linked to the lead or deal of its number, so it shows in the chat and in the Activity tab. CRM 16.10 links only the messages of Frappe's own `whatsapp` app. The first message from a number that is not yet a CRM Lead or CRM Deal creates a `CRM Lead`.

- The lead gets the sender's WhatsApp profile name (HTML removed, cut to 140 characters; the number if there is no usable name), `mobile_no` as `+<digits>`, source `WhatsApp` and status `New`.
- An incoming message gets its link after the insert (`after_insert` hook). An outgoing message gets it before the save (`validate` hook), also when it comes from Desk, an automation or the Business app. A link that is already set stays, also a link to another document.
- If many records have the number, the record with the newest linked message wins. Without such a message, a lead comes before a deal.
- A one-time patch (`patches/link_unlinked_messages.py`) links the messages from before this version. It also restores the file address (`attach`) of a message that lost it in a failed upload.
- A number is matched against `mobile_no` and `phone` of every Lead and Deal, ignoring spaces and the characters `+ - ( ) .`. A match means no new lead.
- A Redis lock per number makes the check and the insert one step. It is held until the request transaction commits, so two messages that arrive together cannot create two leads. Messages from one number in the same webhook share the lock. A message from another request waits at most 2 seconds for it; if it cannot get it, it is logged and skipped.
- A failure is rolled back and written to the Error Log as "WhatsApp lead create failed". The webhook still succeeds, so Meta does not retry. For an outgoing message the entry is "WhatsApp message link failed", and the message is saved without the link.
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
- A deal also shows the messages of its lead, if the user may read the lead. The newest 200 messages are read (`MESSAGE_LIMIT`). Text is plain, on one line, and cut at 300 characters.
- An error while adding the rows is written to the Error Log as "WhatsApp activity rows failed", and the page still gets CRM's own entries.
- Limits: the row has the lead icon and no reply buttons, so reply from the WhatsApp tab. A new message shows after the page is refreshed.
- `custom_crm` overrides the same CRM method, and Frappe uses only one override. When the one of `custom_crm` wins, it calls the `crm_activity_extensions` hook, and `extend_activities` adds the same rows.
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

- Splits multi-entry, multi-change, and multi-message/status payloads into single-item payloads, running each through upstream `post()` inside a database savepoint so one bad item does not drop the rest. When an item fails and is rolled back, its payload is stored as a `WhatsApp Notification Log` (non-raising) and included in the Error Log message. An app that saves files in S3 can commit during an item, and this removes the savepoint. Then the adapter rolls back all that is not committed.
- Normalises `contacts` and `location` messages into readable text, `sticker` messages with an `id` into `image` (so upstream downloads and CRM renders them), `unsupported` and unknown message types (including `sticker` without an `id`) into `[Unsupported message type: ...]`, missing `from` into `from_user_id`, and removed `reaction` events (missing `emoji`) into an empty emoji so `WhatsApp Message` and Activity rows record the removal.
- Skips retried messages whose `message_id` is already saved, and logs status callbacks for unknown `message_id`s without raising.
- Logs malformed or empty payloads to `WhatsApp Notification Log` and returns 200.

**Template parameters and media (`whatsapp_standalone/template_params.py`, `whatsapp_standalone/template_media.py`)**

Extends `WhatsApp Message` via `extend_doctype_class`:

- `populate_template_params` resolves `Link` fields pointing to `User` (such as `lead_owner`) to the user's `full_name` via `doc.flags.custom_ref_doc` whenever `template` is set and `message_id` is empty, leaving `body_param` and existing `custom_ref_doc` untouched.
- `WhatsAppMessageTemplateMediaMixin` populates `attach` from `template.sample` in `before_insert` (when `template` is set and `message_id` is empty), and in `notify` enforces the Marketing resend cooldown, replaces upstream's hardcoded `document.pdf` filename with the name of the oldest `File` at that address (or the decoded basename), and adds the `VIDEO` header component that upstream `send_template` omits.
- `notify` runs for every message, also from Desk or an automation. It uploads a private file to Meta. When Meta does not answer, or answers with a page that is not JSON, it raises "WhatsApp did not answer. Try again later." and writes the cause to the Error Log as "WhatsApp send failed".

**Template deletion and sync (`whatsapp_standalone/template_sync.py`)**

- Extends `WhatsApp Templates` without changing upstream `frappe_whatsapp`: deleting a local template sends the Meta DELETE request by template name, then allows Frappe to remove the document only after Meta accepts deletion or reports that the template no longer exists. Templates whose `status` is `PENDING_DELETION` (case-insensitive, surrounding whitespace ignored) and sync-cleanup deletions (`skip_meta_template_delete`) skip the Meta DELETE request and allow normal local deletion.
- Deleting a template that `WhatsApp Message` rows link to keeps those messages. Before anything else, the app checks for other links: a `WhatsApp Notification`, a `Bulk WhatsApp Message` or any non-message record that links to the template still blocks the delete (error names the record; no Meta request is sent). If only messages link to it, the app saves one `WhatsApp Template Archive` row (searchable metadata fields plus a `snapshot` JSON of the template: header, body, footer, buttons, status, category, language, Meta id, account), then clears `template` on those messages and sets their new read-only `template_archive` field in one query (their `modified` time is not changed). The CRM chat view (body, header, footer and media header) and reply quotes read the template text from the archive when the template is gone. Sending paths are unchanged: a deleted template cannot be sent. The same path runs for `PENDING_DELETION` templates and for sync cleanup; only the Meta request is skipped for them. A failed Meta delete creates no archive row and detaches nothing.
- The `template_archive` Custom Field and the `WhatsApp Template Archive` DocType are installed by `bench migrate`. Archive rows are read-only (System Manager); they cannot be created or edited by hand.
- A Meta deletion error such as an invalid token or permission failure keeps the Frappe document and shows the remote error; it is not treated as a successful local deletion.
- “Sync from Meta” requires read permission on `WhatsApp Account` and read, create, write, and delete permissions on `WhatsApp Templates`. Account and template listings respect user-level record permissions, and each existing template is checked for write permission before it is updated. Sync fetches all pages once per accessible active account, then uses that same complete response to update templates and reconcile deletions.
- Reconciliation is scoped to the account and template name. Because upstream requires `template_name` to be unique, only one language variant is stored per template name: an active existing language is retained when possible; otherwise the active variant with the normalized, lexicographically first language code is selected. Language-code case and hyphen/underscore differences are normalized without dropping region subtags.
- Local rows are removed only when a name is absent from Meta or every returned language variant is `PENDING_DELETION`. Frappe's document deletion lifecycle handles cleanup; if a local link prevents deletion, the row is retained and a warning is logged. Sync skips only the remote DELETE request for this local cleanup.
- A Meta API failure, incomplete page, or malformed response—including an invalid pagination cursor—leaves local rows unchanged for that account. A DELETE response must explicitly contain `success: true`; only the current request's clear “template not found” response is treated as already deleted, while other rejections or ambiguous responses block local deletion.

**Delivery failure reasons (`whatsapp_standalone/delivery_errors.py`)**

- Stores `failure_code`, `failure_reason`, and `failed_at` (Custom Field fixtures on `WhatsApp Message`) from Meta `failed` status webhooks, and clears them on `delivered` or `read`.
- The chat shows `failure_reason` under a failed message.
- For code `131049` (per-user marketing template limit), shows a clear explanation and blocks resending Marketing templates (checked in `notify` when `template` is set and `message_id` is empty) to that number for `RESEND_WAIT_HOURS` (24 hours) unless an incoming message arrives at or after the latest matching `failed_at`.

**Database indexes (`whatsapp_standalone/indexes.py`)**

- Registers `ensure_whatsapp_message_indexes` on `after_sync` (runs after `sync_fixtures` on fresh install) and `after_migrate` (runs after `sync_fixtures` on site migrate) to idempotently create indexes on `WhatsApp Message` for `message_id`, `reply_to_message_id`, `(type, failure_code, failed_at)`, and `(type, creation)`, skipping any index whose columns are not yet present.

**Files of messages (`whatsapp_standalone/media_files.py`)**

Extends `File` via `extend_doctype_class` (`WhatsAppMediaFileMixin`):

- A received file is private, and so is a file from the Business app. Before this version they were public. Older files keep their setting.
- A user who may read the lead or deal of a message may open its file.
- A `; codecs=...` part after a file extension is removed from the name. A voice note `.ogg; codecs=opus` is saved as `.ogg` and served with the right `Content-Type`.

Send and names:

- Meta cannot open the address of a private file. `send_private_media_by_id` uploads such a file to Meta, and the message carries the media id. A public file and the file of a template go as a link.
- Frappe gives equal content one address, so an address can have many `File` rows with different names. A message carries the name of the last upload of its sender, else the oldest name.
- Limit: a received document shows the random name that `frappe_whatsapp` gives it.
- Limit: with the app `frappe_s3_attachment`, each logged-in user who has the link can open a file in S3, because that app checks no permission. To keep received files on the disk of the site, set `ignore_s3_upload_for_doctype` to `["Data Import", "WhatsApp Message"]` in the Site Config.

### Tests

The tests mock `frappe` and Meta, so no site is needed. The test of the chat script needs `node`, and is skipped without it. This command runs all of them. Run it from the bench directory (the folder that holds `apps/` and `env/`):

```bash
env/bin/python -m unittest discover -s apps/whatsapp_standalone/whatsapp_standalone -t apps/whatsapp_standalone -p 'test_*.py'
```
