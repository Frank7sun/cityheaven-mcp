# Install (current user, no admin): generate a token file if absent and
# register a logon Scheduled Task that keeps the MCP server running.
#
# The token is generated LOCALLY on this machine and stored only in
# %USERPROFILE%\.cityheaven-mcp-token. Keep it secret; give it only to your MCP client when registering the connector (raw token only, no
# "Bearer " prefix). Do NOT paste it into chat.
param(
    [string]$Python = "python",
    [int]$Port = 8765,
    [string]$TaskName = "CityHeavenMCP"
)
$ErrorActionPreference = "Stop"

$tokenFile = Join-Path $env:USERPROFILE ".cityheaven-mcp-token"
if (-not (Test-Path $tokenFile)) {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $token = -join ($bytes | ForEach-Object { $_.ToString("x2") })
    Set-Content -Path $tokenFile -Value $token -NoNewline -Encoding ascii
    # Restrict the token file to the current user.
    icacls $tokenFile /inheritance:r /grant:r "$($env:USERNAME):F" | Out-Null
    Write-Host "Generated token file: $tokenFile"
    Write-Host "Keep it secret; give it only to your MCP client."
} else {
    Write-Host "Token file already exists: $tokenFile (left unchanged)"
}

$startScript = Join-Path $PSScriptRoot "start-cityheaven-mcp.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$startScript`" -Python `"$Python`" -Port $Port"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Description "CityHeaven read-only remote MCP (127.0.0.1:$Port)" `
    -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "Task '$TaskName' registered and started. Check: http://127.0.0.1:$Port/healthz"
