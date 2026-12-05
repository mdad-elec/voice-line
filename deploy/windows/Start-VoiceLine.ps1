<#
.SYNOPSIS
Start the voice line's two processes on Windows (the line and the WebRTC leg) and stop both with Ctrl+C.

.DESCRIPTION
Run on Windows 11 with a real WebRTC call (Serve, with the stand-in talker): see deploy/windows/README.md.

  -Mode Serve      the real line: `voice-line --config <Config> serve` and `... rtc`, as the Linux units and the macOS agents
                   run them. Logs go to %LOCALAPPDATA%\voice-line\logs.
  -Mode AudioTest  the speech models with a stand-in copy (tests/fake_fork.py) and a test door (a folder): no coding agent, no
                   working session. Loopback ports 8872 (line) and 8873 (leg) unless -LinePort / -LegPort; state, key and
                   logs under %LOCALAPPDATA%\voice-line\AudioTest. Run `voice-line fetch-models` first.

Both set PYTHONUTF8=1: the line's records and prompts are UTF-8, and Windows' own default code page is not.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('Serve', 'AudioTest')]
    [string]$Mode,
    [string]$Config,
    [string]$Python,
    [ValidateRange(1024, 65535)]
    [int]$LinePort = 8872,
    [ValidateRange(1024, 65535)]
    [int]$LegPort = 8873
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
if (!$Python) { $Python = Join-Path $root '.venv/Scripts/python.exe' }
$Python = (Get-Command $Python -CommandType Application).Source
$local = Join-Path $env:LOCALAPPDATA 'voice-line'

$variables = @{ PYTHONUTF8 = '1' }
if ($Mode -eq 'Serve') {
    if (!$Config) { throw 'Pass -Config: the voice-line.toml both processes read.' }
    $Config = (Resolve-Path -LiteralPath $Config).Path
    $logs = Join-Path $local 'logs'
    $configArgs = @('--config', $Config)
} else {
    if ($LinePort -eq $LegPort) { throw 'The line and leg ports must differ.' }
    $state = Join-Path $local 'AudioTest'
    $logs = $state
    New-Item -ItemType Directory -Path $state -Force | Out-Null
    $empty = Join-Path $state 'none.toml'            # (no voice-line.toml of the checkout is read: every setting is below)
    if (!(Test-Path -LiteralPath $empty)) { [IO.File]::WriteAllText($empty, '') }
    $fixture = Join-Path $root 'tests/fake_fork.py'
    $configArgs = @('--config', $empty)
    $variables += @{
        VOICE_LINE_LINE_PORT = [string]$LinePort
        VOICE_LINE_RTC_PORT = [string]$LegPort
        VOICE_LINE_RTC_MODE = 'loopback'
        VOICE_LINE_LINE_STATE_DIR = $state
        VOICE_LINE_LINE_KEY_FILE = (Join-Path $state 'key')
        VOICE_LINE_LINE_TITLE = 'Windows audio test'
        VOICE_LINE_TEST_DOOR_DIR = (Join-Path $state 'test-door')
        VOICE_LINE_TEST_TALKER_COMMAND = ('"{0}" "{1}"' -f $Python, $fixture)
    }
    $busy = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in @($LinePort, $LegPort) }
    if ($busy) { throw "A port is already in use: $LinePort or $LegPort" }
}
New-Item -ItemType Directory -Path $logs -Force | Out-Null

$saved = @{}
$children = @()
try {
    foreach ($name in $variables.Keys) {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $variables[$name], 'Process')
    }
    if ($Mode -eq 'AudioTest') {
        & $Python -m voice_line @configArgs make-key | Out-Null      # (keeps an existing key)
    }
    foreach ($command in @('serve', 'rtc')) {
        $log = Join-Path $logs $(if ($command -eq 'serve') { 'line' } else { 'rtc' })
        $child = Start-Process -FilePath $Python -ArgumentList (@('-u', '-m', 'voice_line') + $configArgs + @($command)) `
            -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput "$log.log" -RedirectStandardError "$log-error.log"
        $null = $child.Handle        # (read now, or ExitCode stays empty once the process has exited)
        $children += $child
    }
    if ($Mode -eq 'AudioTest') {
        Write-Host "Audio test on 127.0.0.1: the line on $LinePort, the leg on $LegPort. The page: http://127.0.0.1:$LegPort/?k=<the key in $state\key>"
    } else {
        Write-Host "The line and the leg run with $Config. Logs: $logs"
    }
    Write-Host 'Press Ctrl+C to stop both.'
    while ($true) {
        foreach ($child in $children) {
            if ($child.HasExited) { throw "voice line process $($child.Id) exited with $($child.ExitCode); see the logs in $logs" }
        }
        Start-Sleep -Milliseconds 500
    }
} finally {
    foreach ($child in $children) {
        if (!$child.HasExited) { Stop-Process -InputObject $child -ErrorAction SilentlyContinue }
    }
    foreach ($name in $saved.Keys) {
        [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process')
    }
}
