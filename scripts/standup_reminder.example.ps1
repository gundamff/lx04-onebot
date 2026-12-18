# Example: Windows Task Scheduler / every-2-hours standup reminder.
# Register yourself (NOT auto-installed), e.g.:
#   schtasks /Create /TN "LX04-StandupReminder" /SC HOURLY /MO 2 /TR "powershell -File D:\gits\lx04-onebot\scripts\standup_reminder.example.ps1"
#
# Requires: host lx04-onebot on :8875 and [proactive] speak_base_url_hint pointing at the speaker :8876.

$ErrorActionPreference = "Stop"
$HostUrl = if ($env:LX04_HOST) { $env:LX04_HOST } else { "http://127.0.0.1:8875" }
# Repo root = parent of scripts/
$Root = Split-Path -Parent $PSScriptRoot
python "$Root\scripts\proactive_announce.py" reminder --host $HostUrl
