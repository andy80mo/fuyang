@echo off
rem Install/refresh the FuyangSshd scheduled task and start the device now.
rem
rem Why schtasks: launching sshd with `start /b` or Start-Process leaves the
rem calling shell blocked on sshd's inherited stdout/stderr. A scheduled task
rem runs sshd in its own session, so this script returns immediately.
rem
rem Idempotent: safe to re-run.
setlocal
set "HERE=%~dp0"
set "CMD=%HERE%sshd-start.cmd"
set "TASK=FuyangSshd"

schtasks /Create /TN "%TASK%" /TR "\"%CMD%\"" /SC ONCE /ST 00:00 /RU %USERNAME% /F >nul 2>&1
if errorlevel 1 (
  echo ERROR: could not create scheduled task %TASK%
  exit /b 1
)
echo scheduled task %TASK% registered -^> %CMD%

schtasks /Run /TN "%TASK%" >nul 2>&1

powershell -NoProfile -Command "Start-Sleep -Seconds 4; $c=New-Object System.Net.Sockets.TcpClient; try{ $a=$c.BeginConnect('127.0.0.1',2222,$null,$null); if($a.AsyncWaitHandle.WaitOne(4000) -and $c.Connected){'device sshbox is listening on 127.0.0.1:2222'; exit 0} else {'device FAILED to come up'; exit 1} }catch{ 'ERR ' + $_.Exception.Message; exit 1 } finally{$c.Close() }"
endlocal