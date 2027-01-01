@echo off
rem Fuyang sshd launcher: portable OpenSSH on 127.0.0.1:2222.
rem Does not touch system port 22. Idempotent: safe to call from schtasks.
rem Paths resolved from this script location so CJK dirs work under GBK codepage.
rem
rem Note: sshd must be FULLY detached, otherwise the calling shell blocks on
rem sshd's stdout. `start /b` with redirection is NOT enough; Start-Process
rem in a separate powershell process detaches cleanly and returns at once.
setlocal
set "HERE=%~dp0"
set "SSHDDIR=%HERE%sshd-portable\OpenSSH-Win64"
set "CONF=%HERE%sshd-etc\sshd_config"
set "LOG=%HERE%sshd-etc\sshd.log"

powershell -NoProfile -Command "$c=New-Object System.Net.Sockets.TcpClient; try{ $a=$c.BeginConnect('127.0.0.1',2222,$null,$null); if($a.AsyncWaitHandle.WaitOne(1500) -and $c.Connected){exit 0} }catch{} finally{$c.Close()}; exit 1"
if not errorlevel 1 (
  echo sshd already listening on 2222
  exit /b 0
)

if not exist "%SSHDDIR%\sshd.exe" (
  echo ERROR: sshd.exe missing. Run sshd-fetch.cmd first.
  exit /b 1
)

powershell -NoProfile -Command "Start-Process -FilePath '%SSHDDIR%\sshd.exe' -ArgumentList '-f','\"%CONF%\"','-D','-e' -WindowStyle Hidden -RedirectStandardOutput '%LOG%'; Start-Sleep -Seconds 2; $c=New-Object System.Net.Sockets.TcpClient; try{ $a=$c.BeginConnect('127.0.0.1',2222,$null,$null); if($a.AsyncWaitHandle.WaitOne(4000) -and $c.Connected){'sshd started on 2222'; exit 0} else {'sshd FAILED to listen'; exit 1} }catch{ 'sshd ERR ' + $_.Exception.Message; exit 1 } finally{$c.Close() }"
endlocal