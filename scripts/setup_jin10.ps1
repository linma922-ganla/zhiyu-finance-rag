param(
    [ValidateSet('Setup', 'Run', 'Status', 'Probe')]
    [string]$Mode = 'Setup',
    [string]$Python = '',
    [datetime]$At = [datetime]::Today.AddHours(7).AddMinutes(10),
    [string]$Date,
    [ValidateRange(0, 366)]
    [int]$Days = 0,
    [ValidateRange(1, 10000)]
    [int]$MaxPages = 100,
    [switch]$Direct
)

$ErrorActionPreference = 'Stop'
$taskName = 'ZhiyuRag-Jin10-Daily'
$state = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'ZhiyuRag\Jin10'
$credential = Join-Path $state 'token.clixml'
$log = Join-Path $state 'sync.log'
$projectRoot = Split-Path -Parent $PSScriptRoot
$db = if ($env:ZHIYU_SOURCE_DB) { $env:ZHIYU_SOURCE_DB } else { Join-Path $projectRoot 'data\jin10.sqlite3' }

if ($Mode -eq 'Status') {
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    $info = if ($task) { Get-ScheduledTaskInfo -TaskName $taskName }
    [PSCustomObject]@{
        CredentialSaved = Test-Path -LiteralPath $credential
        DatabaseCreated = Test-Path -LiteralPath $db
        ScheduleState = if ($task) { $task.State } else { 'Not registered' }
        LastRunTime = $info.LastRunTime
        LastTaskResult = $info.LastTaskResult
        NextRunTime = $info.NextRunTime
        Log = $log
    } | Format-List
    return
}

# Resolve the interpreter once so the scheduled task stores an absolute path.
if (-not $Python) {
    $Python = 'python'
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    $command = Get-Command $Python -ErrorAction SilentlyContinue
    if ($command) { $Python = $command.Source }
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'Python executable not found. Install it on PATH, or pass its absolute path with -Python.'
}
$Python = (Resolve-Path -LiteralPath $Python).Path

function Invoke-Jin10 {
    param([securestring]$Secret, [string]$Action, [string[]]$Extra = @())
    $priorToken = [Environment]::GetEnvironmentVariable('JIN10_MCP_TOKEN', 'Process')
    $priorEncoding = [Console]::OutputEncoding
    $tokenPtr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secret)
    try {
        [Environment]::SetEnvironmentVariable('JIN10_MCP_TOKEN',
            [Runtime.InteropServices.Marshal]::PtrToStringBSTR($tokenPtr), 'Process')
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        $ErrorActionPreference = 'Continue'
        Push-Location -LiteralPath $projectRoot
        try {
            $lines = & $Python -X utf8 -m zhiyu_finance --ingest $Action @Extra 2>&1
            $code = $LASTEXITCODE
        }
        finally {
            Pop-Location
        }
        return @{ Code = $code; Lines = @($lines | ForEach-Object { $_.ToString() }) }
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($tokenPtr)
        [Environment]::SetEnvironmentVariable('JIN10_MCP_TOKEN', $priorToken, 'Process')
        [Console]::OutputEncoding = $priorEncoding
    }
}

if ($Mode -eq 'Setup') {
    if ($Date -or $Days -gt 0) { throw 'Use -Date or -Days with -Mode Run for backfills.' }
    $secret = Read-Host 'Paste your Jin10 MCP Token here (hidden input)' -AsSecureString
    try {
        if ($secret.Length -eq 0) { throw 'The token cannot be empty.' }
        $result = Invoke-Jin10 -Secret $secret -Action 'probe' -Extra $(if ($Direct) { @('--direct') } else { @() })
        $result.Lines | Write-Output
        if ($result.Code -ne 0) { throw 'Connection check failed. No new credential or schedule was saved.' }
        New-Item -ItemType Directory -Path $state -Force | Out-Null
        $temp = Join-Path $state ([IO.Path]::GetRandomFileName())
        try {
            # SecureString CLIXML uses Windows DPAPI for the current user.
            $secret | Export-Clixml -LiteralPath $temp
            if (Test-Path -LiteralPath $credential) {
                [IO.File]::Replace($temp, $credential, [NullString]::Value)
            } else {
                [IO.File]::Move($temp, $credential)
            }
        }
        finally {
            if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp }
        }
    }
    finally {
        $secret.Dispose()
    }
    $runArgs = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "{0}" -Mode Run -Python "{1}" -MaxPages {2}' -f $PSCommandPath, $Python, $MaxPages
    if ($Direct) { $runArgs += ' -Direct' }
    $action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Argument $runArgs -WorkingDirectory $projectRoot
    $trigger = New-ScheduledTaskTrigger -Daily -At $At
    $account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
    $taskParams = @{
        TaskName = $taskName
        Action = $action
        Trigger = $trigger
        Principal = $principal
        Settings = $settings
        Description = 'Daily Jin10 news sync for Zhiyu RAG'
        Force = $true
    }
    Register-ScheduledTask @taskParams | Out-Null
    Write-Output ('Scheduled daily at {0} Windows local time.' -f $At.ToString('HH:mm'))
    Start-ScheduledTask -TaskName $taskName
    Write-Output "First sync started. Check -Mode Status and $log"
    return
}

New-Item -ItemType Directory -Path $state -Force | Out-Null
try {
    if (-not (Test-Path -LiteralPath $credential -PathType Leaf)) {
        throw 'Missing encrypted token. Run -Mode Setup first.'
    }
    $extra = @('--max-pages', "$MaxPages")
    if ($Date -and $Days -gt 0) { throw 'Use either -Date or -Days, not both.' }
    if ($Date) { $extra += @('--date', $Date) }
    if ($Days -gt 0) { $extra += @('--days', "$Days") }
    if ($Direct) { $extra += '--direct' }
    $secret = Import-Clixml -LiteralPath $credential
    try {
        $operation = if ($Mode -eq 'Probe') { 'probe' } else { 'sync' }
        $result = Invoke-Jin10 -Secret $secret -Action $operation -Extra $extra
    }
    finally {
        $secret.Dispose()
    }
    $code = $result.Code
    $lines = $result.Lines
}
catch {
    $code = 1
    $lines = @('Could not load the local credential or start synchronization: ' + $_.Exception.GetType().Name)
}
$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz'
$lines | ForEach-Object { "[$stamp] $_" } | Add-Content -LiteralPath $log -Encoding UTF8
$lines | Write-Output
exit $code
