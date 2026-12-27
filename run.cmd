@echo off
rem Runs run.sh on Windows with the bash that comes with Git: "run deploy", "run start", "run stop" ...
setlocal
cd /d "%~dp0"
for %%G in ("%ProgramFiles%\Git\bin\bash.exe" "%LocalAppData%\Programs\Git\bin\bash.exe") do if exist %%G (
  %%G run.sh %*
  exit /b
)
echo Git for Windows is needed once: https://git-scm.com/download/win
exit /b 1
