# Zabbix Graph Email

When a Zabbix alert fires, this Python script emails the graphs behind it as inline images, together with the alert details: host, alert name, severity, start time and, for disk alerts, how full the disk is.

It is built for a SOC/NOC team that monitors servers for several customers:

- **One email, team in CC.** The customer gets the alert, with your SOC/NOC team in CC.
- **The team sees more.** Each customer only gets alerts from its own minimum severity (e.g. High). Anything below that goes to the team only.
- **Working hours.** Outside a customer's working hours, only the team is emailed.
- **Escalation.** If a problem is still open and not acknowledged after e.g. 2 hours, an escalation email goes to the team lead.
- **Log in Zabbix.** After each email, the script leaves a comment on the problem: who got it, and why anyone was skipped.
- **Turkish or English** email text, per customer.

Tested on **Zabbix 7.0 LTS** (works on 6.4 and newer).

## What the email contains

- Subject: `[High] web01: Disk / is filling up`
- Host, alert name, severity (as a name, e.g. *High*) and the time the problem started
- Disk alerts: `/var: 82.5% used (41.2 GB of 50.0 GB)`
- One graph per unit type: a trigger that uses memory (GB) and CPU load gets two readable graphs instead of one squashed chart. Each graph starts an hour before the alert.
- Optional link to the problem in Zabbix
- Escalation emails: an `[ESCALATION]` subject prefix and a banner with how long the problem has been open

## Who gets what

Recipients are set in `customers.ini` (see `customers.ini.example`):

```ini
[team]
to = soc-noc@yourcompany.com
min_severity = warning

[customer_a]
to = noc@customer-a.com
cc = it-manager@customer-a.com
min_severity = high
working_hours = 1-5,09:00-18:00
language = en
```

With this file, for a host with `{$CUSTOMER_ID}` = `customer_a`:

| Alert | Result |
|---|---|
| High, Tuesday 14:00 | One email: To `noc@customer-a.com`, CC `it-manager@customer-a.com` + `soc-noc@yourcompany.com` |
| Average, Tuesday 14:00 | Team only (below the customer's `high`) |
| High, Saturday 03:00 | Team only (outside working hours) |
| Information | Nobody (below the team's `warning` too) |
| Still unacknowledged 2 hours later | Escalation email to the team lead |

**Hosts without a customer go to the team only:** a host with no `{$CUSTOMER_ID}` macro (e.g. your own internal servers), or with an ID that is not in the file. The comment in Zabbix says which.

| Setting | Meaning |
|---|---|
| `to`, `cc`, `bcc` | Comma-separated addresses (`to` is required) |
| `min_severity` | `not_classified`, `information`, `warning`, `average`, `high` or `disaster` |
| `working_hours` | Zabbix time period syntax: days 1–7 (1 = Monday), several periods separated by `;`, e.g. `1-5,09:00-18:00;6,10:00-14:00` |
| `language` | `tr` or `en`; default is `EMAIL_LANGUAGE` from `.env` |

## Email language

All email text (greeting, labels, severity names, date format, escalation banner, closing) is in one file per language:

| File | Language |
|---|---|
| `lang/tr.json` | Turkish (default) |
| `lang/en.json` | English |

To change the wording, edit the file. To add a language, copy `en.json` to e.g. `de.json`, translate the values and set `language = de`.

## How it works

1. A trigger fires. The trigger action runs the script with `{EVENT.ID}` and `{$CUSTOMER_ID}`.
2. The script reads the event: alert name (macros already expanded), severity, start time, and the trigger with **all** of its items.
3. It decides the recipients from `customers.ini` (severity, working hours, team in CC).
4. It logs in to the web UI, downloads the graphs from `chart.php` and sends one email over STARTTLS, using the SMTP settings from Zabbix global macros.
5. It adds a comment to the problem, for example:
   - `Graph email sent. To: noc@customer-a.com. CC: it-manager@customer-a.com, soc-noc@yourcompany.com. BCC: 1 address(es). Language: en.`
   - `Graph email sent. To: soc-noc@yourcompany.com. Language: tr. (customer_a skipped: outside working hours (1-5,09:00-18:00))`
6. If the problem is still not acknowledged after the escalation time, Zabbix runs the script again in escalation mode for the team lead.

If anything fails, the script exits with code 1. Zabbix then marks the alert as failed and shows the reason in *Reports → Action log*.

## Setup

Menu names are from Zabbix 7.0.

### 1. Install the script on the Zabbix server

```bash
# AlertScriptsPath in zabbix_server.conf, usually /usr/lib/zabbix/alertscripts
cd /usr/lib/zabbix/alertscripts
cp /path/to/zabbix_graph_email.py .
cp -r /path/to/lang .                      # email text, must sit next to the script
cp /path/to/.env.example .env              # fill in your values
cp /path/to/customers.ini.example /etc/zabbix/customers.ini   # add your team and customers
chown -R zabbix:zabbix zabbix_graph_email.py .env lang /etc/zabbix/customers.ini
chmod 750 zabbix_graph_email.py
chmod 600 .env

apt install python3-requests python3-dotenv  # or: pip install -r requirements.txt
```

Create an API token under *User settings → API tokens* and put it in `.env`. Its user needs read access to the monitored hosts and permission to add problem comments (for the log).

### 2. Add the SMTP settings as global macros

*Administration → Macros*: `{$SMTP_SERVER}`, `{$SMTP_PORT}`, `{$SMTP_USER}`, `{$SMTP_PASSWORD}`.

### 3. Tell Zabbix which customer each host belongs to

Set the user macro `{$CUSTOMER_ID}` (matching a section in `customers.ini`), either:

- per host: *Data collection → Hosts → (host) → Macros*, `{$CUSTOMER_ID}` = `customer_a`, or
- per customer: create a template (e.g. "Customer A") with that macro and link it to all of the customer's hosts.

### 4. Create two media types

*Alerts → Media types → Create media type*, both with **Type:** Script and **Script name:** `zabbix_graph_email.py`:

| Name | Script parameters |
|---|---|
| Graph email | `{EVENT.ID}`, `{$CUSTOMER_ID}` |
| Graph email (escalation) | `{EVENT.ID}`, `{ALERT.SENDTO}`, `escalation` |

For both:
- on the *Message templates* tab, add one for *Problem*. The script builds its own email, but Zabbix requires a template.
- make sure **Enabled** is ticked. New media types can start disabled, and alerts then fail with "Media type disabled".

### 5. Give users the media

- **Graph email:** add it to one user (e.g. Admin). *Send to* is required but unused; `customers.ini` decides.
- **Graph email (escalation):** add it to the team lead's user, with *Send to* set to their address.

### 6. Create one trigger action

*Alerts → Actions → Trigger actions → Create action*

- **Conditions:** *Trigger severity ≥ Warning*: the lowest severity anyone (usually the team) should get.
- **Operations:** set *Default operation step duration* to `2h` (how long before escalating), then add:
  1. Steps **1–1**: *Send message* to the user from step 5 via **Graph email**.
  2. Steps **2–2**: *Send message* to the team lead via **Graph email (escalation)**, with the operation condition *Event is not acknowledged*.

Acknowledging the problem in Zabbix stops the escalation.

## Configuration (`.env`)

| Variable | Description |
|---|---|
| `ZABBIX_URL` | Frontend URL as the Zabbix server reaches it, e.g. `http://localhost/zabbix/` |
| `ZABBIX_PUBLIC_URL` | Optional: URL for the "view in Zabbix" link |
| `ZABBIX_API_TOKEN` | API token |
| `ZABBIX_USER` / `ZABBIX_PASSWORD` | Web UI login, used only to download graph images |
| `CUSTOMERS_INI_PATH` | Path to `customers.ini` (default `/etc/zabbix/customers.ini`) |
| `EMAIL_LANGUAGE` | `tr` (default) or `en` |
| `EVENT_COMMENTS` | `false` turns off the comments on problems |
| `ZABBIX_VERIFY_TLS` | `false` for a self-signed HTTPS frontend |
| `GRAPH_MINUTES_BEFORE` | How far before the alert the graph starts (default 60) |
| `LOG_FILE` | Default `/tmp/zabbix_graph_email.log` |

Never commit `.env` or `customers.ini`; both are in `.gitignore`.

## Testing

By hand, on the Zabbix server:

```bash
sudo -u zabbix python3 zabbix_graph_email.py <EVENT_ID> customer_a
sudo -u zabbix python3 zabbix_graph_email.py <EVENT_ID> lead@example.com escalation
```

Find an event ID in *Monitoring → Problems*: open a problem, and the ID is in the URL (`eventid=...`).

The recipient rules have unit tests: `python tests/test_recipients.py`.

## Try it locally with Docker

The `lab/` folder runs a complete Zabbix 7.0 setup on your computer: server, web UI, a monitored "customer" host and [Mailpit](https://mailpit.axllent.org/), which catches the emails so nothing is really sent. It sets up everything above, with escalation after 2 minutes, and fires two test alerts:

- a **High** alert: one email to the customer (in English), team in CC
- a **Warning** alert: below the customer's `high`, so the team only (in Turkish)
- two minutes later: an escalation email for each

Requires Docker Desktop. On Windows:

```powershell
cd lab
powershell -ExecutionPolicy Bypass -File setup.ps1
```

After about four minutes, open the emails at http://localhost:8025. Zabbix is at http://localhost:8080 (Admin / zabbix), where the comments are under *Monitoring → Problems*. Remove everything with `docker compose down -v`.

## Older versions

`older-versions/` holds earlier iterations. They take `{ITEM.ID}` and `{TRIGGER.ID}`, so they graph only the trigger's first item and don't expand macros such as `{HOST.NAME}` in alert names. `zabbix_graph_sender.py` is the previous customer version; the others send to a single `RECIPIENT_EMAIL`. Some of them use the API `auth` field, which Zabbix 7.0 no longer accepts.
