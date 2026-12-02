# Zabbix Graph Alert Scripts

Python scripts for Zabbix that, when a trigger fires, fetch the related item's graph from the Zabbix web UI and email it as an inline image together with the alert details.

## Scripts

| Script | What it does |
|---|---|
| `zabbix_line_graph_solution.py` | Picks a graph type from the item (line graph by default, filled graph for memory items) and emails it with the trigger's host, name and priority. |
| `zabbix_dual_value_solution.py` | Adds disk-space awareness: for disk items it finds both the percentage and the absolute value (e.g. `82.5% (41.20 GB) on /var`) and puts them in the email. |
| `zabbix_dual_value_solution_fixed.py` | Same as the dual-value script, but authenticates every API call with an `Authorization: Bearer` header (the `auth` request field is deprecated since Zabbix 6.4 and removed in 7.0). **Use this one on current Zabbix versions.** |

## How it works

1. Zabbix runs the script as an alert action with the item ID and trigger ID.
2. The script looks up the item and trigger through the Zabbix API (API token).
3. It logs in to the web UI and downloads the graph PNG from `chart.php`.
4. It reads the SMTP settings from Zabbix global macros (`{$SMTP_USER}`, `{$SMTP_PASSWORD}`, `{$SMTP_SERVER}`, `{$SMTP_PORT}`) and sends an HTML email over STARTTLS.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env   # then fill in your values
```

Set these global macros in Zabbix (*Administration → Macros*): `{$SMTP_USER}`, `{$SMTP_PASSWORD}`, `{$SMTP_SERVER}`, `{$SMTP_PORT}`.

## Usage

```bash
python3 zabbix_dual_value_solution_fixed.py <ITEM_ID> [TRIGGER_ID]
```

Called from a Zabbix alert script / action, pass `{ITEM.ID}` and `{TRIGGER.ID}` as parameters.

Logs are written to `/tmp/zabbix_graph_sender.log`.

## Configuration (`.env`)

| Variable | Description |
|---|---|
| `ZABBIX_URL` | Zabbix frontend URL, ending in `/zabbix/` |
| `ZABBIX_API_TOKEN` | API token (*User settings → API tokens*) |
| `ZABBIX_USER` / `ZABBIX_PASSWORD` | Web UI login, used to download graph images |
| `RECIPIENT_EMAIL` | Where alert emails are sent |

Never commit your `.env` file; it is listed in `.gitignore`.
