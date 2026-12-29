"""Reads order emails from Gmail over IMAP. The mailbox is opened read-only and is never changed."""
import email
import email.policy
import html
import imaplib
import re


def _text(msg):
    part = msg.get_body(("plain",))
    plain = part.get_content() if part else ""
    part = msg.get_body(("html",))
    rich = part.get_content() if part else ""
    if rich:
        rich = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", rich)
        rich = re.sub(r"(?i)<(br|/p|/tr|/div|/li|/h\d|/table)[^>]*>", "\n", rich)
        rich = html.unescape(re.sub(r"(?s)<[^>]+>", " ", rich))
        rich = re.sub(r"[ \t\xa0\u200c\u034f]+", " ", rich)
        rich = re.sub(r"\n\s*\n+", "\n", rich).strip()
    # Many shops send a stub as the plain part, so use it only when it clearly says more.
    return rich if rich and len(rich) * 2 > len(plain) else plain


def parse(raw):
    m = email.message_from_bytes(raw, policy=email.policy.default)
    pdf = None
    for a in m.iter_attachments():
        if a.get_content_type() == "application/pdf" or (a.get_filename() or "").lower().endswith(".pdf"):
            data = a.get_payload(decode=True) or b""
            if data[:5] == b"%PDF-" and len(data) < 15_000_000:
                pdf = data
                break
    # Gmail writes the first Authentication-Results itself. A pass means the sender's domain is genuine.
    auth = str((m.get_all("Authentication-Results") or [""])[0])
    genuine = auth.strip().startswith("mx.google.com") and "dmarc=pass" in auth
    head = f"From: {m['from']}\nDate: {m['date']}\nSubject: {m['subject']}\n\n"
    return {"subject": str(m["subject"] or "(no subject)"), "text": head + _text(m), "pdf": pdf, "genuine": genuine}


def fetch(user, password, query, seen, limit=40, connect=imaplib.IMAP4_SSL):
    """Yields (message_id, parsed) for matching messages not already in `seen`, oldest first."""
    box = connect("imap.gmail.com")
    try:
        box.login(user, password)
        # \\All is "All Mail" in any language; purchases often skip the inbox.
        folder = "INBOX"
        for line in box.list()[1]:
            line = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)
            if "\\All" in line:
                folder = re.search(r'("(?:[^"\\]|\\.)*"|\S+)$', line).group(1)
        if box.select(folder, readonly=True)[0] != "OK":
            raise RuntimeError("Couldn't open the Gmail mailbox.")
        q = query.replace("\\", "").replace('"', '\\"')
        typ, data = box.uid("SEARCH", "X-GM-RAW", f'"{q}"')
        if typ != "OK":
            raise RuntimeError("Gmail rejected the search in GMAIL_QUERY.")
        done = 0
        for uid in (data[0] or b"").split():
            if done >= limit:
                break
            typ, d = box.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            h = next((x[1] for x in d if isinstance(x, tuple)), b"")
            found = re.search(rb"<[^>]+>", h)
            mid = found.group(0).decode("ascii", "replace") if found else f"{user}:{uid.decode()}"
            if mid in seen:
                continue
            typ, d = box.uid("FETCH", uid, "(BODY.PEEK[])")
            raw = next((x[1] for x in d if isinstance(x, tuple)), None)
            if raw:
                done += 1
                yield mid, parse(raw)
    finally:
        try:
            box.logout()
        except Exception:
            pass
