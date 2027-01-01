# HomeBox Sidekick

An add-on for [HomeBox](https://github.com/sysadminsmedia/homebox). HomeBox itself is not modified, and nothing in it is ever deleted.

- **Receipts:** take a photo or upload a PDF. Claude fills in store, date, price, model and warranty. You approve before it saves.
- **Gmail:** watches up to two mailboxes, read-only. Purchases are added automatically with the receipt attached and the tag `Auto-added`. Lasting things get their own item; groceries, services and other purchases become one entry per receipt, kept in a separate HomeBox collection named `Receipts` if you create one, so they don't count toward your inventory's value. When a store and a payment service (Klarna, Affirm, PayPal, Afterpay, Sezzle, Link) both email about one order, only the store's receipt is kept. Emails whose sender Gmail could not verify, purchases with no price, and prices not in dollars, wait for review. Set `AUTO_ADD` to `no` to review everything.
- **Missing info:** lists items with no price, photo, receipt or manual, and lets you fix them from your phone.
- **Warranty alerts:** sent through a Home Assistant webhook.

Tested against HomeBox v0.27.1.

## Install on Unraid

    wget -O /boot/config/plugins/dockerMan/templates-user/my-homebox-sidekick.xml https://raw.githubusercontent.com/tmh20447/homebox-sidekick/main/templates/homebox-sidekick.xml

Then **Docker > Add Container**, choose the `homebox-sidekick` template, fill in the keys and click **Apply**.
After that, updates show up on Unraid's Docker page like any other container.

## What leaves your network

Receipts, label photos and emails matching `GMAIL_QUERY` are sent to the Claude API. Nothing is sent without `ANTHROPIC_API_KEY`.

## Tests

Point them at a disposable HomeBox, never your real one:

    HOMEBOX_URL=http://127.0.0.1:7745 HOMEBOX_API_KEY=... python -m pytest tests

Built with AI assistance (Claude).
