param(
    [ValidateSet("check", "practice", "final")]
    [string]$Mode = "check",
    [int]$Port = 8787,
    [string]$Query = "WAL checkpoint triggers size",
    [string]$Name = "",
    [string]$TeamName = "",
    [string]$Email = "",
    [string]$EngineName = "AgentSearch",
    [string]$Resume = ""
)

$bash = "C:\Program Files\Git\bin\bash.exe"
if (-not (Test-Path $bash)) {
    Write-Error "Git Bash not found at $bash. Install Git for Windows or run scripts/run-benchmark.sh inside WSL/Bash."
    exit 1
}

$env:MODE = $Mode
$env:PORT = "$Port"
$env:QUERY = $Query
$env:ENGINE_CMD = ".venv/Scripts/python.exe server.py --port $Port"
$env:ENGINE_NAME = $EngineName
if ($Name) { $env:NAME = $Name }
if ($TeamName) { $env:TEAM_NAME = $TeamName }
if ($Email) { $env:EMAIL = $Email }
if ($Resume) {
    $env:RESUME = $Resume
} else {
    Remove-Item Env:RESUME -ErrorAction SilentlyContinue
}

& $bash "scripts/run-benchmark.sh"
exit $LASTEXITCODE
