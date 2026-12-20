# Remove the logon task. The token file is left in place; delete
# %USERPROFILE%\.cityheaven-mcp-token yourself if you want it gone.
param([string]$TaskName = "CityHeavenMCP")
$ErrorActionPreference = "Stop"
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "Task '$TaskName' removed."
