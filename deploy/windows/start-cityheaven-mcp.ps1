# Start the CityHeaven remote MCP server on 127.0.0.1:8765.
# Token source, in order: $env:CITYHEAVEN_MCP_TOKEN, else the token file
# %USERPROFILE%\.cityheaven-mcp-token (kept OUTSIDE this repo/zip).
# Never commit or paste the token into chat.
param(
    [string]$Python = "python",
    [int]$Port = 8765
)
$ErrorActionPreference = "Stop"

if (-not $env:CITYHEAVEN_MCP_TOKEN) {
    $tokenFile = Join-Path $env:USERPROFILE ".cityheaven-mcp-token"
    if (Test-Path $tokenFile) {
        $env:CITYHEAVEN_MCP_TOKEN = (Get-Content $tokenFile -Raw).Trim()
    }
}
if (-not $env:CITYHEAVEN_MCP_TOKEN -or $env:CITYHEAVEN_MCP_TOKEN.Length -lt 32) {
    Write-Error "CITYHEAVEN_MCP_TOKEN is missing or shorter than 32 chars. Run install-scheduled-task.ps1 first, or set the env var."
    exit 2
}

$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$server = Join-Path $root "bin\cityheaven_http_mcp.py"
& $Python $server --host 127.0.0.1 --port $Port
exit $LASTEXITCODE
