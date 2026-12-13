# Run SmartTrack on Windows (VS Code + PowerShell)

> Part of the [SmartTrack README](../README.md). macOS and Linux steps are in the README.

These steps are for Windows 10/11 with VS Code and PowerShell. They were written and checked against the code on
Linux (Python 3.12, PostgreSQL 16); they have **not** yet been run on a real Windows machine.
Run every command in the **VS Code terminal (PowerShell)**, one block at a time.

## 1. Find the project root after unpacking the ZIP

Right-click the ZIP → **Extract All…**. The project root is the folder that contains **both** `app.py` and
`requirements.txt`. GitHub ZIPs add one extra folder level (for example `SmartTrack-Final-main`).
To find it, open PowerShell in the folder you extracted to and run:

```powershell
Get-ChildItem -Recurse -Filter app.py | Select-Object -ExpandProperty DirectoryName
```

Go to the folder that command printed (replace the example path) and check both files are there:

```powershell
Set-Location "C:\Users\you\Downloads\SmartTrack-Final-main"
```

```powershell
Test-Path .\app.py, .\requirements.txt
```

Both lines must say `True`. In VS Code use **File → Open Folder…** on this folder, then **Terminal → New Terminal**.

## 2. Python 3.12 and the virtual environment

Install Python 3.12 from python.org (tick **Add python.exe to PATH**) or with winget:

```powershell
winget install -e --id Python.Python.3.12
```

Create `.venv` in the project root and activate it:

```powershell
py -3.12 -m venv .venv
```

```powershell
.\.venv\Scripts\Activate.ps1
```

If PowerShell says running scripts is disabled, allow it for this terminal only and activate again:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

Install the dependencies (the prompt now starts with `(.venv)`):

```powershell
python -m pip install --upgrade pip
```

```powershell
python -m pip install -r requirements.txt
```

In VS Code, **Ctrl+Shift+P → Python: Select Interpreter** → choose `.venv\Scripts\python.exe`.

## 3. PostgreSQL

Install PostgreSQL 17 with the installer from postgresql.org (Windows → EDB installer) or with winget, and remember
the password you set for the `postgres` user:

```powershell
winget install -e --id PostgreSQL.PostgreSQL.17
```

Create the application user and two databases: `smarttrack_db` for the app and the separate, disposable
`smarttrack_test` for tests. Replace `CHOOSE_A_STRONG_PASSWORD` (the tool asks for the `postgres` password):

```powershell
& "C:\Program Files\PostgreSQL\17\bin\psql.exe" -U postgres -h localhost -c "CREATE USER smarttrack_user WITH PASSWORD 'CHOOSE_A_STRONG_PASSWORD'"
```

```powershell
& "C:\Program Files\PostgreSQL\17\bin\psql.exe" -U postgres -h localhost -c "CREATE DATABASE smarttrack_db OWNER smarttrack_user"
```

```powershell
& "C:\Program Files\PostgreSQL\17\bin\psql.exe" -U postgres -h localhost -c "CREATE DATABASE smarttrack_test OWNER smarttrack_user"
```

## 4. Connection settings with `$env:`

Variables set with `$env:` last only for the current terminal. Set them again in every new terminal (or use the
`.env` option below). URL-encode special characters in the password (`@` → `%40`, `#` → `%23`, `:` → `%3A`).

```powershell
$env:DATABASE_URL = "postgresql://smarttrack_user:CHOOSE_A_STRONG_PASSWORD@localhost:5432/smarttrack_db"
```

```powershell
$env:DEVELOPMENT_EMAIL = "1"
```

`DEVELOPMENT_EMAIL=1` prints registration and reset codes in the terminal when no email transport is configured. Login codes are deliberately not printed; configure SMTP or Brevo/Resend (see [Email](../README.md#email) in the README), or use the automated tests (email mocked).

**Optional — keep the settings in `.env`** (Git-ignored): copy the template once, edit `.env` in VS Code, then load
it in each new terminal. `start-env.sh` is for macOS/zsh only; this line does the same in PowerShell:

```powershell
Copy-Item .env.example .env
```

```powershell
Get-Content .env | Where-Object { $_ -match '^\s*[A-Za-z_][A-Za-z0-9_]*=' } | ForEach-Object { $name, $value = $_ -split '=', 2; Set-Item -Path "Env:$($name.Trim())" -Value $value.Trim() }
```

## 5. Create the tables and the first administrator

`init-db` is additive and safe to run again:

```powershell
python app.py init-db
```

Create the single main administrator (asks for the email and a password of 8+ characters):

```powershell
python app.py create-admin
```

## 6. Start SmartTrack

```powershell
python -m uvicorn app:app --reload
```

Open http://127.0.0.1:8000 (use `127.0.0.1`, not `localhost`). Stop the server with **Ctrl+C**.

## 7. Run the tests with the separate `smarttrack_test` database

The tests delete and recreate every table in this database and refuse any database whose name does not contain
`test`. They never use `DATABASE_URL`.

```powershell
$env:SMARTTRACK_TEST_DATABASE_URL = "postgresql://smarttrack_user:CHOOSE_A_STRONG_PASSWORD@localhost:5432/smarttrack_test"
```

```powershell
python -m pytest -q
```

Without `SMARTTRACK_TEST_DATABASE_URL`, only the tests that do not need a database run (the others are skipped).

## 8. Optional: enable Gemini for the AI Assistant

The AI Assistant works without a key, using SmartTrack's built-in help. Gemini (free tier) is used only for demo accounts
with fictional data, so it needs demo mode (see the README). Create a key in Google AI Studio on a project without billing, set it in the terminal before starting the
server — or put it in `.env` — and restart Uvicorn:

```powershell
$env:GEMINI_API_KEY = "PASTE_YOUR_KEY_HERE"
```

```powershell
$env:SMARTTRACK_AI_MODEL = "gemini-3.5-flash-lite"
```

To turn Gemini off again in this terminal (the built-in answers keep working):

```powershell
Remove-Item Env:GEMINI_API_KEY
```
