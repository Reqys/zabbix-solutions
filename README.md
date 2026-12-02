# Zabbix Graph Email

When a Zabbix alert fires, these Python scripts fetch the graph of the item that caused it and email it as an inline image, together with the alert details (host, trigger name, severity).

Zabbix runs the script automatically as an alert script: the trigger action passes the alert's IDs to it, the script looks them up through the Zabbix API, downloads the graph and sends the email.

## Scripts

| Script | What it does |
|---|---|
| `zabbix_line_graph_solution.py` | Emails the item's graph: a line graph by default, a filled graph for memory items. |
| `zabbix_dual_value_solution.py` | Adds disk-space awareness: for disk alerts it shows both the percentage and the absolute value, e.g. `82.5% (41.20 GB) on /var`. |
| `zabbix_dual_value_solution_fixed.py` | Same as the dual-value script, but sends the API token in an `Authorization: Bearer` header. The old `auth` request field is deprecated since Zabbix 6.4 and removed in 7.0. **Use this one on current Zabbix versions.** |

## How it works

1. A trigger fires, for example "Disk space is low" on a server.
2. The trigger action calls the script with two parameters: `{ITEM.ID}` and `{TRIGGER.ID}`.
3. The script uses the trigger ID to get the host, the alert name and the severity, and the item ID to get the graph.
4. It logs in to the Zabbix web UI and downloads the graph image from `chart.php`.
5. It reads the SMTP settings from Zabbix global macros and sends an HTML email over STARTTLS.

## Setup

Menu names below are from Zabbix 6.x/7.x. In older versions, media types and macros are under *Administration* and actions under *Configuration*.

### 1. Install the script on the Zabbix server

```bash
# Find the alert scripts folder (AlertScriptsPath in zabbix_server.conf),
# usually /usr/lib/zabbix/alertscripts
cp zabbix_dual_value_solution_fixed.py /usr/lib/zabbix/alertscripts/
cp .env.example /usr/lib/zabbix/alertscripts/.env      # then fill in your values
chown zabbix:zabbix /usr/lib/zabbix/alertscripts/*
chmod 750 /usr/lib/zabbix/alertscripts/zabbix_dual_value_solution_fixed.py
chmod 600 /usr/lib/zabbix/alertscripts/.env

pip install -r requirements.txt   # must be available to the zabbix user
```

### 2. Add the SMTP settings as global macros

*Administration → Macros*: add `{$SMTP_USER}`, `{$SMTP_PASSWORD}`, `{$SMTP_SERVER}` and `{$SMTP_PORT}`.

### 3. Create a media type for the script

*Alerts → Media types → Create media type*

- **Type:** Script
- **Script name:** `zabbix_dual_value_solution_fixed.py`
- **Script parameters**, in this order:
  1. `{ITEM.ID}`
  2. `{TRIGGER.ID}`

### 4. Give a user that media

*Users → Users → (user) → Media → Add*: choose the new media type and tick the severities that should send an email. The *Send to* field is required but not used: recipients come from `RECIPIENT_EMAIL` in `.env`.

### 5. Create a trigger action

*Alerts → Actions → Trigger actions → Create action*

- **Conditions:** choose which alerts send a graph, e.g. *Trigger severity is greater than or equal to High*.
- **Operations:** *Send message* to the user from step 4, using the new media type.

Now every alert that matches the conditions sends an email with its graph.

## Testing by hand

```bash
python3 zabbix_dual_value_solution_fixed.py <ITEM_ID> [TRIGGER_ID]
```

Logs are written to `/tmp/zabbix_graph_sender.log`.

## Configuration (`.env`)

| Variable | Description |
|---|---|
| `ZABBIX_URL` | Zabbix frontend URL, ending in `/zabbix/` |
| `ZABBIX_API_TOKEN` | API token (*User settings → API tokens*) |
| `ZABBIX_USER` / `ZABBIX_PASSWORD` | Web UI login, used to download graph images |
| `RECIPIENT_EMAIL` | Where alert emails are sent |

Never commit your `.env` file; it is listed in `.gitignore`.
