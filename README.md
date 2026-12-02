# Zabbix Graph Email

When a Zabbix alert fires, this Python script fetches the graph of the item that caused it and emails it as an inline image, together with the alert details (host, trigger name, severity). Each customer gets the email at their own addresses, with optional CC and BCC.

Zabbix runs the script automatically as an alert script: a trigger action passes the alert's IDs and the customer ID to it, the script looks them up through the Zabbix API, downloads the graph and sends the email.

## How it works

1. A trigger fires, for example "Disk space is low" on a customer's server.
2. The trigger action calls `zabbix_graph_sender.py` with three parameters: the item ID, the trigger ID and the customer ID.
3. The script uses the trigger ID to get the host, the alert name and the severity, and the item ID to get the graph.
   - **Disk alerts:** the email also shows the disk usage as both a percentage and an absolute size, e.g. `82.5% (41.20 GB) on /var`.
   - **Memory alerts:** a filled graph covering the last 24 hours.
   - **Everything else:** a line graph of the last hour.
4. It logs in to the Zabbix web UI and downloads the graph image from `chart.php`.
5. It looks up the customer ID in `customers.ini` to find the To, CC and BCC addresses.
6. It reads the SMTP settings from Zabbix global macros and sends an HTML email over STARTTLS.

## Setup

Menu names below are from Zabbix 6.x. In older versions, media types and macros are under *Administration* and actions under *Configuration*.

### 1. Install the script on the Zabbix server

```bash
# Find the alert scripts folder (AlertScriptsPath in zabbix_server.conf),
# usually /usr/lib/zabbix/alertscripts
cp zabbix_graph_sender.py /usr/lib/zabbix/alertscripts/
cp .env.example /usr/lib/zabbix/alertscripts/.env     # then fill in your values
cp customers.ini.example /etc/zabbix/customers.ini    # then add your customers
chown zabbix:zabbix /usr/lib/zabbix/alertscripts/* /etc/zabbix/customers.ini
chmod 750 /usr/lib/zabbix/alertscripts/zabbix_graph_sender.py
chmod 600 /usr/lib/zabbix/alertscripts/.env

pip install -r requirements.txt   # must be available to the zabbix user
```

### 2. Add the SMTP settings as global macros

*Administration → Macros*: add `{$SMTP_USER}`, `{$SMTP_PASSWORD}`, `{$SMTP_SERVER}` and `{$SMTP_PORT}`.

### 3. Give each customer an ID

Every customer needs a section in `customers.ini`, and Zabbix needs to know which customer a host belongs to. One way to do this is a host macro, e.g. `{$CUSTOMER_ID}` = `customer_a`, set on each host or on a template per customer.

### 4. Create a media type for the script

*Alerts → Media types → Create media type*

- **Type:** Script
- **Script name:** `zabbix_graph_sender.py`
- **Script parameters**, in this order:
  1. `{ITEM.ID}`
  2. `{TRIGGER.ID}`
  3. the customer ID, e.g. `{$CUSTOMER_ID}`

### 5. Give a user that media

*Users → Users → (user) → Media → Add*: choose the new media type and tick the severities that should send an email. The *Send to* field is required but not used: recipients come from `customers.ini`.

### 6. Create a trigger action

*Alerts → Actions → Trigger actions → Create action*

- **Conditions:** choose which alerts send a graph, e.g. *Trigger severity is greater than or equal to High*.
- **Operations:** *Send message* to the user from step 5, using the new media type.

Now every alert that matches the conditions emails its graph to that customer.

## Testing by hand

```bash
python3 zabbix_graph_sender.py <ITEM_ID> <TRIGGER_ID> <CUSTOMER_ID>
```

Logs are written to `/tmp/zabbix_graph_sender.log`.

## Configuration

`.env`, next to the script:

| Variable | Description |
|---|---|
| `ZABBIX_URL` | Zabbix frontend URL, ending in `/zabbix/` |
| `ZABBIX_API_TOKEN` | API token (*User settings → API tokens*) |
| `ZABBIX_USER` / `ZABBIX_PASSWORD` | Web UI login, used to download graph images |
| `CUSTOMERS_INI_PATH` | Path to the customer file (default `/etc/zabbix/customers.ini`) |

`customers.ini`: one section per customer ID, with `to` and optional comma-separated `cc` and `bcc`. See `customers.ini.example`.

Never commit your `.env` or `customers.ini`; both are listed in `.gitignore`.

## Compatibility

Most API calls send the token in the request's `auth` field. That works on Zabbix 6.x, but the field was removed in Zabbix 7.0. On 7.0 or newer, the calls need an `Authorization: Bearer <token>` header instead; `older-versions/zabbix_dual_value_solution_fixed.py` shows how.

## Older versions

`older-versions/` holds earlier iterations: a single fixed recipient instead of per-customer emails, and a line-graph-only version. They take only {ITEM.ID} and {TRIGGER.ID}, and send to RECIPIENT_EMAIL from .env.
