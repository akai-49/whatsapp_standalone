(function initCrmWhatsAppChat() {
	"use strict";

	const MESSAGE_BOX_PLACEHOLDER = "Type your message here...";
	const ACTIVITY_ROW_SELECTOR = ".activity";
	const MENU_ITEM_SELECTOR = '[role="menuitem"]';
	const REPLY_MENU_LABEL = "Reply";
	const MESSAGE_BAR_SELECTOR = ".items-end";
	const EMOJI_BUTTON_SELECTOR = ".grid-cols-12 button[title]";
	const FOCUS_DELAY_MS = 50;

	// The same emoji list serves the message box and reactions on a message row.
	let isReacting = false;

	/**
	 * Return the localized placeholder string used by CRM's WhatsApp message box.
	 */
	function getMessageBoxPlaceholder() {
		return typeof window.__ === "function"
			? window.__(MESSAGE_BOX_PLACEHOLDER)
			: MESSAGE_BOX_PLACEHOLDER;
	}

	/**
	 * Return true when `element` is the CRM WhatsApp message textarea.
	 */
	function isWhatsAppMessageBox(element) {
		return (
			element instanceof HTMLTextAreaElement &&
			element.placeholder === getMessageBoxPlaceholder()
		);
	}

	/**
	 * Find the CRM WhatsApp message textarea currently rendered on the page.
	 */
	function findWhatsAppMessageBox() {
		const textareas = document.querySelectorAll("textarea");
		for (let i = 0; i < textareas.length; i += 1) {
			if (isWhatsAppMessageBox(textareas[i])) {
				return textareas[i];
			}
		}
		return null;
	}

	/**
	 * Prevent newline insertion on Enter in the WhatsApp box, and block blank sends.
	 */
	function handleKeydown(event) {
		if (event.key !== "Enter" || event.shiftKey || event.isComposing) {
			return;
		}
		if (!isWhatsAppMessageBox(event.target)) {
			return;
		}

		event.preventDefault();
		if (!event.target.value.trim()) {
			event.stopPropagation();
		}
	}

	/**
	 * Focus the WhatsApp message box after popover/dropdown focus restoration settles.
	 */
	function focusMessageBoxAfterDelay() {
		setTimeout(function focusMessageBox() {
			const box = findWhatsAppMessageBox();
			if (box) {
				box.focus();
			}
		}, FOCUS_DELAY_MS);
	}

	/**
	 * Refocus the WhatsApp message box after clicking Reply or picking an emoji.
	 */
	function handleClick(event) {
		if (!(event.target instanceof Element) || !findWhatsAppMessageBox()) {
			return;
		}

		const box = findWhatsAppMessageBox();
		if (event.target.closest(ACTIVITY_ROW_SELECTOR)) {
			isReacting = true;
		} else if (box.closest(MESSAGE_BAR_SELECTOR)?.contains(event.target)) {
			isReacting = false;
		}

		const menuItem = event.target.closest(MENU_ITEM_SELECTOR);
		const isReplyClick = Boolean(
			menuItem && menuItem.textContent.trim() === REPLY_MENU_LABEL
		);
		const isEmojiClick = !isReacting && Boolean(event.target.closest(EMOJI_BUTTON_SELECTOR));

		if (isReplyClick || isEmojiClick) {
			focusMessageBoxAfterDelay();
		}
	}

	/**
	 * Redirect CRM's first-row scrollIntoView to the last sibling row in WhatsApp view.
	 */
	function installScrollIntoViewWrapper() {
		const nativeScrollIntoView = Element.prototype.scrollIntoView;
		if (typeof nativeScrollIntoView !== "function") {
			return;
		}

		/**
		 * Scroll the newest (last) WhatsApp row when CRM targets the first `.activity` row.
		 */
		Element.prototype.scrollIntoView = function scrollIntoViewWrapper() {
			let target = this;
			if (
				this instanceof Element &&
				findWhatsAppMessageBox() &&
				this.matches(ACTIVITY_ROW_SELECTOR) &&
				this.parentElement
			) {
				const siblings = Array.prototype.filter.call(
					this.parentElement.children,
					function isActivityRow(child) {
						return child.matches(ACTIVITY_ROW_SELECTOR);
					}
				);
				if (siblings.length > 1 && siblings[0] === this) {
					target = siblings[siblings.length - 1];
				}
			}
			return nativeScrollIntoView.apply(target, arguments);
		};
	}

	document.addEventListener("keydown", handleKeydown, true);
	document.addEventListener("click", handleClick, true);
	installScrollIntoViewWrapper();
})();
