# Zabbix server with Python, so it can run zabbix_graph_sender.py as an alert script
FROM zabbix/zabbix-server-pgsql:ubuntu-7.0-latest
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-requests python3-dotenv \
 && rm -rf /var/lib/apt/lists/*
USER 1997
