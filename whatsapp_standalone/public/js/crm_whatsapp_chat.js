(function showNewestWhatsAppMessage() {
	"use strict";

	const CHAT_ROW_SELECTOR = '[role="log"] .activity';
	const nativeScrollIntoView = Element.prototype.scrollIntoView;

	/**
	 * Scroll to the newest message of a WhatsApp chat when CRM scrolls to the oldest one.
	 *
	 * With the CRM setting "Newest First", CRM scrolls to the first `.activity` row. A chat has its
	 * newest message at the end. A click on a quote also scrolls to a message, but that call passes
	 * `block`, so it stays as it is.
	 *
	 * @param {boolean|ScrollIntoViewOptions} [options] The options of the browser function.
	 */
	Element.prototype.scrollIntoView = function scrollIntoViewWrapper(options) {
		let target = this;
		if (!options?.block && this.matches(CHAT_ROW_SELECTOR)) {
			const rows = this.parentElement.querySelectorAll(":scope > .activity");
			if (rows[0] === this) {
				target = rows[rows.length - 1];
			}
		}
		nativeScrollIntoView.call(target, options);
	};
})();
