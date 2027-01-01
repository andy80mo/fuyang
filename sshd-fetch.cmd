@echo off
rem Fetch portable OpenSSH for the fuyang ssh device (sshbox).
rem Idempotent: skips download if sshd.exe is already present.
rem Binaries are gitignored on purpose; this regenerates them.
setlocal
set "HERE=%~dp0"
set "DEST=%HERE%sshd-portable\OpenSSH-Win64"
set "ZIP=%TEMP%\OpenSSH-Win64.zip"
set "REL=10.4.0.0p1-Preview"

if exist "%DEST%\sshd.exe" (
  echo sshd already present at %DEST%
  exit /b 0
)

echo Downloading OpenSSH-Win64 %REL% ...
curl -sL --max-time 120 -o "%ZIP%" "https://github.com/PowerShell/Win32-OpenSSH/releases/download/%REL%/OpenSSH-Win64.zip"
if not exist "%ZIP%" (
  echo ERROR: download failed
  exit /b 1
)

echo Extracting ...
powershell -NoProfile -Command "Expand-Archive -Path '%ZIP%' -DestinationPath '%HERE%sshd-portable' -Force"
if not exist "%DEST%\sshd.exe" (
  echo ERROR: extraction failed, sshd.exe not found
  exit /b 1
)

if not exist "%HERE%sshd-etc\host_ed25519" (
  echo Generating host key ...
  "%DEST%\ssh-keygen.exe" -q -t ed25519 -f "%HERE%sshd-etc\host_ed25519" -N ""
)

if not exist "%USERPROFILE%\.ssh\authorized_keys" (
  echo Seeding authorized_keys from own public key ...
  copy "%USERPROFILE%\.ssh\id_ed25519.pub" "%USERPROFILE%\.ssh\authorized_keys" >nul
)

echo Done. Run sshd-start.cmd to bring the device up.
endlocal