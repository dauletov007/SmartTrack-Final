# Exam-commission demo: setup guide

This sets up a **separate demo copy of SmartTrack** for the Final Exam Commission. It has fictional data and four
accounts that sign in with a password only until **14 December 2026, 23:59:59 (Asia/Almaty, UTC+5)**. The main site,
its database, its Main Admin and its login codes stay exactly as they are.

## How it is isolated

| | Main site (unchanged) | Commission demo |
|---|---|---|
| Web service | existing Render service | a **second** web service from the same repository |
| Database | existing database | a **new, empty** PostgreSQL database |
| Data | real | fictional, created by `demo_data.py` (nothing is copied from the main database) |
| Sign-in | password + emailed code for everyone | password only for the four listed accounts, until the expiry; everyone else still needs the code |
| `SESSION_SECRET` | its own | a **different** random value |

Safety rules built into the code:

- **Demo administrator:** password-only sign-in for an administrator needs all of the following:
  - the address is on the reserved `.example` domain;
  - `DEMO_ACCESS_EXPIRES` is set and still in the future;
  - the database contains the `demo_environment` marker table, which only `demo_data.py` creates.

  The main database has no marker and the real Main Admin has no `.example` address, so the Main Admin can never sign in
  without the code, even if demo mode were switched on by mistake.
- **Fresh databases only:** `demo_data.py` refuses any database that already has users and no marker. It cannot change
  the main database.
- **Expiry:** at the expiry time password-only sign-in stops. Open demo sessions are signed out on their next click, and
  from then on the emailed code is needed. Codes cannot be delivered to `.example` addresses, so the demo accounts are
  effectively closed.
- **Unchanged protections:** CSRF tokens, password hashing, role checks, the 5-attempt lock and session validation work
  exactly as on the main site.

## The four accounts

| Role | Email | Name |
|---|---|---|
| Administrator | `admin@smarttrack-demo.example` | Demo Administrator |
| Teacher | `teacher@smarttrack-demo.example` | Demo Teacher |
| Student | `student@smarttrack-demo.example` | Demo Student |
| Parent | `parent@smarttrack-demo.example` | Demo Parent |

All four use the one temporary password you choose (below). The data they share:
- The Demo Teacher teaches the Demo Student's group (Mathematics, with classes on Monday and Thursday).
- The Demo Parent is linked to the Demo Student (listed first) and to a sibling in another group.
- The Demo Administrator manages all of it.

What the demo data contains, all with fictional names on `@smarttrack-demo.example`:
- **People:** 5 teachers, 42 students in groups IS-2401 and CS-2401 (two of them without a group), 5 parents.
- **Courses:** 5 subjects.
- **Semesters:**
  - a closed Spring semester with final results, GPA history and retakes;
  - the current Autumn semester with weekly timetables, past classes marked, Pre-Final grades and the Final Exam still to grade;
  - a draft next semester.
- **Ready for testing:** one course has an unconfirmed schedule and one future class is cancelled. Today's and later
  classes are unmarked, so the commission can take attendance.

## 1. Create the database

Create a **new** PostgreSQL database for the demo. Never reuse the main one. Copy its connection URL; the guide calls it
the *demo database URL*.

**Hosting:** this needs one extra database and one extra web service.
- **Database:** Render's free plan allows only one free PostgreSQL database per workspace. If the main site already uses
  it, choose one of these:
  - a paid Render PostgreSQL (smallest plan);
  - a free PostgreSQL from another provider (any standard `postgresql://` URL works);
  - a second Render workspace.
- **Web service:** a second free web service is possible on Render's free plan. Free services sleep after inactivity, so
  the first page can take up to a minute to load.

Nothing in this guide changes the existing service or database.

## 2. Fill it with demo data (once, from your computer)

You need Python 3 and this repository. On Windows, see `docs/windows.md` for setting up Python.

```bash
pip install -r requirements.txt
```

Use the database's **external** connection URL. Choose a strong temporary password: at least 12 characters, with letters
and digits. Type it only into the terminal; don't save it in any file.

```bash
DATABASE_URL='<demo database URL>' DEMO_ACCOUNTS_PASSWORD='<temporary password>' python3 demo_data.py
```

On Windows PowerShell:

```powershell
$env:DATABASE_URL='<demo database URL>'; $env:DEMO_ACCOUNTS_PASSWORD='<temporary password>'; python demo_data.py
```

It takes about 1–2 minutes. It ends with `Done … Commission accounts: …`. The password is stored only as a hash.
To start over, run the same command with `--reset`. That works only on a database this script created.

## 3. Create the demo web service

Create a new Render web service from this repository and branch, with Auto-Deploy off. Use the same build and start
commands as the main site:

```bash
python app.py init-db && uvicorn app:app --host 0.0.0.0 --port $PORT
```

Set these environment variables, on the **demo service only**:

| Variable | Value |
|---|---|
| `DATABASE_URL` | the demo database's **internal** URL |
| `SESSION_SECRET` | a new random value (e.g. `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`), different from the main site |
| `COOKIE_SECURE` | `1` |
| `DEMO_MODE` | `1` |
| `DEMO_LOGIN_EMAILS` | `admin@smarttrack-demo.example,teacher@smarttrack-demo.example,student@smarttrack-demo.example,parent@smarttrack-demo.example` |
| `DEMO_ACCESS_EXPIRES` | `2026-12-14T23:59:59+05:00` |
| `GEMINI_API_KEY` | *optional*: a free-tier Google AI Studio key (project without billing). Without it the AI Assistant uses its built-in answers |

Do **not** set `DEMO_ACCOUNTS_PASSWORD` on the service; it is only for step 2. Email variables are optional: the four
accounts never need a code before the expiry. Without them, registering new accounts on the demo cannot send
verification emails.

Then deploy the service with **Manual Deploy**. The start-up log shows a `DEMO_MODE is on` warning; that is expected on
the demo service only.

## 4. Check before handing it over

1. Open the demo site. Sign in as each of the four accounts with the temporary password; each should open its Overview
   without asking for a code.
2. Sign in as the Demo Teacher. Go to **My Courses → Mathematics IS-2401 → Attendance**, choose a past class, click
   **Edit attendance**, change one mark, then **Save attendance → Confirm**. The Demo Student's **Attendance** page should
   show the change.
3. On the main site, sign in as the Main Admin. It must still ask for the emailed code.

## How the expiry works

- `DEMO_ACCESS_EXPIRES` is a date-time with its UTC offset. `+05:00` is Asia/Almaty, so `2026-12-14T23:59:59+05:00` is
  18:59:59 UTC.
- From that second:
  - the four accounts no longer get password-only sign-in;
  - every session opened that way is signed out on its next request;
  - signing in again asks for the emailed code, which a `.example` address cannot receive.
- If the value is missing, password-only sign-in for the demo admin is off. If the value is unreadable, it is off for all
  demo accounts.
- Nothing needs to be done at the expiry. Afterwards, you can suspend or delete the demo service and its database.
- To end access early, set `DEMO_MODE=0` (or remove it) and redeploy.

## Main site: nothing to change

Leave `DEMO_MODE`, `DEMO_LOGIN_EMAILS`, `DEMO_ACCESS_EXPIRES` and `DEMO_ACCOUNTS_PASSWORD` unset on the main service. Its
database has no marker table, so even a mistaken `DEMO_MODE=1` there could never give an administrator password-only
access.
