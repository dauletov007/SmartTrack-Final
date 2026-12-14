# SmartTrack

SmartTrack is a bilingual (English/Russian) web application for tracking student performance at a university.
Administrators set up semesters, subjects, groups, courses and timetables; teachers record grades and attendance;
students follow their grades, absence, timetable and GPA; parents see the same information for their linked child.
It covers the 21 user stories US01–US21 of the product backlog.

Built with FastAPI, Jinja2 templates and PostgreSQL (psycopg 3). PDF and Excel reports use ReportLab and openpyxl.

## Open the live site

**https://smarttrack-final.onrender.com**

- The site runs on Render's free plan. After a quiet period the first page can take up to a minute to load.
- Every sign-in needs the account's password and then a 6-digit code sent to the account's email address (see [Sign-in](#sign-in-and-accounts)).
- Accounts are not published here. Ask the project team for a test account, or register as a Student, Teacher or Parent
  (teachers wait for an administrator's approval; parents need an invitation code from a student).
- The live site is updated by hand from the `main` branch, so it can lag behind the latest pull request. See [Deployment](#deployment-render).

## What each role can do

| Role | Sidebar | Main tasks |
|---|---|---|
| Admin | Overview · Courses · Groups · Semesters · Schedule · Retakes · Teachers · Assessments · Reports · Users · Activity log | Academic structure, timetables, semester open/close, retake monitoring, user and role management, reports |
| Teacher | Overview · My Courses · Schedule · Reports · Class Comparison · Profile | Assessments and grades for assigned courses, attendance for scheduled classes, reports, group comparison |
| Student | Overview · My Courses · Schedule · Grades · Attendance · My Group · Profile | Own grades, GPA, absence, timetable, parent invitations |
| Parent | Overview · Child Performance · Schedule · Profile | Read-only view of each linked child |

Permissions are checked on the server for every page and form, not only hidden in the menu.

## User story guides

Each guide gives, for every story, the purpose, role, final behavior, click-by-click steps with the real menu labels,
and the automated tests that cover it. Steps were checked in a browser against the revision named in the guide;
anything not checked is marked **Not performed**.

| Stories | Guide | Titles |
|---|---|---|
| US01–US03 | [docs/user-stories/US01-03.md](docs/user-stories/US01-03.md) | Learn about the platform · Create an account · Log in |
| US04–US06 | [docs/user-stories/US04-06.md](docs/user-stories/US04-06.md) | Choose user role · Student profile · Teacher profile |
| US07–US09 | [docs/user-stories/US07-09.md](docs/user-stories/US07-09.md) | Link parent to student · Edit profile · Role-based access control |
| US10–US12 | [docs/user-stories/US10-12.md](docs/user-stories/US10-12.md) | Course management and timetable · Enter grades · Edit grades |
| US13–US15 | [docs/user-stories/US13-15.md](docs/user-stories/US13-15.md) | Record attendance · View grades and GPA · View attendance |
| US16–US18 | [docs/user-stories/US16-18.md](docs/user-stories/US16-18.md) | Performance dashboard · Low performance alert · Absence alert and Retake |
| US19–US21 | [docs/user-stories/US19-21.md](docs/user-stories/US19-21.md) | View child's performance · Performance report · Compare class performance |

## Key rules (final behavior)

### Sign-in and accounts

- **Registration:** Student, Teacher or Parent; password of 8+ characters; a 6-digit code (10 minutes) confirms the email address.
  Teachers then wait for administrator approval. Parents register with a one-time invitation code created by a student (valid 7 days).
  Administrators are created only from the command line.
- **Every new sign-in has two steps:** email and password, then a 6-digit login code emailed to the account address.
  The code is valid for 5 minutes and works once; a new code replaces the old one (**Resend code**, at most once a minute and
  5 codes an hour). Five wrong passwords lock the email for 15 minutes; five wrong codes lock code entry for 15 minutes.
  Codes are never written to logs.
- **Demo login (separate demo deployment only):** with `DEMO_MODE=1`, up to three allowlisted Student/Teacher/Parent accounts sign
  in with the password alone. Every other account, including every admin, still needs the code. See [Demo mode](#demo-mode-separate-demo-deployment-only).

### Semesters, timetable and the Schedule page

- A semester has a term, a start date and a number of teaching weeks. One semester is *current*; closed semesters are read-only.
- Admins build a weekly timetable per course (**Schedule** → course → **Add class slot**: weekday, time, room, class type, week range,
  every/odd/even weeks). Slots generate dated classes. Teacher, room and student clashes are refused with a list of the overlapping classes.
  Admins can cancel a dated class (with a reason) or move it to another date, time or room.
- The **Schedule** page has a **Semester** dropdown (current semester selected by default) and shows that semester's weekly timetable
  grouped by weekday. Each recurring class appears once with subject, time, room and class type; teachers and admins also see the group,
  students, parents and admins the teacher. Odd/even week patterns are kept in the admin editor, not on this page. Cancelled and moved classes are listed under **Changes to the timetable** with their actual dates.
  Students see their enrolled courses, teachers their assigned classes, parents their linked child (with a child picker when they have several),
  admins every course plus their scheduling controls.

### Attendance, absence and Retake

- The assigned teacher records **Present / Absent / Excused** for a dated class: **Schedule** → class → **Dated classes** → **Attendance**.
  Future classes cannot be marked; unmarked students stay unmarked; every correction is kept in a history.
- **Absence** = unexcused missed scheduled minutes ÷ all scheduled minutes of the semester × 100 (cancelled classes excluded).
  It is calculated only after an admin confirms the course schedule; before that the course shows "Schedule incomplete"
  (or "Schedule not set" with no classes).
- While the semester is open, absence **above 30%** shows **At risk of retake** (exactly 30% is allowed).
- **Retake required** is recorded when the semester closes, if absence is **above 30%**, the **final** course grade is **below 50%**,
  or both (exactly 30% and exactly 50% pass; a missing or provisional grade never counts as a fail). The whole subject is repeated
  and that attempt earns no credits. **Retakes** is a read-only list with filters; the admin enrolls the student in a later offering
  of the subject through **Courses → course → Students → Enroll student**, and the retake changes from **Pending** to **Enrolled**
  automatically (withdrawing turns it back to Pending). See [docs/retakes.md](docs/retakes.md).

### Grades and GPA

- Course grade = Pre-Final assessments (weights add up to 60%) + one Final Exam (40%). Pass at 50% or more. Until every assessment
  is graded the percentage is provisional and ungraded work never counts as zero. A course below 60% shows a low performance warning.
- Teachers correct a saved grade with **Edit grade** and a reason; the grade history keeps every version. Closed semesters block edits.
- Letters and grade points:

| Percentage | Letter | Points | | Percentage | Letter | Points |
|---|---|---|---|---|---|---|
| 95–100 | A | 4.00 | | 65–69 | C | 2.00 |
| 90–94 | A- | 3.67 | | 60–64 | C- | 1.67 |
| 85–89 | B+ | 3.33 | | 55–59 | D+ | 1.33 |
| 80–84 | B | 3.00 | | 50–54 | D | 1.00 |
| 75–79 | B- | 2.67 | | 25–49 | FX | 0.00 |
| 70–74 | C+ | 2.33 | | 0–24 | F | 0.00 |

- FX and F are both failing (0.00). A percentage between two bands takes the lower band (94.9% is A-). FX counts as F when the Pre-Final part is below 16 of its 60 points.
- **GPA = sum(grade points × credits) ÷ sum(credits)**, shown with two decimals. **Semester GPA** covers the selected semester, **Cumulative GPA** all semesters.
  Only finalized courses count (final grade recorded, or Retake required). **Retake required counts as F (0.00)** even with a passing grade.
  For a repeated subject only the latest finalized attempt counts. Missing credits make the GPA show **Incomplete** instead of a guessed value.
- Students see their own GPA on **Overview** and **Grades**. Teachers, parents and admins do not get a GPA view.

### Reports and comparison

- **Reports** (teachers for their own groups, admins for all): a group or individual student report as PDF or Excel, with grades,
  letters, Pass/Fail and absence. Students and parents cannot open Reports.
- **Class Comparison** (teachers): two or more of their groups side by side (average grade, absence, retakes, two charts).

## Run locally (macOS or Linux)

Requirements: Python 3.9 or newer, PostgreSQL (tested with version 16), and an email transport: without one nobody can receive a login code, so nobody can sign in.

1. Create the database user and databases (replace the password):

   ```bash
   psql postgres -c "CREATE USER smarttrack_user WITH PASSWORD 'CHOOSE_A_STRONG_PASSWORD'" -c "CREATE DATABASE smarttrack_db OWNER smarttrack_user" -c "CREATE DATABASE smarttrack_test OWNER smarttrack_user"
   ```

2. Install the dependencies:

   ```bash
   python3 -m pip install -r requirements.txt
   ```

3. Copy `.env.example` to `.env` and fill in `DATABASE_URL` (URL-encode special characters in the password), a long random
   `SESSION_SECRET`, and one email transport (see [Email](#email)). `.env` is ignored by Git; never commit it. Load it:

   ```bash
   set -a; source .env; set +a
   ```

4. Create the tables (safe to run again; migrations only add) and the first administrator (asks for an email and password):

   ```bash
   python3 app.py init-db
   ```

   ```bash
   python3 app.py create-admin
   ```

5. Start the server and open http://127.0.0.1:8000:

   ```bash
   python3 -m uvicorn app:app --reload
   ```

Windows: see [docs/windows.md](docs/windows.md).

## Run the tests

The database tests need a **separate, disposable** PostgreSQL database whose name contains `test`. They delete and recreate
every table in it, refuse any other database name and never read `DATABASE_URL`. Email is mocked; no message is sent.

```bash
SMARTTRACK_TEST_DATABASE_URL="postgresql://smarttrack_user:YOUR_PASSWORD@localhost:5432/smarttrack_test" python3 -m pytest -q
```

Without `SMARTTRACK_TEST_DATABASE_URL` only the tests that need no database run; the others are reported as skipped.

## Email

Every login needs an emailed code, so **an email transport must be configured to sign in**. `EMAIL_PROVIDER` picks it; if it is unset, the first configured one in this order is used:

| Transport | Use | Variables |
|---|---|---|
| `brevo` (HTTPS) | Hosts that block SMTP ports, such as Render Free. Works with one verified sender address, no domain needed | `BREVO_API_KEY`, `EMAIL_FROM`, optional `EMAIL_FROM_NAME` |
| `resend` (HTTPS) | Same, if you own a domain verified in Resend | `RESEND_API_KEY`, `EMAIL_FROM`, optional `EMAIL_FROM_NAME` |
| `smtp` | Local use (e.g. Gmail with an App Password) | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` |
| `console` | Local testing only (`DEVELOPMENT_EMAIL=1`): registration and reset codes are printed; login codes never are | — |

`ADMIN_EMAIL` receives teacher approval requests with any transport. Failed deliveries are logged with the reason only (for example "Email API answered HTTP 401"), never with the code. Never commit `.env` or API keys.

### Render Free: send email over HTTPS with Brevo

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

## Demo mode (separate demo deployment only)

Off by default. Every login on the main site keeps the emailed code.

For a demo, run a **separate deployment with its own database** and set:

| Variable | Value |
|---|---|
| `DEMO_MODE` | `1` (any other value, or unset, means off) |
| `DEMO_LOGIN_EMAILS` | the emails of up to four existing demo accounts, comma separated |
| `DEMO_ACCESS_EXPIRES` | when password-only access ends, with its UTC offset, e.g. `2026-12-14T23:59:59+05:00` |

- Only those accounts sign in with their password alone; every other account still gets the emailed code. A list of more
  than four emails, or an unreadable expiry, disables demo sign-in entirely.
- At `DEMO_ACCESS_EXPIRES` password-only sign-in stops and sessions opened that way are signed out on their next request.
- An administrator in the list gets password-only access only on a `.example` address, with `DEMO_ACCESS_EXPIRES` set, on a
  demo database built by `demo_data.py` (it carries a marker table the main database never has). The real Main Admin
  therefore always needs the code.
- The password check, the 5-attempt lock and the blocked / unverified / unapproved-teacher checks still run first.
- The server logs a warning at start-up while demo mode is on. Never set `DEMO_MODE` on the main site, and never put account passwords
  in the repository, documentation or logs.

For the Final Exam Commission (four accounts including a Demo Administrator, fictional data, automatic expiry), follow
[docs/commission-demo.md](docs/commission-demo.md).

## Deployment (Render)

- Service: Python web service from this repository, branch `main`, **Auto-Deploy off** (deploy by hand with **Manual Deploy**).
- Start command (example): `python app.py init-db && uvicorn app:app --host 0.0.0.0 --port $PORT`. `init-db` only adds missing tables and columns.
- Environment: `DATABASE_URL`, `SESSION_SECRET`, `COOKIE_SECURE=1`, the email variables from [Email](#email), `ADMIN_EMAIL`.
  Leave `DEVELOPMENT_EMAIL` and `DEMO_MODE` unset on the main site.
- After a deploy, compare the commit of the deploy in the Render dashboard with the commit you meant to release, then sign in once
  to confirm that a login code arrives in a real inbox.

## Security

PBKDF2-SHA256 password hashes, CSRF tokens on every form, server-side role and ownership checks, hashed single-use codes,
session invalidation on password change, `COOKIE_SECURE=1` behind HTTPS.

Commit `ce53efd` once published an OpenAI API key in `.env.example`. The file is clean again, but the key stays in the Git history,
so that key must be revoked in the OpenAI dashboard and never reused. Keep all keys in `.env` or the host's secret settings.

## AI Assistant

Every role (student, teacher, parent, administrator) has an **AI Assistant** page in the sidebar, above Profile. It answers
questions about SmartTrack only: where things are, how to do something (numbered steps with a link to the page), and the
user's own authorised data (grades, GPA, attendance, retake risk; a teacher's own courses; a parent's linked children;
administrator statistics). It refuses homework, exam and general-knowledge questions, and it never changes anything.
It answers in the language of the question (English, Russian or Kazakh).

Without a Gemini key, or for any real account, answers come from SmartTrack itself: a built-in, role-aware help library and
summaries of the user's own data. Nothing leaves the server.

Gemini (free tier, model `gemini-3.5-flash-lite`; `SMARTTRACK_AI_MODEL` can name another model) is used **only on a demo
deployment with fictional data**, because free-tier content may be used to improve Google products: set `GEMINI_API_KEY`
(a key from Google AI Studio on a project without billing) and `DEMO_MODE=1`. It then answers the accounts in
`DEMO_LOGIN_EMAILS`, plus up to 10 more in `ASSISTANT_DEMO_EMAILS` (any role, e.g. a demo administrator). Course names and
people's names are replaced by placeholders before sending; links in answers come only from a server-side list of real pages.
If Gemini fails or a limit is reached, the built-in answers take over. Limits per user: `ASSISTANT_AI_PER_MINUTE` (default 6)
and `ASSISTANT_AI_PER_DAY` (default 200).

Conversations are temporary: kept in server memory for 30 minutes at most, separately for each user, child and semester, and
cleared by **New Chat** or signing out. Questions and answers are not written to the database, logs or cookies.

## Upgrading an existing database

Back up first, then run `python3 app.py init-db` once. Every migration in [`migrations/`](migrations/) is additive and repeatable:
it adds tables, columns and indexes and never drops data. If the code is newer than the database, the server prints
`database schema is out of date` at start-up.

```bash
pg_dump -h localhost -U smarttrack_user -d smarttrack_db -F c -f smarttrack_backup.dump
```

## Interface language

The EN/RU switch changes only interface text: menus, labels, messages, statuses, dates and report headings. Stored data (names, course and group codes, semester names, assessment titles, comments, letter grades) is shown exactly as entered. Write new interface text in English inside `_('…')` (templates and Python), then add the Russian text to `locales/ru.json`; a missing entry falls back to English, and `tests/test_i18n.py` reports it. Counted text uses `_n('{n} student', '{n} students', n)` with three Russian forms in `ru.json`.

## Project layout

| Path | Contents |
|---|---|
| `app.py` | App setup, accounts, sign-in and email codes, profiles, admin user management, CLI (`init-db`, `create-admin`) |
| `academic.py` | Semesters, subjects, groups, courses, assessments, grades, migrations |
| `schedule.py` | Timetable, dated classes, conflict checks, Schedule pages, attendance entry |
| `absence.py` | Absence percentage, Retake rule, semester outcomes and retake placement |
| `performance.py`, `gpa.py` | Course grades, letters, GPA |
| `insights.py`, `charts.py`, `reports.py` | Dashboards, alerts, charts, PDF/Excel reports, class comparison |
| `i18n.py`, `locales/` | English/Russian interface text: `_()`, `_n()` (plurals), `_c()` (context), dates; `locales/ru.json` holds the Russian text |
| `tools/i18n_extract.py` | Lists every translatable message; `tests/test_i18n.py` fails if one has no Russian text |
| `templates/`, `static/` | Pages and styles |
| `tests/` | Automated tests (pytest) |
| `docs/user-stories/` | The seven user story guides |
| `docs/archive/` | Earlier change logs, QA reports and the former technical handoff (historical) |
