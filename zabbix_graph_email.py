#!/usr/bin/env python3
"""
Zabbix Graph Email

Called by Zabbix as an alert script with two parameters:
    {EVENT.ID}  {$CUSTOMER_ID}     customer mode: To / CC / BCC from customers.ini
    {EVENT.ID}  {ALERT.SENDTO}     team mode: only to the address(es) given

From the event it finds the trigger and all of the trigger's items, downloads
graphs covering the time around the alert, and emails them.

Exit code 0 = email sent, 1 = failed. On failure Zabbix marks the alert as
failed and shows the last output line in Reports -> Action log.
"""

import configparser
import json
import logging
import os
import re
import smtplib
import sys
import time
from datetime import datetime
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape

import requests
from dotenv import load_dotenv

load_dotenv()

ZABBIX_URL = os.getenv("ZABBIX_URL", "http://your-zabbix-server/zabbix/").rstrip("/") + "/"
ZABBIX_PUBLIC_URL = os.getenv("ZABBIX_PUBLIC_URL", "").rstrip("/")
ZABBIX_API_TOKEN = os.getenv("ZABBIX_API_TOKEN")
ZABBIX_USER = os.getenv("ZABBIX_USER")
ZABBIX_PASSWORD = os.getenv("ZABBIX_PASSWORD")
CUSTOMERS_INI_PATH = os.getenv("CUSTOMERS_INI_PATH", "/etc/zabbix/customers.ini")
VERIFY_TLS = os.getenv("ZABBIX_VERIFY_TLS", "true").lower() != "false"
GRAPH_MINUTES_BEFORE = int(os.getenv("GRAPH_MINUTES_BEFORE", "60"))
LOG_FILE = os.getenv("LOG_FILE", "/tmp/zabbix_graph_email.log")
EMAIL_LANGUAGE = os.getenv("EMAIL_LANGUAGE", "tr")
LANG_DIR = os.getenv("LANG_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "lang"))

SEVERITY_COLORS = {
    "0": "#97AAB3",  # Not classified
    "1": "#7499FF",  # Information
    "2": "#FFC859",  # Warning
    "3": "#FFA059",  # Average
    "4": "#E97659",  # High
    "5": "#E45959",  # Disaster
}
NUMERIC_TYPES = {"0", "3"}  # float, unsigned

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(LOG_FILE), logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("zabbix_graph_email")


class AlertError(Exception):
    """A problem that should fail the alert in Zabbix."""


# ---------------------------------------------------------------- Zabbix API

def api(method, params):
    response = requests.post(
        f"{ZABBIX_URL}api_jsonrpc.php",
        json={"jsonrpc": "2.0", "method": method, "params": params, "id": 1},
        headers={"Authorization": f"Bearer {ZABBIX_API_TOKEN}"},
        verify=VERIFY_TLS,
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()
    if "error" in data:
        raise AlertError(f"API {method}: {data['error'].get('data') or data['error'].get('message')}")
    return data["result"]


def get_event(event_id):
    events = api("event.get", {
        "eventids": event_id,
        "output": ["eventid", "name", "severity", "clock", "objectid", "value"],
        "selectHosts": ["hostid", "host", "name"],
    })
    if not events:
        raise AlertError(f"Event {event_id} not found")
    return events[0]


def get_trigger_items(trigger_id):
    triggers = api("trigger.get", {
        "triggerids": trigger_id,
        "output": ["triggerid"],
        "selectItems": ["itemid", "hostid", "name", "key_", "units", "value_type", "lastvalue"],
    })
    return triggers[0]["items"] if triggers else []


def get_smtp_settings():
    macros = api("usermacro.get", {"globalmacro": True, "output": ["macro", "value"]})
    values = {m["macro"]: m["value"] for m in macros}
    settings = {name: values.get("{$" + name + "}") for name in ("SMTP_SERVER", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD")}
    missing = [name for name, value in settings.items() if not value]
    if missing:
        raise AlertError(f"Missing global macros: {', '.join(missing)}")
    return settings


# ------------------------------------------------------------- Disk details

def fs_name_from_key(key):
    match = re.search(r"vfs\.fs\.[\w.]*\[([^,\]]+)", key)
    return match.group(1).strip('"') if match else None


def human_bytes(value):
    value = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}"
        value /= 1024


def disk_details(item):
    """For a filesystem item, return {'fs', 'percent', 'used', 'total'}; the
    language file turns it into e.g. '/var: 82.5% used (41.2 GB of 50.0 GB)'."""
    fs = fs_name_from_key(item["key_"])
    if not fs:
        return None
    siblings = api("item.get", {
        "hostids": item["hostid"],
        "search": {"key_": f"[{fs},"},
        "output": ["key_", "lastvalue"],
    })
    values = {}
    for sibling in siblings:
        if fs_name_from_key(sibling["key_"]) != fs:
            continue
        for kind in ("pused", "used", "total"):
            if re.search(rf",\s*{kind}\s*\]$", sibling["key_"]):
                values[kind] = sibling["lastvalue"]
    if "pused" not in values:
        return None
    disk = {"fs": fs, "percent": f"{float(values['pused']):.1f}"}
    if "used" in values and "total" in values:
        disk["used"] = human_bytes(values["used"])
        disk["total"] = human_bytes(values["total"])
    return disk


# ------------------------------------------------------------------- Graph

MAX_GRAPHS = 4


def fetch_graphs(items, event_clock):
    """Download charts from before the alert until now: one per unit,
    so items with different scales (e.g. GB and load) stay readable."""
    groups = {}
    for item in items:
        groups.setdefault(item["units"], []).append(item["itemid"])
    minutes = GRAPH_MINUTES_BEFORE + max(0, int(time.time()) - int(event_clock)) // 60

    session = requests.Session()
    session.verify = VERIFY_TLS
    graphs = []
    try:
        session.post(f"{ZABBIX_URL}index.php",
                     data={"name": ZABBIX_USER, "password": ZABBIX_PASSWORD, "enter": "Sign in"},
                     timeout=30)
        for item_ids in list(groups.values())[:MAX_GRAPHS]:
            params = [("itemids[]", i) for i in item_ids]
            params += [("from", f"now-{minutes}m"), ("to", "now"), ("width", "900"), ("height", "250")]
            response = session.get(f"{ZABBIX_URL}chart.php", params=params, timeout=30)
            if response.status_code != 200 or "image/png" not in response.headers.get("Content-Type", ""):
                raise AlertError("Graph download failed: check ZABBIX_USER / ZABBIX_PASSWORD (web login)")
            graphs.append(response.content)
    finally:
        session.close()
    return graphs


# ------------------------------------------------------------ Recipients

def get_recipients(target):
    """Team mode: target is one or more email addresses (from {ALERT.SENDTO}).
    Customer mode: target is a customer ID looked up in customers.ini, whose
    section may set `language = en` to override EMAIL_LANGUAGE.
    Returns (to, cc, bcc, language)."""
    if "@" in target:
        to = [a.strip() for a in re.split(r"[,;]", target) if a.strip()]
        return to, [], [], EMAIL_LANGUAGE

    customer_id = target
    config = configparser.ConfigParser()
    if not config.read(CUSTOMERS_INI_PATH, encoding="utf-8"):
        raise AlertError(f"Cannot read {CUSTOMERS_INI_PATH}")
    section = customer_id if customer_id in config else "default"
    if section not in config:
        raise AlertError(f"Customer '{customer_id}' not in {CUSTOMERS_INI_PATH} and no [default] section")

    def split(field):
        return [a.strip() for a in config[section].get(field, "").split(",") if a.strip()]

    to, cc, bcc = split("to"), split("cc"), split("bcc")
    if not to:
        raise AlertError(f"No 'to' address for [{section}]")
    language = config[section].get("language", EMAIL_LANGUAGE).strip()
    return to, cc, bcc, language


# ------------------------------------------------------------------- Email

def load_language(code):
    """Read the email text from lang/<code>.json (e.g. lang/tr.json, lang/en.json)."""
    if not re.fullmatch(r"[a-z]{2}(-[a-z]{2})?", code or ""):
        raise AlertError(f"Invalid language code '{code}'")
    path = os.path.join(LANG_DIR, f"{code}.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except OSError:
        raise AlertError(f"Language file not found: {path}")


def build_email(event, disk, graphs, to, cc, smtp_user, text):
    severity = text["severities"].get(event["severity"], event["severity"])
    color = SEVERITY_COLORS.get(event["severity"], "#97AAB3")
    host = event["hosts"][0]["name"] if event["hosts"] else text["unknown_host"]
    started = datetime.fromtimestamp(int(event["clock"])).strftime(text["date_format"])

    msg = MIMEMultipart("related")
    msg["Subject"] = text["subject"].format(severity=severity, host=host, alert=event["name"])
    msg["From"] = smtp_user
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)

    labels = text["labels"]
    rows = [(labels["host"], host), (labels["alert"], event["name"]),
            (labels["severity"], severity), (labels["started"], started)]
    if disk:
        disk_text = text["disk_used"].format(**disk)
        if "used" in disk:
            disk_text += text["disk_sizes"].format(**disk)
        rows.append((labels["disk"], disk_text))
    table = "".join(
        f'<tr><td style="padding:4px 12px 4px 0;color:#666">{escape(k)}</td>'
        f'<td style="padding:4px 0"><strong>{escape(v)}</strong></td></tr>'
        for k, v in rows
    )
    link = ""
    if ZABBIX_PUBLIC_URL:
        url = f"{ZABBIX_PUBLIC_URL}/tr_events.php?triggerid={event['objectid']}&eventid={event['eventid']}"
        link = f'<p><a href="{escape(url)}">{escape(text["view_in_zabbix"])}</a></p>'
    graph_html = "".join(
        f'<p><img src="cid:graph{n}" alt="{escape(text["graph_alt"])}" style="max-width:100%"></p>'
        for n in range(len(graphs))
    )

    html = f"""<html><body style="font-family:Arial,sans-serif;font-size:14px;color:#222">
<p>{escape(text["greeting"])}</p>
<p>{escape(text["intro"])}</p>
<div style="border-left:4px solid {color};padding-left:12px"><table>{table}</table></div>
{graph_html}{link}
<p>{escape(text["closing"])}</p>
</body></html>"""
    msg.attach(MIMEText(html, "html", "utf-8"))

    for n, graph in enumerate(graphs):
        image = MIMEImage(graph, _subtype="png")
        image.add_header("Content-ID", f"<graph{n}>")
        image.add_header("Content-Disposition", "inline", filename=f"graph{n + 1}.png")
        msg.attach(image)
    return msg


def send(msg, recipients, smtp):
    with smtplib.SMTP(smtp["SMTP_SERVER"], int(smtp["SMTP_PORT"]), timeout=30) as server:
        server.starttls()
        server.login(smtp["SMTP_USER"], smtp["SMTP_PASSWORD"])
        server.sendmail(smtp["SMTP_USER"], recipients, msg.as_string())


# -------------------------------------------------------------------- Main

def main(event_id, target):
    if not event_id.isdigit():
        raise AlertError(f"Invalid event ID '{event_id}' (is the parameter {{EVENT.ID}}?)")

    event = get_event(event_id)
    items = get_trigger_items(event["objectid"])
    numeric = [i for i in items if i["value_type"] in NUMERIC_TYPES]
    log.info("Event %s '%s' on %s, %d item(s), recipients %s",
             event_id, event["name"], [h["host"] for h in event["hosts"]], len(numeric), target)

    # Check recipients and language first, so a config mistake fails fast
    to, cc, bcc, language = get_recipients(target)
    text = load_language(language)

    disk = None
    disk_items = [i for i in numeric if i["key_"].startswith("vfs.fs")]
    if disk_items:
        disk = disk_details(disk_items[0])
        # Graph only the percentage line; sizes go in the text
        percent = [i for i in disk_items if i["units"] == "%"]
        if percent:
            numeric = percent

    graphs = fetch_graphs(numeric, event["clock"]) if numeric else []
    if not numeric:
        log.info("Trigger has no numeric items, sending without a graph")

    smtp = get_smtp_settings()
    msg = build_email(event, disk, graphs, to, cc, smtp["SMTP_USER"], text)
    send(msg, to + cc + bcc, smtp)
    log.info("Email (%s) sent to %s (cc %d, bcc %d)", language, ", ".join(to), len(cc), len(bcc))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Usage: zabbix_graph_email.py <EVENT_ID> <CUSTOMER_ID | EMAIL[,EMAIL...]>")
        sys.exit(1)
    try:
        main(sys.argv[1], sys.argv[2])
    except Exception as error:  # report every failure to Zabbix
        log.error("Failed: %s", error)
        sys.exit(1)
