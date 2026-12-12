@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ==========================================
echo   Discord Voice Bot - Setup and Run
echo ==========================================
echo.

REM --- Stop running instance to avoid file locks ---
echo [0/5] Stopping existing bot instance (if running)...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Stop-ScheduledTask -TaskName 'DiscordBot-AutoStart' -ErrorAction SilentlyContinue; Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -like '*Default Project*bot.py*' -or $_.ExecutablePath -like '*Default Project*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Get-CimInstance Win32_Process -Filter \"Name='cmd.exe'\" | Where-Object { $_.CommandLine -like '*start-bot.cmd*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Start-Sleep -Seconds 1" >nul 2>nul

REM --- Find Python ---
set "PYTHON_CMD="
where py >nul 2>nul && set "PYTHON_CMD=py -3"
if not defined PYTHON_CMD where python >nul 2>nul && set "PYTHON_CMD=python"
if not defined PYTHON_CMD (
    if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
        set "PYTHON_CMD=%LocalAppData%\Programs\Python\Python312\python.exe"
    )
)
if not defined PYTHON_CMD (
    echo [ERROR] Python was not found.
    echo Install Python 3.10+ from https://www.python.org/downloads/ then run this file again.
    pause
    exit /b 1
)

REM --- Create venv if missing ---
if not exist ".venv\Scripts\python.exe" (
    echo [1/5] Creating virtual environment...
    %PYTHON_CMD% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
) else (
    echo [1/5] Virtual environment OK.
)

REM --- Install requirements ---
echo [2/5] Installing requirements...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Failed to install requirements.
    pause
    exit /b 1
)

REM --- Ensure .env exists ---
if not exist ".env" (
    copy /y ".env.example" ".env" >nul
)

REM --- Ensure VOICE_CHANNEL_ID is set ---
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p='.env'; $c=Get-Content $p -Raw; if($c -notmatch '(?m)^VOICE_CHANNEL_ID\s*='){ Add-Content -Path $p -Value \"`nVOICE_CHANNEL_ID=1580019278051287040\" }; $c=Get-Content $p -Raw; if($c -match '(?m)^VOICE_CHANNEL_ID\s*=\s*$'){ $c2 = $c -replace '(?m)^VOICE_CHANNEL_ID\s*=\s*$','VOICE_CHANNEL_ID=1580019278051287040'; Set-Content -Path $p -Value $c2 -Encoding UTF8 }"

REM --- Prompt for token if missing/placeholder ---
echo [3/5] Checking bot token...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p='.env'; $c=Get-Content $p -Raw; $m=[regex]::Match($c,'(?m)^DISCORD_TOKEN\s*=\s*(.*)\s*$'); $val=''; if($m.Success){$val=$m.Groups[1].Value.Trim()}; if($val.StartsWith('\"') -and $val.EndsWith('\"')){$val=$val.Trim('\"')}; if($val.StartsWith(\"'\") -and $val.EndsWith(\"'\")){$val=$val.Trim(\"'\")}; if([string]::IsNullOrWhiteSpace($val) -or $val -eq 'PASTE_YOUR_NEW_BOT_TOKEN_HERE' -or $val.Length -lt 20){ Write-Host ''; Write-Host 'DISCORD_TOKEN is missing/invalid in .env.' -ForegroundColor Yellow; Write-Host 'IMPORTANT: Use the BOT TOKEN from Discord Developer Portal (Bot -> Reset Token / Copy Token).'; Write-Host 'Do NOT use Client Secret. If old token was shared, reset it first.'; $t = Read-Host 'Paste NEW bot token (local input)'; if([string]::IsNullOrWhiteSpace($t)){ Write-Host '[ERROR] No token entered.' -ForegroundColor Red; exit 2 }; $t=$t.Trim(); if($t.StartsWith('\"') -and $t.EndsWith('\"')){$t=$t.Trim('\"')}; if($t.StartsWith(\"'\") -and $t.EndsWith(\"'\")){$t=$t.Trim(\"'\")}; if($t.StartsWith('Bot ')){$t=$t.Substring(4).Trim()}; if($t.Length -lt 20 -or $t -notmatch '\.'){ Write-Host '[ERROR] That does not look like a Discord bot token.' -ForegroundColor Red; exit 2 }; if($c -match '(?m)^DISCORD_TOKEN\s*=.*$'){ $c = [regex]::Replace($c,'(?m)^DISCORD_TOKEN\s*=.*$','DISCORD_TOKEN='+$t) } else { $c = \"DISCORD_TOKEN=$t`n\" + $c }; Set-Content -Path $p -Value $c -Encoding UTF8; Write-Host 'Token saved to .env (local file).' -ForegroundColor Green } else { if($c -match '(?m)^DISCORD_TOKEN\s*=.*$'){ $c = [regex]::Replace($c,'(?m)^DISCORD_TOKEN\s*=.*$','DISCORD_TOKEN='+$val) ; Set-Content -Path $p -Value $c -Encoding UTF8 }; Write-Host 'Token is set in .env.' }"
if errorlevel 2 (
    echo.
    echo Token was not provided/valid. Edit .env manually then run this file again.
    pause
    exit /b 1
)
if errorlevel 1 (
    echo [ERROR] Failed while checking/saving token.
    pause
    exit /b 1
)

REM --- Install autostart task ---
echo [4/5] Installing auto-start task (runs at logon + restarts on failure)...
powershell -NoProfile -ExecutionPolicy Bypass -File ".\install-autostart.ps1"
if errorlevel 1 (
    echo [ERROR] Failed to install auto-start task.
    pause
    exit /b 1
)

REM --- Start task now ---
echo [5/5] Starting bot...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Stop-ScheduledTask -TaskName 'DiscordBot-AutoStart' -ErrorAction SilentlyContinue; Start-Sleep -Seconds 1; Start-ScheduledTask -TaskName 'DiscordBot-AutoStart'; Start-Sleep -Seconds 2; Get-ScheduledTask -TaskName 'DiscordBot-AutoStart' | Select-Object TaskName,State,LastTaskResult | Format-Table -AutoSize | Out-String | Write-Host"

echo.
echo Done. The bot should now be running and will auto-start on logon.
echo Voice channel ID: 1580019278051287040
echo Logs: %~dp0bot.log
echo Errors: %~dp0bot.err.log
echo.
echo To stop it:      powershell -Command "Stop-ScheduledTask -TaskName 'DiscordBot-AutoStart'"
echo To remove auto-start: powershell -ExecutionPolicy Bypass -File "%~dp0uninstall-autostart.ps1"
echo.
pause
