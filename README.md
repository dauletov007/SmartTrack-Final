# SmartTrack — US1–21 (FastAPI + PostgreSQL)

Bilingual (EN/RU) student information system for **Admin, Teacher, Student and Parent**.
US1–9 cover accounts, verification, profiles and parent linking. US10–12 add course management,
weighted assessments (Pre-Final 60 % + Final Exam 40 %), grade entry and audited grade editing.

## User story guides

Each guide gives, for every story, the purpose, role, implemented behavior, click-by-click demo steps and links to the tests or QA evidence.
Steps were checked against the running app; anything not checked is labelled **Not performed** in the guide.

| Stories | Guide | Titles |
|---|---|---|
| US01–US03 | [docs/user-stories/US01-03.md](docs/user-stories/US01-03.md) | Learn about the platform · Create an account · Log in |
| US04–US06 | [docs/user-stories/US04-06.md](docs/user-stories/US04-06.md) | Choose user role · Student profile · Teacher profile |
| US07–US09 | [docs/user-stories/US07-09.md](docs/user-stories/US07-09.md) | Link parent to student · Edit profile · Role-based access control |
| US10–US12 | [docs/user-stories/US10-12.md](docs/user-stories/US10-12.md) | Course management · Enter grades · Edit grades |
| US13–US15 | [docs/user-stories/US13-15.md](docs/user-stories/US13-15.md) | Record attendance · View grades · View attendance |
| US16–US18 | [docs/user-stories/US16-18.md](docs/user-stories/US16-18.md) | Performance dashboard · Low performance alert · Attendance alert |
| US19–US21 | [docs/user-stories/US19-21.md](docs/user-stories/US19-21.md) | View child's performance · Performance report · Compare class performance |

Superseded reports (earlier change logs, QA reports and the UI redesign note) are kept in [`docs/archive/`](docs/archive/). The technical handoff is [`SMARTTRACK_HANDOFF.md`](SMARTTRACK_HANDOFF.md).

> **Final refinement (latest):** assessment approval is retired, grading is weighted (Pre-Final 60 % / Final Exam 40 %,
> Pass ≥ 50 %), teachers and admins can permanently delete assessments, admins can permanently delete users, and the
> teacher sidebar is reduced to Overview · My Courses · Reports · Class Comparison · Profile. Read
> **[`docs/archive/SMARTTRACK_FINAL_REFINEMENT.md`](docs/archive/SMARTTRACK_FINAL_REFINEMENT.md)** (what changed, how to upgrade the database) and
> **[`docs/archive/FINAL_REFINEMENT_QA_REPORT.md`](docs/archive/FINAL_REFINEMENT_QA_REPORT.md)** (test results). After updating the files, back up and run `init-db` once.

> **Security notice — OpenAI key.** Commit `ce53efd` published an OpenAI API key in `.env.example`. The file now
> contains an empty `OPENAI_API_KEY=` again, but the key remains in the public Git history. The account owner must
> **revoke that key in OpenAI Platform** (API keys page) and create a new one. Keep the new key only in your local,
> Git-ignored `.env` file or in the server's secret settings — never in `.env.example`, README or any committed file.

Windows users: see **[Windows (VS Code + PowerShell)](#windows-vs-code--powershell)**. macOS instructions follow below.

## Start the app (macOS, existing setup)

Use the system Python that already works (3.9.6), not the old `.venv`.

```bash
cd ~/Documents/"SmartTrack_Upgrade 2"
```

```bash
source start-env.sh
```

```bash
/usr/bin/python3 -m uvicorn app:app --reload
```

Open http://127.0.0.1:8000, log in as Admin, then click **Courses** in the top bar.

## Upgrading an existing database (one time)

The migration is **additive**: it only adds columns, constraints and indexes. It never drops or
recreates tables, and it keeps users, password hashes, profiles, parent links, invitations,
existing courses, grades and audit records.

1. Stop the server (Control+C).
2. **Back up** the database (asks for the `smarttrack_user` password from `.env`):

   ```bash
   pg_dump -h localhost -U smarttrack_user -d smarttrack_db -F c -f ~/smarttrack_backup_$(date +%Y%m%d_%H%M).dump
   ```

3. Apply the migration:

   ```bash
   source start-env.sh
   ```

   ```bash
   /usr/bin/python3 app.py init-db
   ```

   It is safe to run again. The same SQL is in `migrations/002_us10_12_workflow.sql` if you prefer `psql`.
4. Start the server as above. If you forget step 3, the server prints
   `database schema is out of date` at startup.

**Restore** (only if something went wrong):

```bash
pg_restore -h localhost -U smarttrack_user -d smarttrack_db --clean --if-exists ~/smarttrack_backup_YYYYMMDD_HHMM.dump
```

### What the migration changes

| Table | Change | Why |
|---|---|---|
| `semesters` | `is_current`, `closed_at` columns, unique index on the current semester | One current semester; several semesters can be open (e.g. a reopened past term) |
| `academic_groups` | `deleted_at` | Groups are soft-deleted so history keeps valid references |
| `course_offerings` | `status` (`active`/`archived`), `archived_at` | Archive a course instead of deleting it |
| `teacher_assignments_history` | `reason` | Why a teacher was replaced |
| `assessments` | `status`, `scale`, `reviewed_by`, `reviewed_at`, `review_note`, `updated_at` | Former approval workflow (V2). Since V4 these approval columns are kept for history only and are not read |
| `assessments` (V4) | `category`, `description`, `weight`, `updated_by`; table `assessment_revisions` | Weighted grading; see [`docs/archive/SMARTTRACK_FINAL_REFINEMENT.md`](docs/archive/SMARTTRACK_FINAL_REFINEMENT.md) |
| `grades` | `updated_by` | Who last changed the grade |
| `audit` | `details` | Readable context (e.g. `Fall 2026: closed → active`) |

Foreign keys: grades → assessments → course offerings → subjects/semesters use the default
`NO ACTION`, so PostgreSQL refuses any delete that would orphan grades. The app never hard-deletes
subjects, semesters, groups, courses, assessments or grades.

## Workflow

1. **Admin → Semesters**: create `Fall 2026` with "Open now" ticked (or Open it later).
2. **Admin → Courses**: create subject `MATH101 — Mathematics`.
3. **Admin → Groups**: create `SE-2401`; add students one by one, import CSV/XLSX (emails in column A), or approve join requests.
4. **Admin → Teachers**: approve a pending teacher (or use the US1–9 email code flow).
5. **Admin → Courses → Assign subject to group**: pick Subject, Semester, Group, Teacher → **Assign Course**.
6. **Teacher → My Courses → course**: tab **Pre-Final** → **Create assessment** (name, description, max score, weight; the weights add up to 60 %); tab **Final Exam** → **Create Final Exam** (fixed 40 %).
7. No approval step: the assessment can be graded immediately.
8. **Teacher**: **Enter grades**, type scores, **Save grades**; use **Edit grade** to correct one (optional reason; every change is kept in history).
9. **Student → Courses**: sees group, current semester, courses, teachers, assessments and own grades.
10. **Parent → Courses**: sees each linked child's courses and grades, read-only.

Rules enforced on the server:
- Only the teacher currently assigned to a course can create assessments or enter/edit grades.
- Grades need an open semester (no assessment approval). Closed semesters, archived courses or subjects, and deleted groups are read-only.
- Scores are numbers from 0 to the assessment maximum, with up to two decimals.
- New grades can only be entered for students currently on the roster, and duplicate grades are rejected.
- Edits use version numbers, so an edit based on an outdated page is rejected instead of silently overwriting.

## US13–US21 (attendance, analytics, reports)

The stories are documented in the [user story guides](#user-story-guides). Older implementation notes and QA results are archived in
[`docs/archive/US13-21_IMPLEMENTATION.md`](docs/archive/US13-21_IMPLEMENTATION.md) and [`docs/archive/US13-21_QA_REPORT.md`](docs/archive/US13-21_QA_REPORT.md).

After updating the code, install the two new report libraries and apply the additive migration once (back up first):

```bash
/usr/bin/python3 -m pip install --user -r requirements.txt
```
```bash
source start-env.sh
```
```bash
/usr/bin/python3 app.py init-db
```

## University calendar, credits and individual enrollment

Migration `migrations/006_calendar_credits_enrollment.sql` (run through `app.py init-db`, additive and repeatable):

- **Semesters** get a term (Autumn / Spring / Other), teaching weeks counted from the start date and a separate final
  exam period. A new Autumn semester defaults to 1 September and 15 teaching weeks; **Semesters → Edit** sets the
  actual dates. Semesters created earlier show "Calendar not set" until an admin fills them in; nothing is invented.
  Dates that would exclude already recorded lessons are refused.
- **Subjects** get academic credits and planned contact hours as two separate, optional values (credits are not class
  hours). Existing subjects show "Not set" and a banner lists them until an admin edits them.
- **Individual enrollment**: on a course's **Students** tab an admin can enroll a student from another group into that
  section. The student keeps their academic group and other courses; for that subject they leave their own group's
  section. One active enrollment per student, subject and semester (also enforced by a unique index); saving twice is
  harmless. **Withdraw** ends it and keeps grades and attendance as history. The same roster rule
  (`performance.enrolled_sql`) feeds the gradebook, attendance sheet, student, parent, dashboard and report views.

## Interface

See [`docs/archive/REDESIGN_UI.md`](docs/archive/REDESIGN_UI.md) for the redesigned interface (sidebar per role, tabs, dialogs).
Admins land on **Overview**; teachers, students and parents land on their own **Overview** at `/dashboard`.

## Tests

Fast tests (no database needed):

```bash
/usr/bin/python3 -m pytest -q
```

Full database-backed tests need a **separate, disposable** database whose name contains `test`.
The suite refuses to run against any other name, and it never reads the `DATABASE_URL` from `.env`.
It deletes and recreates every table in that test database.

```bash
psql postgres -c "CREATE DATABASE smarttrack_test OWNER smarttrack_user"
```

```bash
SMARTTRACK_TEST_DATABASE_URL="postgresql://smarttrack_user:YOUR_PASSWORD@localhost:5432/smarttrack_test" /usr/bin/python3 -m pytest -q
```

## First-time installation (new machine)

```bash
brew install postgresql@17
```

```bash
brew services start postgresql@17
```

```bash
psql postgres -c "CREATE USER smarttrack_user WITH PASSWORD 'CHOOSE_A_STRONG_PASSWORD'" -c "CREATE DATABASE smarttrack_db OWNER smarttrack_user"
```

Copy `.env.example` to `.env` and fill in `DATABASE_URL` (URL-encode special characters in the password). Then:

```bash
/usr/bin/python3 -m pip install -r requirements.txt
```

```bash
source start-env.sh
```

```bash
/usr/bin/python3 app.py init-db
```

```bash
/usr/bin/python3 app.py create-admin
```

Run `create-admin` only once.

### Email

Every login needs an emailed code, so **an email transport must be configured to sign in**. `EMAIL_PROVIDER` picks it; if it is unset, the first configured one in this order is used:

| Transport | Use | Variables |
|---|---|---|
| `brevo` (HTTPS) | Hosts that block SMTP ports, such as Render Free. Works with one verified sender address, no domain needed | `BREVO_API_KEY`, `EMAIL_FROM`, optional `EMAIL_FROM_NAME` |
| `resend` (HTTPS) | Same, if you own a domain verified in Resend | `RESEND_API_KEY`, `EMAIL_FROM`, optional `EMAIL_FROM_NAME` |
| `smtp` | Local use (e.g. Gmail with an App Password) | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` |
| `console` | Local testing only (`DEVELOPMENT_EMAIL=1`): registration and reset codes are printed; login codes never are | — |

`ADMIN_EMAIL` receives teacher approval requests with any transport. Failed deliveries are logged with the reason only (for example "Email API answered HTTP 401"), never with the code. Never commit `.env` or API keys.

#### Render Free: send email over HTTPS with Brevo

Render Free blocks outbound SMTP (ports 25, 465 and 587), so use the HTTPS API (port 443).

1. Create a free Brevo account and complete the account profile (Brevo may review a new account before it can send).
2. Add the sender: **Settings → Senders, domains & dedicated IPs → Senders → Add a sender**. Enter the name "SmartTrack" and the address that should appear as the sender, then confirm it with the code or link Brevo emails to that address.
3. Create the key: **Settings → SMTP & API → API keys → Generate a new API key** (name it e.g. "smarttrack-render"). Copy it once; Brevo does not show it again.
4. In **Render → your service → Environment**, add:

   | Key | Value |
   |---|---|
   | `EMAIL_PROVIDER` | `brevo` |
   | `BREVO_API_KEY` | the key from step 3 |
   | `EMAIL_FROM` | the verified sender address from step 2 |
   | `EMAIL_FROM_NAME` | `SmartTrack` |
   | `ADMIN_EMAIL` | the address that receives teacher approval codes |

   Remove `DEVELOPMENT_EMAIL` there (or leave it unset). The SMTP variables can stay or be removed; with `EMAIL_PROVIDER=brevo` they are not used.
5. Save. Render applies the variables on the next deploy.

A free mailbox (Gmail, Outlook…) as the sender works but can land in spam, because the message is sent by Brevo's servers on that mailbox's behalf. A domain you own, authenticated in Brevo (**Senders, domains & dedicated IPs → Domains**), delivers best.

## Security

Security: PBKDF2-SHA256 passwords, CSRF tokens on every form, server-side role checks, hashed one-use
codes, session invalidation on password change. This is a local MVP; for public deployment use HTTPS
(`COOKIE_SECURE=1`), a persistent `SESSION_SECRET`, backups and a security review.

## Optional AI study assistant

Set `OPENAI_API_KEY` in the server environment and restart SmartTrack to show the
assistant on the student dashboard. For local development, put the key only in the Git-ignored
`.env` file (or the server's secret settings) and load it before launching the server.
`.env.example` must keep `OPENAI_API_KEY=` empty. Set `SMARTTRACK_AI_MODEL`
to override the default `gpt-4.1-mini`. The server needs HTTPS access to
`api.openai.com`; in Codex Cloud, add this destination in environment settings if
outbound access is restricted.

On request, SmartTrack sends grade and attendance summaries for the selected
semester to OpenAI. The request uses temporary course numbers and excludes
names, email addresses, course titles and database IDs. Those numbers are mapped
back to course titles in the dashboard. Advice is available in Russian and
English. After a successful answer the student waits one minute before the next request; if OpenAI
fails or times out, the student can try again immediately. A second request sent while the first one is still
running is refused ("still running") instead of calling OpenAI twice.

The button uses POST → 303 → GET: the answer is stored on the server for that student and the selected semester
(table `student_coach_requests`, migration V5) and shown on the dashboard, so reloading the page (F5) never calls
OpenAI again. Neither the answer nor student data is put into the URL or the cookie.

## Windows (VS Code + PowerShell)

These steps are for Windows 10/11 with VS Code and PowerShell. They were written and checked against the code on
Linux (Python 3.12, PostgreSQL 16); they have **not** yet been run on a real Windows machine.
Run every command in the **VS Code terminal (PowerShell)**, one block at a time.

### 1. Find the project root after unpacking the ZIP

Right-click the ZIP → **Extract All…**. The project root is the folder that contains **both** `app.py` and
`requirements.txt`. GitHub ZIPs add one extra folder level (for example `SmartTrack-US-12-15-main`).
To find it, open PowerShell in the folder you extracted to and run:

```powershell
Get-ChildItem -Recurse -Filter app.py | Select-Object -ExpandProperty DirectoryName
```

Go to the folder that command printed (replace the example path) and check both files are there:

```powershell
Set-Location "C:\Users\you\Downloads\SmartTrack-US-12-15-main"
```

```powershell
Test-Path .\app.py, .\requirements.txt
```

Both lines must say `True`. In VS Code use **File → Open Folder…** on this folder, then **Terminal → New Terminal**.

### 2. Python 3.12 and the virtual environment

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

### 3. PostgreSQL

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

### 4. Connection settings with `$env:`

Variables set with `$env:` last only for the current terminal. Set them again in every new terminal (or use the
`.env` option below). URL-encode special characters in the password (`@` → `%40`, `#` → `%23`, `:` → `%3A`).

```powershell
$env:DATABASE_URL = "postgresql://smarttrack_user:CHOOSE_A_STRONG_PASSWORD@localhost:5432/smarttrack_db"
```

```powershell
$env:DEVELOPMENT_EMAIL = "1"
```

`DEVELOPMENT_EMAIL=1` prints registration and reset codes in the terminal when no email transport is configured. Login codes are deliberately not printed; configure SMTP or Brevo/Resend (see Email above), or use the automated tests (email mocked).

**Optional — keep the settings in `.env`** (Git-ignored): copy the template once, edit `.env` in VS Code, then load
it in each new terminal. `start-env.sh` is for macOS/zsh only; this line does the same in PowerShell:

```powershell
Copy-Item .env.example .env
```

```powershell
Get-Content .env | Where-Object { $_ -match '^\s*[A-Za-z_][A-Za-z0-9_]*=' } | ForEach-Object { $name, $value = $_ -split '=', 2; Set-Item -Path "Env:$($name.Trim())" -Value $value.Trim() }
```

### 5. Create the tables and the first administrator

`init-db` is additive and safe to run again:

```powershell
python app.py init-db
```

Create the single main administrator (asks for the email and a password of 8+ characters):

```powershell
python app.py create-admin
```

### 6. Start SmartTrack

```powershell
python -m uvicorn app:app --reload
```

Open http://127.0.0.1:8000 (use `127.0.0.1`, not `localhost`). Stop the server with **Ctrl+C**.

### 7. Run the tests with the separate `smarttrack_test` database

The tests delete and recreate every table in this database and refuse any database whose name does not contain
`test`. They never use `DATABASE_URL`.

```powershell
$env:SMARTTRACK_TEST_DATABASE_URL = "postgresql://smarttrack_user:CHOOSE_A_STRONG_PASSWORD@localhost:5432/smarttrack_test"
```

```powershell
python -m pytest -q
```

Without `SMARTTRACK_TEST_DATABASE_URL`, only the tests that do not need a database run (the others are skipped).

### 8. Optional: enable the AI study assistant

Create a **new** key in OpenAI Platform (never reuse the key that was published in this repository), set it in the
terminal before starting the server — or put it in `.env` — and restart Uvicorn:

```powershell
$env:OPENAI_API_KEY = "PASTE_YOUR_NEW_KEY_HERE"
```

```powershell
$env:SMARTTRACK_AI_MODEL = "gpt-4.1-mini"
```

To turn the assistant off again in this terminal:

```powershell
Remove-Item Env:OPENAI_API_KEY
```

## Demo mode (separate demo deployment only)

Off by default. Every login on the main site keeps the emailed code.

For a defense demo, run a **separate deployment with its own database** and set:

| Variable | Value |
|---|---|
| `DEMO_MODE` | `1` (any other value, or unset, means off) |
| `DEMO_LOGIN_EMAILS` | the emails of the three existing demo accounts (one student, one teacher, one parent), comma separated |

- Only those accounts sign in with their password alone; every other account, including every admin, still gets the emailed code. Admin emails are ignored even if listed, and a list of more than three emails disables demo sign-in entirely.
- The password check, the 5-attempt lock and the blocked / unverified / unapproved-teacher checks still run first.
- Nothing else changes: groups, grades, attendance, parent links and permissions are the same as without demo mode.
- Never put account passwords in the repository, documentation or logs. Never set `DEMO_MODE` on the main site.
- Tests: `tests/test_demo_login.py`.

## Stage 4: letter grades and GPA

Course grade = Pre-Final 60 % + Final Exam 40 % (unchanged). The final percentage maps to a letter and grade points:

| Percentage | Letter | Points | | Percentage | Letter | Points |
|---|---|---|---|---|---|---|
| 95–100 | A | 4.00 | | 65–69 | C | 2.00 |
| 90–94 | A- | 3.67 | | 60–64 | C- | 1.67 |
| 85–89 | B+ | 3.33 | | 55–59 | D+ | 1.33 |
| 80–84 | B | 3.00 | | 50–54 | D | 1.00 |
| 75–79 | B- | 2.67 | | 25–49 | FX | 0.00 |
| 70–74 | C+ | 2.33 | | 0–24 | F | 0.00 |

- Pass is 50 % or more. FX and F are different failing letters, both worth 0.00 points. A percentage between two bands takes the lower band (94.9 is A-). FX counts as F when the Pre-Final part is below 16 of its 60 points.
- **GPA = sum(grade points × course credits) ÷ sum(course credits)**, rounded to two decimals only for display.
- **Semester GPA** covers the selected semester; **Cumulative GPA** covers every semester. Only finalized courses count: a final grade exists, or the outcome is Retake required. Unfinished courses are excluded; with no eligible course the value is "—".
- A failed course stays in the GPA with 0.00 points. **Retake required** (more than 30 % absence) counts as F; the numeric grade stays visible. When a subject is taken again, only the most recent finalized attempt counts; earlier attempts are shown as replaced.
- Credits come from the subject (admin-editable, Stage 1). Closed semesters keep the credits they had when they were closed (`credits_frozen`, migration `009_gpa_credits.sql`, additive). Subjects without credits are never guessed: the affected GPA shows **Incomplete** and names the subjects.
- Students see their own GPA on the Dashboard and on Grades (per-course percentage, letter, points, credits and whether it counts). Parents, teachers and admins do not get a GPA view.
- Code: `gpa.py`; tests: `tests/test_gpa.py`.

## Stage 2: timetable, scheduled classes and attendance entry

- **Timetable (admin):** Schedule → a course. Weekly slots (weekday, time, room, type, week range, all/odd/even weeks) generate dated classes for every teaching week. Saving the same slot twice never duplicates classes; editing a slot updates its classes in place.
- **Conflicts:** teacher, room and shared-student clashes are checked on dated classes (including individual enrollments and withdrawal back to the home-group section, teacher replacement and restoring a cancelled class). A refused change lists the overlapping classes.
- **Cancel / reschedule:** a moved class keeps its attendance sheet. Classes with attendance, or moved by an admin, are left as recorded when the weekly slot changes.
- **Schedules:** Today (first) and Week on the student and teacher dashboards. The **Schedule** page (students, teachers, parents for their linked child, admins under Schedule) has a **Semester** dropdown (current semester by default) and shows that semester's regular timetable by weekday, each recurring class once with subject, time, room and type. Cancelled and moved classes are listed under "Changes to the timetable" with their actual dates; teachers open any dated class from its "Dated classes" list to record attendance. EN/RU labels.
- **Attendance:** taken from the scheduled class by the assigned teacher only. Students stay unmarked until saved, future classes cannot be marked, corrections are kept in the revision history. Courses with a timetable no longer accept date-based attendance (older lessons stay readable and correctable).
- Migration `007_schedule_sessions.sql` is additive and idempotent (`python app.py init-db`).
- Absence percentages and Retake are Stage 3.

## Stage 3: absence, Retake and course outcomes

- **Absence** = unexcused missed scheduled minutes ÷ total scheduled minutes × 100, per student, course and semester (`absence.py`). Cancelled classes are excluded, a moved class counts once, Excused/Present/unmarked and future classes add nothing. The denominator is the whole semester schedule, so classes of different lengths are weighted correctly. Shown everywhere as e.g. “Absence 20% · 6 of 30 contact hours”.
- **Schedule confirmation:** an admin confirms on the course timetable that the full semester schedule is ready (the page shows scheduled vs planned hours and requires “Confirm anyway” when they differ). Before that the figure is “Schedule incomplete”; with no classes it is “Schedule not set”. Neither triggers a retake. Attendance recorded before scheduling is never used for a retake.
- **Retake required** when absence is **more than 30%** (exact integer comparison; exactly 30% is allowed; 30 h → 9 h missed allowed, 10 h triggers). Recalculated on every attendance correction or schedule change while the semester is open, so it disappears when the ratio falls back to 30% or less. It replaces the old “attendance below 80%” warning.
- **Closing a semester** records one outcome per student and course (absence figures, numeric grade, outcome Retake / Passed / Failed / No final grade, credits). Reopening supersedes the recorded rows (kept as history) and they are recorded again on the next close; reopening is refused while a retake placement from that semester exists. Credits are earned only by a passed attempt without retake, once per subject.
- **Retakes (admin):** Retakes lists required retakes; the admin enrolls the student in an offering of the same subject in the next semester. The retake links the old attempt to the new enrollment (one row per recorded outcome, so no duplicates), starts with its own grades and attendance, and leaves the academic group and old grades untouched. With no next semester or offering it stays pending and says why.
- Migration `008_absence_retakes.sql` is additive and idempotent (`python app.py init-db`). Existing courses stay unconfirmed, so upgrading creates no retakes from historical data.
