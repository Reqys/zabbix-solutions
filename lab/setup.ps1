# Starts the local Zabbix 7.0 lab and configures it through the API:
# both versions of the graph email (customer and SOC/NOC team) plus test alerts.
# Usage (from this folder):  powershell -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = 'Stop'
$lab = $PSScriptRoot
$api = 'http://localhost:8080/api_jsonrpc.php'
$script:auth = $null

function Invoke-Zbx($method, $params) {
    $headers = @{}
    if ($script:auth) { $headers['Authorization'] = "Bearer $script:auth" }
    $body = @{ jsonrpc = '2.0'; method = $method; params = $params; id = 1 } | ConvertTo-Json -Depth 20 -Compress
    $r = Invoke-RestMethod -Uri $api -Method Post -ContentType 'application/json-rpc' -Headers $headers -Body ([Text.Encoding]::UTF8.GetBytes($body))
    if ($r.error) { throw "$method failed: $($r.error.message) $($r.error.data)" }
    return $r.result
}

# Docker prints progress on stderr; Windows PowerShell 5 would treat that as an error
function Invoke-Docker {
    $ErrorActionPreference = 'Continue'
    & docker @args 2>&1 | ForEach-Object { "$_" } | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "docker $($args -join ' ') failed (exit $LASTEXITCODE)" }
}

# --- Files the containers need -------------------------------------------
New-Item -ItemType Directory -Force "$lab\alertscripts", "$lab\certs" | Out-Null
Copy-Item "$lab\..\zabbix_graph_email.py" "$lab\alertscripts\" -Force
Copy-Item "$lab\..\lang" "$lab\alertscripts\" -Recurse -Force
if (-not (Test-Path "$lab\certs\cert.pem")) {
    # Self-signed certificate so Mailpit offers STARTTLS, like a real mail server
    Invoke-Docker run --rm -v "${lab}\certs:/certs" alpine/openssl req -x509 -newkey rsa:2048 -nodes `
        -keyout /certs/key.pem -out /certs/cert.pem -days 3650 -subj "/CN=mailpit"
}
if (-not (Test-Path "$lab\alertscripts\.env")) { Set-Content "$lab\alertscripts\.env" '' -Encoding ascii }

Push-Location $lab
Write-Host 'Starting containers (the first build takes a few minutes)...'
Invoke-Docker compose up -d --build
Pop-Location

for ($i = 0; $i -lt 60; $i++) {
    try { $v = Invoke-Zbx 'apiinfo.version' @{}; break } catch { Start-Sleep 5 }
}
Write-Host "Zabbix API $v is up"
$script:auth = Invoke-Zbx 'user.login' @{ username = 'Admin'; password = 'zabbix' }

if (Invoke-Zbx 'mediatype.get' @{ output = @('mediatypeid'); filter = @{ name = 'Graph email' } }) {
    Write-Host 'Lab is already configured. For a fresh start: docker compose down -v, then run this again.'
    return
}

# --- API token for the script -> alertscripts/.env -------------------------
$tokenId = (Invoke-Zbx 'token.create' @{ name = 'graph-email'; userid = '1' }).tokenids[0]
$token = (Invoke-Zbx 'token.generate' @($tokenId))[0].token
@"
ZABBIX_URL=http://zabbix-web:8080/
ZABBIX_PUBLIC_URL=http://localhost:8080
ZABBIX_API_TOKEN=$token
ZABBIX_USER=Admin
ZABBIX_PASSWORD=zabbix
CUSTOMERS_INI_PATH=/etc/zabbix/customers.ini
"@ | Set-Content -Path "$lab\alertscripts\.env" -Encoding ascii

# --- SMTP settings as global macros (Mailpit) ------------------------------
foreach ($m in @(@('{$SMTP_USER}', 'zabbix@lab.example.com'), @('{$SMTP_PASSWORD}', 'lab'),
                 @('{$SMTP_SERVER}', 'mailpit'), @('{$SMTP_PORT}', '1025'))) {
    Invoke-Zbx 'usermacro.createglobal' @{ macro = $m[0]; value = $m[1] } | Out-Null
}

# --- Two media types: main email and escalation ----------------------------
function New-GraphMediaType($name, [string[]]$params) {
    $i = 0
    (Invoke-Zbx 'mediatype.create' @{
        name = $name; type = 1; status = 0; exec_path = 'zabbix_graph_email.py'
        parameters = @($params | ForEach-Object { @{ sortorder = $i++; value = $_ } })
        message_templates = @(@{ eventsource = 0; recovery = 0; subject = 'Problem: {EVENT.NAME}'; message = '{EVENT.NAME}' })
    }).mediatypeids[0]
}
$mainMt = New-GraphMediaType 'Graph email' @('{EVENT.ID}', '{$CUSTOMER_ID}')
$escalationMt = New-GraphMediaType 'Graph email (escalation)' @('{EVENT.ID}', '{ALERT.SENDTO}', 'escalation')

# Main email: Admin has the media; "Send to" is unused, customers.ini decides
Invoke-Zbx 'user.update' @{ userid = '1'; medias = @(@{ mediatypeid = $mainMt; sendto = 'unused'; active = 0; severity = 63; period = '1-7,00:00-24:00' }) } | Out-Null

# Escalation: a user whose "Send to" is the team lead
$adminGroup = (Invoke-Zbx 'usergroup.get' @{ output = @('usrgrpid'); filter = @{ name = 'Zabbix administrators' } })[0].usrgrpid
$role = (Invoke-Zbx 'role.get' @{ output = @('roleid'); filter = @{ name = 'Super admin role' } })[0].roleid
$escalationUser = (Invoke-Zbx 'user.create' @{
    username = 'escalation'; name = 'SOC/NOC'; surname = 'Team lead'; passwd = 'Lab-only-pass-123'
    roleid = $role; usrgrps = @(@{ usrgrpid = $adminGroup })
    medias = @(@{ mediatypeid = $escalationMt; sendto = @('team-lead@lab.example.com'); active = 0; severity = 63; period = '1-7,00:00-24:00' })
}).userids[0]

# --- One action: step 1 main email, step 2 escalation -----------------------
# Severity >= Warning (the lowest anyone wants: the team). The script decides
# per customer. Step 2 only runs if the problem is still not acknowledged.
# Lab: escalate after 2 minutes so you can watch it; use e.g. 2h in production.
Invoke-Zbx 'action.create' @{
    name = 'Graph email'; eventsource = 0; status = 0; esc_period = '2m'
    filter = @{ evaltype = 0; conditions = @(@{ conditiontype = 4; operator = 5; value = '2' }) }   # severity >= Warning
    operations = @(
        @{ operationtype = 0; esc_step_from = 1; esc_step_to = 1
           opmessage = @{ default_msg = 1; mediatypeid = $mainMt }; opmessage_usr = @(@{ userid = '1' }) },
        @{ operationtype = 0; esc_step_from = 2; esc_step_to = 2; evaltype = 0
           opconditions = @(@{ conditiontype = 14; operator = 0; value = '0' })                      # not acknowledged
           opmessage = @{ default_msg = 1; mediatypeid = $escalationMt }; opmessage_usr = @(@{ userid = $escalationUser }) }
    )
} | Out-Null

# --- A customer host and test alerts ---------------------------------------
$zabbixServerHost = (Invoke-Zbx 'host.get' @{ output = @('hostid'); filter = @{ host = 'Zabbix server' } })[0].hostid
Invoke-Zbx 'host.update' @{ hostid = $zabbixServerHost; status = 1 } | Out-Null   # its agent is not reachable here

$group = (Invoke-Zbx 'hostgroup.create' @{ name = 'Customers' }).groupids[0]
$template = (Invoke-Zbx 'template.get' @{ output = @('templateid'); filter = @{ host = @('Linux by Zabbix agent') } })[0].templateid
Invoke-Zbx 'host.create' @{
    host = 'customer-a-web01'
    groups = @(@{ groupid = $group }); templates = @(@{ templateid = $template })
    interfaces = @(@{ type = 1; main = 1; useip = 0; ip = ''; dns = 'customer-a-web01'; port = '10050' })
    macros = @(
        @{ macro = '{$CUSTOMER_ID}'; value = 'customer_a' },
        @{ macro = '{$VFS.FS.FSTYPE.MATCHES}'; value = '^(overlay)$' }   # discover the container's / filesystem
    )
} | Out-Null

Write-Host 'Waiting for Zabbix to discover the filesystem items (up to 4 minutes)...'
Invoke-Docker exec zabbix-lab-zabbix-server-1 zabbix_server -R config_cache_reload
for ($i = 0; $i -lt 48; $i++) {
    if (Invoke-Zbx 'item.get' @{ output = @('itemid'); host = 'customer-a-web01'; filter = @{ key_ = 'vfs.fs.dependent.size[/,pused]' } }) { break }
    Start-Sleep 5
}

Invoke-Zbx 'trigger.create' @(
    @{ description = 'Test: CPU load and memory on {HOST.NAME}'; priority = 4
       expression = 'last(/customer-a-web01/system.cpu.load[all,avg1])>=0 and last(/customer-a-web01/vm.memory.size[available])>0' },
    @{ description = 'Test: disk / is filling up on {HOST.NAME}'; priority = 2
       expression = 'last(/customer-a-web01/vfs.fs.dependent.size[/,pused])>1' }
) | Out-Null
Invoke-Docker exec zabbix-lab-zabbix-server-1 zabbix_server -R config_cache_reload

Write-Host ''
Write-Host 'Done. The test alerts fire within about 2 minutes.'
Write-Host '  Zabbix:  http://localhost:8080   (Admin / zabbix)'
Write-Host '  Emails:  http://localhost:8025'
