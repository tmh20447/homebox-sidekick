"""Adds new settings to an existing template and moves untouched old defaults forward. Never prints values."""
import shutil, sys, xml.etree.ElementTree as ET
new, old = sys.argv[1:3]
OLD = {"GMAIL_QUERY": "category:purchases newer_than:14d", "EMAIL_MIN_PRICE": "100", "MAX_AI_CALLS_PER_DAY": "60"}
t = ET.parse(old); root = t.getroot()
have = {c.get("Target"): c for c in root.findall("Config")}
done = []
IMAGE = "ghcr.io/tmh20447/homebox-sidekick:latest"
repo = root.find("Repository")
if repo.text == "homebox-sidekick:local":
    repo.text = IMAGE; done.append("image now comes from GitHub")
for c in ET.parse(new).getroot().findall("Config"):
    k = c.get("Target")
    if k not in have:
        root.append(c); done.append("added " + k)
    elif k in OLD and (have[k].text or "").strip() in ("", OLD[k]):
        have[k].text = c.text; have[k].set("Default", c.get("Default")); done.append("updated " + k)
if done:
    shutil.copy(old, old + ".bak"); t.write(old, encoding="utf-8", xml_declaration=True)
print("Template:", ", ".join(done) or "already current")
