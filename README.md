# Zabbix Graph Email

When a Zabbix alert fires, this Python script emails the graphs behind it as inline images, together with the alert details: host, alert name, severity, start time and, for disk alerts, how full the disk is.

It works in two modes, so you can use one or both:

| Mode | Who gets the email | Second parameter |
|---|---|---|
| **Customer** | Each customer's own To / CC / BCC list from `customers.ini` | `{$CUSTOMER_ID}` |
| **SOC/NOC team** | Only your monitoring team | `{ALERT.SENDTO}` |

Emails can be sent in **Turkish or English**; the text lives in `lang/tr.json` and `lang/en.json`.

Tested on **Zabbix 7.0 LTS** (works on 6.4 and newer).

## What the email contains

- Subject: `[High] web01: Disk / is filling up`
- Host, alert name, severity (as a name, e.g. *High*) and the time the problem started
- Disk alerts: `/var: 82.5% used (41.2 GB of 50.0 GB)`
- One graph per unit type: a trigger that uses memory (GB) and CPU load gets two readable graphs instead of one squashed chart. Each graph starts an hour before the alert.
- Optional link to the problem in Zabbix

## Email language

All email text (greeting, labels, severity names, date format, closing) is in one file per language:

| File | Language |
|---|---|
| `lang/tr.json` | Turkish (default) |
| `lang/en.json` | English |

- Set the default with `EMAIL_LANGUAGE=tr` or `EMAIL_LANGUAGE=en` in `.env`.
- In customer mode, a customer can get a different language: add `language = en` to its section in `customers.ini`.
- To change the wording, edit the file. To add a language, copy `en.json` to e.g. `de.json`, translate the values, and set `language = de`.

## How it works

1. A trigger fires. A trigger action runs the script with `{EVENT.ID}` and either `{$CUSTOMER_ID}` or `{ALERT.SENDTO}`.
2. From the event ID, the script gets the alert name (macros already expanded), severity and start time, then finds the trigger and **all** of its items.
3. It logs in to the web UI and downloads the graphs from `chart.php`.
4. It works out the recipients:
   - an email address (team mode): send only there
   - a customer ID (customer mode): look it up in `customers.ini`; unknown IDs go to the `[default]` section
5. It reads the SMTP settings from Zabbix global macros and sends the email over STARTTLS.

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
chown -R zabbix:zabbix zabbix_graph_email.py .env lang
chmod 750 zabbix_graph_email.py
chmod 600 .env

apt install python3-requests python3-dotenv  # or: pip install -r requirements.txt
```

Create an API token under *User settings → API tokens* for a user that can read the monitored hosts, and put it in `.env`.

### 2. Add the SMTP settings as global macros

*Administration → Macros*: `{$SMTP_SERVER}`, `{$SMTP_PORT}`, `{$SMTP_USER}`, `{$SMTP_PASSWORD}`.

### 3a. Customer mode

1. Copy `customers.ini.example` to `/etc/zabbix/customers.ini` and add one section per customer. Add a `[default]` section for hosts without a known customer.
2. Tell Zabbix which customer each host belongs to with the user macro `{$CUSTOMER_ID}`. Either:
   - per host: *Data collection → Hosts → (host) → Macros*, `{$CUSTOMER_ID}` = `customer_a`, or
   - per customer: create a template (e.g. "Customer A") with that macro and link it to all of the customer's hosts.
3. *Alerts → Media types → Create media type*:
   - **Type:** Script, **Script name:** `zabbix_graph_email.py`
   - **Script parameters:** `{EVENT.ID}`, `{$CUSTOMER_ID}`
   - **Message templates:** add one for *Problem* (the script builds its own email; Zabbix just requires one)
   - make sure **Enabled** is ticked: new media types can start disabled, and alerts then fail with "Media type disabled"
4. Give one user this media (*Users → Users → (user) → Media*). Its *Send to* is required but unused; `customers.ini` decides.
5. *Alerts → Actions → Trigger actions → Create action*: conditions such as *Trigger severity ≥ Warning*; operation *Send message* to that user via this media type.

### 3b. SOC/NOC team mode

1. Create a second media type exactly as above, but with **Script parameters:** `{EVENT.ID}`, `{ALERT.SENDTO}`.
2. Create a user for the team (or use each team member's own user) and add this media with *Send to* set to the team mailbox, e.g. `soc-noc@yourcompany.com`. Several addresses can be separated with commas.
3. Create a trigger action that sends to that user via the team media type, with the severities you want.

Using both modes means a customer alert emails the customer *and* your team.

## Configuration (`.env`)

| Variable | Description |
|---|---|
| `ZABBIX_URL` | Frontend URL as the Zabbix server reaches it, e.g. `http://localhost/zabbix/` |
| `ZABBIX_PUBLIC_URL` | Optional: URL for the "view in Zabbix" link |
| `ZABBIX_API_TOKEN` | API token |
| `ZABBIX_USER` / `ZABBIX_PASSWORD` | Web UI login, used only to download graph images |
| `CUSTOMERS_INI_PATH` | Customer mode: path to `customers.ini` (default `/etc/zabbix/customers.ini`) |
| `EMAIL_LANGUAGE` | `tr` (default) or `en`: which `lang/*.json` file to use |
| `ZABBIX_VERIFY_TLS` | Set to `false` for a self-signed HTTPS frontend |
| `GRAPH_MINUTES_BEFORE` | How far before the alert the graph starts (default 60) |
| `LOG_FILE` | Default `/tmp/zabbix_graph_email.log` |

Never commit `.env` or `customers.ini`; both are in `.gitignore`.

## Testing by hand

```bash
sudo -u zabbix python3 zabbix_graph_email.py <EVENT_ID> customer_a
sudo -u zabbix python3 zabbix_graph_email.py <EVENT_ID> you@example.com
```

Find an event ID in *Monitoring → Problems*: open a problem, and the ID is in the URL (`eventid=...`).

## Try it locally with Docker

The `lab/` folder runs a complete Zabbix 7.0 setup on your computer: server, web UI, a monitored "customer" host and [Mailpit](https://mailpit.axllent.org/), which catches the emails so nothing is really sent. It configures both modes and fires test alerts: the customer gets the English email (`language = en` in `lab/customers.ini`) and the SOC/NOC team the Turkish one.

Requires Docker Desktop. On Windows:

```powershell
cd lab
powershell -ExecutionPolicy Bypass -File setup.ps1
```

After about two minutes, open the emails at http://localhost:8025. Zabbix is at http://localhost:8080 (Admin / zabbix). Remove everything with `docker compose down -v`.

## Older versions

`older-versions/` holds earlier iterations. They take `{ITEM.ID}` and `{TRIGGER.ID}`, so they graph only the trigger's first item and don't expand macros such as `{HOST.NAME}` in alert names. `zabbix_graph_sender.py` is the previous customer version; the others send to a single `RECIPIENT_EMAIL`. Some of them use the API `auth` field, which Zabbix 7.0 no longer accepts.
