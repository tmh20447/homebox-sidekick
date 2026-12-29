"""Settings, all from environment variables (the Unraid template)."""
import os
from zoneinfo import ZoneInfo


def _s(name, default=""):
    return (os.environ.get(name) or default).strip()


def _n(name, default, cast=int):
    try:
        return cast(_s(name) or default)
    except ValueError:
        return default


HOMEBOX_URL = _s("HOMEBOX_URL").rstrip("/")
HOMEBOX_API_KEY = _s("HOMEBOX_API_KEY")
HOMEBOX_PUBLIC_URL = (_s("HOMEBOX_PUBLIC_URL") or HOMEBOX_URL).rstrip("/")
ANTHROPIC_API_KEY = _s("ANTHROPIC_API_KEY")
ANTHROPIC_URL = _s("ANTHROPIC_URL", "https://api.anthropic.com").rstrip("/")
CLAUDE_MODEL = _s("CLAUDE_MODEL", "claude-sonnet-5-6")
MAX_AI_CALLS_PER_DAY = _n("MAX_AI_CALLS_PER_DAY", 150)
APP_PASSWORD = _s("APP_PASSWORD")
# Up to two mailboxes, each (address, app password).
GMAIL = [(u, p) for u, p in ((_s("GMAIL_USER"), _s("GMAIL_APP_PASSWORD").replace(" ", "")),
                             (_s("GMAIL_USER_2"), _s("GMAIL_APP_PASSWORD_2").replace(" ", ""))) if u and p]
AUTO_ADD = _s("AUTO_ADD", "yes").lower() in ("yes", "true", "1", "on")
GMAIL_QUERY = _s("GMAIL_QUERY", 'newer_than:14d (category:purchases OR subject:(receipt OR invoice OR "order confirmation" OR "your order"))')
GMAIL_CHECK_MINUTES = max(5, _n("GMAIL_CHECK_MINUTES", 60))
# Emailed receipts that aren't inventory (groceries, subscriptions...) go to this HomeBox collection when it exists,
# so they don't count toward the value of your belongings.
RECEIPTS_COLLECTION = _s("RECEIPTS_COLLECTION", "Receipts")
EMAIL_MIN_PRICE = _n("EMAIL_MIN_PRICE", 0.0, float)
HA_WEBHOOK_URL = _s("HA_WEBHOOK_URL")
WARRANTY_DAYS = sorted({int(x) for x in _s("WARRANTY_DAYS", "30,7,1").split(",") if x.strip().isdigit()})
ALERT_HOUR = min(23, max(0, _n("ALERT_HOUR", 9)))
DATA_DIR = _s("DATA_DIR", "/data")
try:
    TZ = ZoneInfo(_s("TZ", "UTC"))
except Exception:
    TZ = ZoneInfo("UTC")
MAX_UPLOAD = 20 * 1024 * 1024
