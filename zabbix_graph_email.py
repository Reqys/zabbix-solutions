#!/usr/bin/env python3
"""
Zabbix Graph Email

Called by Zabbix as an alert script:

    {EVENT.ID}  {$CUSTOMER_ID}                 main email
    {EVENT.ID}  {ALERT.SENDTO}                 straight to the given address(es)
    {EVENT.ID}  {ALERT.SENDTO}  escalation     escalation email

Main email: recipients come from customers.ini. The customer gets the email
(To / CC / BCC) with the SOC/NOC team from the [team] section in CC. The
customer is skipped, and only the team gets it, when the alert is below the
customer's min_severity or outside the customer's working_hours.

From the event the script finds the trigger and all of its items, downloads
graphs covering the time around the alert and sends one email. Afterwards it
adds a comment to the problem in Zabbix saying who got the email, and why
anyone was skipped.

Exit code 0 = done, 1 = failed. On failure Zabbix marks the alert as failed and
shows the last output line in Reports -> Action log.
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
EVENT_COMMENTS = os.getenv("EVENT_COMMENTS", "true").lower() != "false"
LANG_DIR = os.getenv("LANG_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "lang"))

SEVERITY_NAMES = ["not_classified", "information", "warning", "average", "high", "disaster"]
SEVERITY_COLORS = ["#97AAB3", "#7499FF", "#FFC859", "#FFA059", "#E97659", "#E45959"]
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


def add_event_comment(event_id, message):
    """Leave a note on the problem in Zabbix (shown in its history).
    Never fails the alert: the email matters more than the note."""
    if not EVENT_COMMENTS:
        return
    try:
        api("event.acknowledge", {"eventids": event_id, "action": 4, "message": message[:2048]})
    except Exception as error:
        log.warning("Could not add comment to event %s: %s", event_id, error)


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

def split_addresses(value):
    return [a.strip() for a in re.split(r"[,;]", value or "") if a.strip()]


def parse_severity(value, setting):
    """'high', 'High', '4' -> 4. Empty means every severity."""
    value = (value or "").strip().lower().replace(" ", "_")
    if not value:
        return 0
    if value.isdigit() and int(value) < len(SEVERITY_NAMES):
        return int(value)
    if value in SEVERITY_NAMES:
        return SEVERITY_NAMES.index(value)
    raise AlertError(f"Invalid {setting} '{value}' (use one of: {', '.join(SEVERITY_NAMES)})")


def in_working_hours(spec, now):
    """Zabbix time period syntax, e.g. '1-5,09:00-18:00;6,10:00-14:00'
    (days 1-7, 1 = Monday). Several periods are separated by ';'."""
    minute = now.hour * 60 + now.minute
    for period in filter(None, (p.strip() for p in spec.split(";"))):
        m = re.fullmatch(r"([1-7])(?:-([1-7]))?,(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})", period)
        if not m:
            raise AlertError(f"Invalid working_hours '{spec}' (example: 1-5,09:00-18:00)")
        first_day, last_day = int(m[1]), int(m[2] or m[1])
        start, end = int(m[3]) * 60 + int(m[4]), int(m[5]) * 60 + int(m[6])
        if first_day <= now.isoweekday() <= last_day and start <= minute < end:
            return True
    return False


def plan_recipients(target, severity):
    """Work out who gets this alert.

    Returns a dict: to, cc, bcc (lists), language, notes (why anyone was
    skipped). An empty 'to' means nobody should get this alert."""
    if "@" in target:
        return {"to": split_addresses(target), "cc": [], "bcc": [],
                "language": EMAIL_LANGUAGE, "notes": []}

    config = configparser.ConfigParser(interpolation=None)
    if not config.read(CUSTOMERS_INI_PATH, encoding="utf-8"):
        raise AlertError(f"Cannot read {CUSTOMERS_INI_PATH}")
    notes = []

    # The SOC/NOC team
    team_to, team_language = [], EMAIL_LANGUAGE
    if "team" in config:
        team = config["team"]
        team_language = team.get("language", EMAIL_LANGUAGE).strip()
        team_min = parse_severity(team.get("min_severity"), "min_severity in [team]")
        if severity >= team_min:
            team_to = split_addresses(team.get("to"))
        else:
            notes.append(f"team skipped: below {SEVERITY_NAMES[team_min]}")

    # The customer
    # A host without the macro gets the literal text "{$CUSTOMER_ID}" from Zabbix
    customer = None
    if not target.strip() or target.startswith("{$"):
        notes.append("host has no {$CUSTOMER_ID}, sent to the team")
    elif target == "team" or target not in config:
        notes.append(f"customer '{target}' is not in customers.ini")
    else:
        section = config[target]
        customer_min = parse_severity(section.get("min_severity"), f"min_severity in [{target}]")
        hours = section.get("working_hours", "").strip()
        if severity < customer_min:
            notes.append(f"{target} skipped: below {SEVERITY_NAMES[customer_min]}")
        elif hours and not in_working_hours(hours, datetime.now()):
            notes.append(f"{target} skipped: outside working hours ({hours})")
        else:
            customer = section

    if customer is not None:
        to = split_addresses(customer.get("to"))
        if not to:
            raise AlertError(f"No 'to' address for [{target}]")
        cc = [a for a in split_addresses(customer.get("cc")) + team_to if a not in to]
        return {"to": to, "cc": list(dict.fromkeys(cc)), "bcc": split_addresses(customer.get("bcc")),
                "language": customer.get("language", EMAIL_LANGUAGE).strip(), "notes": notes}

    return {"to": team_to, "cc": [], "bcc": [], "language": team_language, "notes": notes}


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


def build_email(event, disk, graphs, plan, smtp_user, text, escalation):
    level = int(event["severity"])
    severity = text["severities"].get(event["severity"], event["severity"])
    color = SEVERITY_COLORS[level] if level < len(SEVERITY_COLORS) else SEVERITY_COLORS[0]
    host = event["hosts"][0]["name"] if event["hosts"] else text["unknown_host"]
    started = datetime.fromtimestamp(int(event["clock"])).strftime(text["date_format"])

    subject = text["subject"].format(severity=severity, host=host, alert=event["name"])
    if escalation:
        subject = f"[{text['escalation_prefix']}] {subject}"

    msg = MIMEMultipart("related")
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = ", ".join(plan["to"])
    if plan["cc"]:
        msg["Cc"] = ", ".join(plan["cc"])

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
    banner = ""
    if escalation:
        minutes = max(0, int(time.time()) - int(event["clock"])) // 60
        hours, rest = divmod(minutes, 60)
        duration = (text["duration_hm"].format(h=hours, m=rest) if hours
                    else text["duration_m"].format(m=minutes))
        banner_text = text["escalation_banner"].format(duration=duration, minutes=minutes)
        banner = (f'<p style="background:#E45959;color:#fff;padding:8px 12px">'
                  f'<strong>{escape(banner_text)}</strong></p>')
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
{banner}<p>{escape(text["intro"])}</p>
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

def main(event_id, target, escalation):
    if not event_id.isdigit():
        raise AlertError(f"Invalid event ID '{event_id}' (is the parameter {{EVENT.ID}}?)")

    event = get_event(event_id)
    plan = plan_recipients(target, int(event["severity"]))
    kind = "Escalation email" if escalation else "Graph email"
    notes = "; ".join(plan["notes"])

    if not plan["to"]:
        log.info("Event %s: nobody to send to (%s)", event_id, notes)
        add_event_comment(event_id, f"{kind} not sent: {notes or 'no recipients'}")
        return

    text = load_language(plan["language"])
    items = get_trigger_items(event["objectid"])
    numeric = [i for i in items if i["value_type"] in NUMERIC_TYPES]
    log.info("Event %s '%s' on %s, %d item(s), target %s",
             event_id, event["name"], [h["host"] for h in event["hosts"]], len(numeric), target)

    disk = None
    disk_items = [i for i in numeric if i["key_"].startswith("vfs.fs")]
    if disk_items:
        disk = disk_details(disk_items[0])
        # Graph only the percentage line; sizes go in the text
        percent = [i for i in disk_items if i["units"] == "%"]
        if percent:
            numeric = percent

    graphs = fetch_graphs(numeric, event["clock"]) if numeric else []
    smtp = get_smtp_settings()
    msg = build_email(event, disk, graphs, plan, smtp["SMTP_USER"], text, escalation)
    send(msg, plan["to"] + plan["cc"] + plan["bcc"], smtp)

    summary = f"{kind} sent. To: {', '.join(plan['to'])}"
    if plan["cc"]:
        summary += f". CC: {', '.join(plan['cc'])}"
    if plan["bcc"]:
        summary += f". BCC: {len(plan['bcc'])} address(es)"
    summary += f". Language: {plan['language']}."
    if notes:
        summary += f" ({notes})"
    log.info("Event %s: %s", event_id, summary)
    add_event_comment(event_id, summary)


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) not in (2, 3) or (len(args) == 3 and args[2] != "escalation"):
        print("Usage: zabbix_graph_email.py <EVENT_ID> <CUSTOMER_ID | EMAIL[,EMAIL...]> [escalation]")
        sys.exit(1)
    try:
        main(args[0], args[1], escalation=len(args) == 3)
    except Exception as error:  # report every failure to Zabbix
        log.error("Failed: %s", error)
        sys.exit(1)
