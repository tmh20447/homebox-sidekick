# Changelog

## [1.1.1]
- An order paid with Klarna, Affirm, PayPal, Afterpay, Sezzle or Link no longer shows up twice. The store's own receipt is kept, whichever email arrives first. If the payment email's copy was already added, it is archived, not deleted.
- PayPal's shipping notices are no longer read as purchases.

## [1.1.0]
- Emailed groceries, subscriptions and other receipts that aren't belongings go to a separate HomeBox collection named `Receipts`, sorted into Groceries, Subscriptions and Other, so they no longer count toward your inventory's value. Without that collection, nothing changes.
- Setup has a **Move old receipts** button that copies earlier ones there and archives the originals.

## [1.0.1]
- Emailed purchases now match items you already typed in for the same purchase, instead of adding a second copy.
- Refund emails with the original invoice attached are no longer added as purchases.
- Emailed purchases with no price wait for review.

## [1.0.0]
- Read receipts and labels from photos and PDFs with Claude, with review before saving.
- Watch up to two Gmail mailboxes and add purchases to HomeBox automatically, receipt attached.
- List items missing a price, photo, receipt or manual, and fix them from a phone.
- Warranty alerts through a Home Assistant webhook.
