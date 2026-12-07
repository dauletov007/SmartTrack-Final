# SmartTrack — Technical handoff (US1–US21)

> **Update 2026-11-20 — final refinement done.** The "next development phase" in §9 has been implemented:
> assessment approval retired, weighted grading (Pre-Final 60 % / Final Exam 40 %, Pass ≥ 50 %, letters A…D, FX, F with GPA (Stage 4)),
> permanent assessment and user deletion, teacher sidebar reduced, `MIGRATION_V4`. Where this file disagrees with
> [`docs/archive/SMARTTRACK_FINAL_REFINEMENT.md`](docs/archive/SMARTTRACK_FINAL_REFINEMENT.md) (e.g. §4 grading formulas, §5 sidebar, §6 test counts — now 132), that file wins.

This file lets a new Claude Code session continue SmartTrack without the earlier conversation.
The source code and migration files are the source of truth; everything below was taken from them on 2026-11-20.

- **Project state:** git commit `d269ea4` ("Parent sidebar: remove redundant Attendance item"). The archive is `SmartTrack_US13-21.zip`.
- **Repository:** the owner has pushed the project to GitHub at `https://github.com/dauletov007/smarttrack` (private).
  Their pushed copy may still contain obsolete files from older versions (for example `templates/academic_setup.html`,
  `templates/academic_layout.html`, `templates/academic_nav.html` and several old README files). `unzip` never deletes files, so
  compare against this ZIP and remove leftovers with `git rm` if they are present.

---

## 1. Project overview

SmartTrack is a university student information and performance-monitoring web app. It covers:
- accounts and roles;
- academic structure (subjects, semesters, groups, courses);
- assessments and grades with approval and history;
- per-lesson attendance;
- dashboards, alerts, PDF/XLSX reports and class comparison.

It is bilingual EN/RU for the public and US1–US9 pages. Pages added from US10 onward are English only.

### User stories (all implemented)
| # | Story | Short description |
|---|---|---|
| US1 | Learn about the platform | Public landing page `/` |
| US2 | Create an account | Registration (Student / Teacher / Parent) with email verification code |
| US3 | Log in | Email + password, throttled (5 failed attempts → 15 min lock) |
| US4 | Choose user role | Role chosen at registration; Admin cannot self-register; teachers need admin approval |
| US5 | Student profile | University, faculty, major, year |
| US6 | Teacher profile | Department, position, teaching subjects |
| US7 | Link parent to student | Student creates one-time invite code (7 days); parent registers with it; either side can unlink |
| US8 | Edit profile | Name/fields, change email (code to new address), change password (logs out other sessions) |
| US9 | Role-based access control | Admin: block/unblock, approve/reject/revoke teachers, change role to student/parent; audit log |
| US10 | Course management | Subjects, semesters, groups, enrolment, CSV/XLSX import, join requests, course assignment Subject+Semester+Group+Teacher, teacher replacement, archive |
| US11 | Enter grades | Teacher creates Assignment/Exam → admin approves → teacher enters numeric scores |
| US12 | Edit grades | Edit with reason, optimistic locking, full revision history |
| US13 | Record attendance | Per lesson: Present / Absent / Excused; edit later; history |
| US14 | View grades | Student grade table, subject averages, letter, Pass/Fail, filters |
| US15 | View attendance | Student attendance table and %; filters |
| US16 | Performance dashboard | Student metrics, bar chart, line chart, semester selector |
| US17 | Low performance alert | Red warning when a subject average is < 60% |
| US18 | Attendance alert | Parent sees red warning when a child's subject attendance is < 80% |
| US19 | View child's performance | Parent child page with selector, filters, tabs |
| US20 | Performance report | Teacher/Admin: PDF or XLSX report for a student or group |
| US21 | Compare class performance | Teacher compares ≥2 of their groups (table + bar charts) |

The product backlog is the Excel workbook `user_story.xlsx` (sheet `Main` lists US-01–US-21 with roles, prerequisites,
iteration and deadline; QA sheets `User StoryN` / `USNQATest` exist for US1–US12). It is **not** inside the project ZIP.

### Roles
- **Admin:** one main admin, created via CLI and never self-registered. Manages users, the academic structure, assessment approvals, reports and the activity log.
- **Teacher:** registers, verifies email, then must be **approved** by the admin. Works only on courses currently assigned to them.
- **Student:** belongs to at most one current academic group; sees that group's courses and their own results.
- **Parent:** linked to one or more students via invitation; read-only access to linked children only.

---

## 2. Current architecture

### Backend
- Python **3.9** (target: macOS system `/usr/bin/python3`, 3.9.6). The code avoids 3.10+ syntax (`typing.List`, no `match`, no `X | Y`).
- **FastAPI** with Starlette `SessionMiddleware`. The session is a **signed cookie** (itsdangerous), `same_site=lax`, 24 h,
  `https_only` when `COOKIE_SECURE=1`. It is not server-side session storage.
- **psycopg 3** with `dict_row`; raw SQL only, no ORM. `app.db()` is a context manager: one connection and transaction per
  `with` block, committed at the end and rolled back on exception.
- **Jinja2** server-rendered templates.
- **reportlab** (PDF) and **openpyxl** (XLSX) for US20 reports, imported lazily so the app starts without them.

### Frontend
- Server-rendered HTML, one stylesheet `static/style.css`, and a small vanilla JS file `static/app.js`. There is no
  framework and no build step.
- `app.js` (progressive enhancement; every form also works without JS):
  - modal `<dialog>` opening with `data-open` / `data-set-*`;
  - confirm dialogs via `data-confirm`;
  - client-side table filtering via `data-filter`;
  - `data-autosubmit` selects;
  - select-all checkboxes;
  - restoring form input after a validation error (`data-persist`);
  - loading state on buttons;
  - the mobile sidebar toggle.
- **Charts** are server-rendered inline SVG from `charts.py` (no JS chart library, works offline). Each chart carries a
  `data-values` attribute that tests use.
- **Design:** Notion-inspired with the SmartTrack lime accent. Tokens live in `:root` of `style.css` (`--bg #F7F7F5`,
  `--surface #FFF`, `--sidebar #FAFAF9`, `--accent #D9EF92`, `--border #E6E8E3` …). Authenticated pages share `app.html`, a
  244 px role-aware sidebar plus a 60 px top bar with breadcrumbs.
- **Cache-busting:** CSS/JS URLs carry `?v={{asset_v}}`, a hash of `style.css` + `app.js` computed at startup in `app.py`.
  This fixed browsers keeping an old stylesheet.
- **PDF fonts:** `static/fonts/DejaVuSans*.ttf` (licence in `LICENSE-DejaVu.txt`) give PDF reports Cyrillic support.

### Important files
| File | Responsibility |
|---|---|
| `app.py` | Settings from env; session/CSRF/auth helpers (`csrf`, `guard`, `current`, `require`, `view`, `audit`, `go`). Also: error handlers (friendly redirects with a flash message for 400/404/409/422 on `/academic/*` and `/admin/action`; HTML error pages); US1–US9 routes; `/dashboard`, `/admin/users`, `/admin/activity`; the `init-db` / `create-admin` CLI; a startup schema check |
| `academic.py` | US10–US12 domain. `MIGRATION`, `MIGRATION_V2` and `MIGRATION_V3` (SQL lists) plus `migrate()`; validation helpers (`score_value`, `max_score_value`, `read_student_emails`, `normalize_subject_code`, `subject_form_error`, `writable_reason`); shared read queries (`student_courses`, `student_grades`, `student_course_detail`, `teacher_courses`, `overview_data`). `install(app, …)` registers all academic routes, including the course page with its Students / Assessments / Grades / Attendance tabs and the parent child page |
| `performance.py` | US13–US21 **single source of every calculation** (grading policy, attendance %, alerts, group aggregates) and the shared read queries (`student_semesters`, `pick_semester`, `student_offerings`, `build_record`, `student_record`, `group_offerings`, `group_students`, `group_summary`, `teacher_groups`, `attendance_sessions`, `attendance_sheet`) |
| `insights.py` | US13–US21 routes: attendance save, teacher attendance list, student grades and attendance, parent child selector, reports page and download, class comparison. Also `dashboard_charts()` |
| `reports.py` | `build_pdf(report)` and `build_xlsx(report)` (sheets Summary, Grades, Attendance) |
| `charts.py` | `bar_chart(items, title, threshold)` and `line_chart(labels, series, title)` → SVG Markup |
| `templates/` | 39 templates. Shells: `base.html` → `public.html` / `auth_layout.html` (public) and `app.html` (logged-in shell + sidebar). Macros: `_ui.html` (icons, badges, empty states, score bar), `_perf.html` (warnings, filters, grade and attendance tables), `_flash.html` |
| `migrations/*.sql` | Generated copies of the SQL lists in `academic.py` (see §3) |
| `tests/` | pytest suite (see §6) |
| `start-env.sh` | zsh: `source start-env.sh` exports `.env` |
| `requirements.txt` | fastapi, uvicorn, jinja2, python-multipart, itsdangerous, psycopg[binary], pytest, httpx, reportlab, openpyxl |
| Docs | `README.md`, `docs/user-stories/` (seven guides), [`docs/archive/CHANGES_US10-12.md`](docs/archive/CHANGES_US10-12.md), [`docs/archive/REDESIGN_UI.md`](docs/archive/REDESIGN_UI.md), [`docs/archive/US13-21_IMPLEMENTATION.md`](docs/archive/US13-21_IMPLEMENTATION.md), [`docs/archive/US13-21_QA_REPORT.md`](docs/archive/US13-21_QA_REPORT.md), this file |
| `get-pip.py` | Leftover from the original upload; unused |

### Authentication and permissions
- **Passwords:** PBKDF2-HMAC-SHA256, 600 000 iterations, per-user salt (`pbkdf2$600000$salt$hash`).
- **One-time codes** (email verification, password reset, email change, teacher approval) are 6 digits. They are stored as
  SHA-256 digests in `codes`, expire, are limited to 5 attempts and are consumed after use. In development
  (`DEVELOPMENT_EMAIL=1` and no SMTP settings) codes are printed in the server terminal.
- **Session:** `uid` plus `sv` (session_version). `current()` rejects blocked or unverified users, a mismatched
  `session_version` (bumped on password change, block, role change) and teachers whose `teacher_status != 'approved'`.
- **CSRF:** every POST form has `csrf_token`, and `guard()` compares it with `session['csrf']`; a mismatch gives 403.
- **Role checks** are always server-side: `require(req, 'admin'|'teacher'|'student'|'parent')`.
  - Academic routes add ownership checks: the teacher must be the course's **current** `teacher_id`; the student must be on
    the roster or have records; the parent must have a `parent_links` row, re-checked on every request.
  - Unlinked students return **404** so nothing is revealed.
- **Write rules (`academic.writable_reason`):** grades, assessments and attendance can change only when the semester status
  is `active`, the course is `active`, the subject is not archived, and the group is not deleted. Otherwise the data is read-only.

---

## 3. Database (PostgreSQL)

### Tables
US1–US9 tables are created in `app.setup()`:
| Table | Key columns / notes |
|---|---|
| `users` | id, email UNIQUE, password_hash, full_name, role CHECK (student/teacher/parent/admin), verified, teacher_status ('none', 'pending_email', 'pending_approval', 'approved', 'rejected'), blocked, session_version, created_at (epoch) |
| `profiles` | user_id PK → users (CASCADE); university, faculty, major, study_year, department, subjects, position, relationship |
| `codes` | one-time code digests per user/purpose, expiry, attempts, consumed |
| `invites` | student_id → users, code_hash UNIQUE, expires_at, used_by, revoked |
| `parent_links` | (parent_id, student_id) PK, linked_at |
| `audit` | actor_id, action, target_id, created_at, **details** (added in V2) |
| `login_attempts` | email PK, count, last_at |

`academic.MIGRATION` (V1, US10–12 base):
| Table | Notes |
|---|---|
| `subjects` | code UNIQUE, name, description, archived_at |
| `semesters` | label UNIQUE, start_date, end_date, status CHECK (draft/active/closed) |
| `academic_groups` | group_code UNIQUE, created_at |
| `group_memberships` | student_id, group_id (ON DELETE SET NULL), group_code_snapshot, since_at, until_at; **partial unique index: one current membership per student** (`until_at IS NULL`) |
| `group_join_requests` | student_id, group_id (CASCADE), status pending/approved/rejected; one pending request per student |
| `course_offerings` | subject_id, semester_id, group_id (SET NULL), group_code_snapshot, teacher_id, created_at, **UNIQUE(subject_id, semester_id, group_id)** |
| `teacher_assignments_history` | offering_id, old_teacher_id, new_teacher_id, changed_by, changed_at |
| `assessments` | offering_id, kind CHECK (assignment/exam), title, max_score NUMERIC(9,2) > 0, created_by, created_at |
| `grades` | assessment_id, student_id, score NUMERIC(9,2) ≥ 0, created_by, created_at, updated_at, version, **UNIQUE(assessment_id, student_id)** |
| `grade_revisions` | grade_id, old_score, new_score, editor_id, edited_at, reason |

`academic.MIGRATION_V2` adds columns and indexes only:
- **semesters:** `is_current` (unique partial index, one current semester) and `closed_at`.
- **academic_groups:** `deleted_at` (soft delete).
- **course_offerings:** `status` (active/archived, CHECK) and `archived_at`.
- **teacher_assignments_history:** `reason`.
- **assessments:**
  - new columns `status` (draft/pending/approved/rejected, CHECK), `scale` ('points'), `reviewed_by`, `reviewed_at`, `review_note`, `updated_at`;
  - assessments that already existed when V2 was applied were set to `approved`, and new rows default to `pending`.
- **grades:** `updated_by`.
- **audit:** `details`.
- Lookup indexes.

`academic.MIGRATION_V3` (US13–21 attendance, new tables only):
| Table | Notes |
|---|---|
| `attendance_sessions` | one lesson: offering_id → course_offerings, lesson_date, lesson_no 1–8, topic, created/updated by/at; **UNIQUE(offering_id, lesson_date, lesson_no)** |
| `attendance_records` | session_id, student_id, status CHECK (present/absent/excused), recorded_by/at, updated_by/at, version; **UNIQUE(session_id, student_id)** |
| `attendance_revisions` | record_id, old_status, new_status, editor_id, edited_at |

Indexes are on (offering_id, lesson_date), records(student_id), revisions(record_id) and grades(assessment_id).

### Relationships (summary)
```
users ─┬─ profiles, codes, invites, parent_links(parent↔student), audit
       ├─ group_memberships ── academic_groups
       ├─ course_offerings.teacher_id
       └─ grades.student_id, attendance_records.student_id
subjects ─┐
semesters ─┼─ course_offerings ─┬─ assessments ── grades ── grade_revisions
academic_groups ─┘              ├─ teacher_assignments_history
                                └─ attendance_sessions ── attendance_records ── attendance_revisions
```
- **Deletes:** foreign keys on grades, assessments, offerings and attendance use the default `NO ACTION`, so PostgreSQL refuses deletes that would orphan history.
- **The app never hard-deletes academic data:**
  - subjects and courses are **archived**;
  - groups are **soft-deleted**: `deleted_at` is set and `group_code` is renamed `CODE~deleted-ID` so the code can be reused, while snapshots keep the original code;
  - memberships are **ended** (`until_at`), not deleted.

### Migration history
| Version | Where | SQL copy | Content |
|---|---|---|---|
| US1–9 | `app.setup()` | — | user/auth tables |
| V1 | `academic.MIGRATION` | `migrations/001_us10_12_tables.sql` | academic base tables |
| V2 | `academic.MIGRATION_V2` | `migrations/002_us10_12_workflow.sql` | additive columns, approval workflow, soft delete |
| V3 | `academic.MIGRATION_V3` | `migrations/003_us13_21_attendance.sql` | attendance tables |

Every statement is idempotent (`IF NOT EXISTS`, guarded `DO $$` blocks). `tests/test_academic.py::test_sql_migration_files_match_code`
checks that the `.sql` files contain the V2 statements; regenerate the `.sql` files from the Python lists whenever they change.

### Initialization and preserving data
- **New database:**
  - Create it, then set `DATABASE_URL`.
  - `python3 app.py init-db` creates or upgrades every table.
  - `python3 app.py create-admin` prompts for email and password and refuses to create a second admin.
- **Existing database:**
  1. Back up first with `pg_dump -F c`.
  2. Run `python3 app.py init-db`. It is additive and repeatable, and never drops or recreates tables.
  3. If you forget, the app prints `database schema is out of date` at startup.
- **Rules for future migrations:**
  - add a new `MIGRATION_V4` list plus a `004_*.sql` copy;
  - use only `ADD COLUMN IF NOT EXISTS`, `CREATE … IF NOT EXISTS` and guarded constraints;
  - never `DROP`, never truncate, never recreate users, password hashes, links, grades, revisions, attendance or audit rows;
  - use defaults that keep old rows valid (as V2 did with `status DEFAULT 'approved'` for existing assessments).
- **Restore:** `pg_restore -h localhost -U smarttrack_user -d smarttrack_db --clean --if-exists BACKUP.dump`.

---

## 4. Academic system

### Structure
- **Course (offering) = Subject + Semester + Group + Teacher**, created by the admin with **Courses → Assign course**.
  - The same subject can be given to several groups and teachers.
  - The same subject + semester + group twice is rejected ("Course already exists").
- **Semesters:**
  - status `draft` → `active` (open) → `closed`, and closed can be reopened (audited `semester.reopened`);
  - several semesters can be open at once, and exactly one can be marked **current** (`is_current`);
  - courses cannot be assigned to closed semesters.
- **Groups:**
  - a student has at most one current membership;
  - adding a student to another group is a **transfer**: the old membership gets `until_at`;
  - students join through admin add, CSV/XLSX import (emails in column A, all-or-nothing), or join requests (approve/reject singly or in bulk).
- **Students see a course** when they are currently in its group (and the course and subject are active). History pages also show any course in which they have grades or attendance.
- **Teacher replacement:** per course (Courses → ⋯ → Replace teacher) or in bulk (Teachers → Replace teacher). It is recorded in `teacher_assignments_history`; the former teacher immediately loses access, and grades remain.
- **Admin approves teachers** directly (`approve_teacher` action) or via the original emailed-code flow.

### Assessments (current version)
1. The teacher (course page → Assessments, or **+ Assignment / + Exam**) creates an assessment with kind `assignment|exam`, a title and a maximum score (0 < max ≤ 10000, two decimals). It is saved as `draft` or submitted as `pending`.
2. The admin (Assessments page, or the course page) **approves** or **rejects** it with an optional note; bulk actions are available.
3. Rejected or draft assessments can be edited and resubmitted. **Approved assessments are locked.**
4. Grades can be entered only for `approved` assessments. The scale is always numeric points from 0 to max (`scale='points'`).

### Grades
- **Entry:**
  - `POST /academic/grades` (batch from the grading sheet) or `POST /academic/grade` (single);
  - only the current assigned teacher, only while the course is writable, only for students on the current roster;
  - scores are 0..max with up to 2 decimals (comma accepted);
  - a batch is **all-or-nothing**; duplicates are rejected (UNIQUE).
- **Edit (`POST /academic/grade/edit`):**
  - optimistic locking on `version` (a stale version gives 409 "changed by someone else");
  - an optional reason;
  - every change is written to `grade_revisions`, and `grades.updated_by` is set;
  - the current teacher may correct an existing grade of a student who has since left the group, but new grades are only for the current roster.
- **History:** `/academic/grade/{id}/history` is visible to the teacher of the course, the student, linked parents and the admin.
- **The admin does not enter or edit grades.**

### Grading formulas (`performance.py`, the only place they live)
- **Assessment %** = score ÷ max × 100. Only approved assessments with max > 0 count.
- **Subject average** = **mean of the percentages of graded assessments**. Ungraded assessments are **ignored** (never zero). With no graded work the average is `None`, shown as **N/A**.
- **Overall average** = mean of the existing subject averages.
- **Letters and GPA:** `gpa.GRADE_TABLE` (see README, Stage 4); `gpa.py` owns letters, grade points and GPA.
- **Pass:** `PASS_THRESHOLD` average ≥ 60.
- **GPA:** none; not shown. No GPA policy exists.
- **Low-performance alert:** a subject average **< 60** (`LOW_GRADE_THRESHOLD`), strictly below.
- **Precision:** all maths uses `Decimal`; `fmt_pct` shows 2 decimals with trailing zeros stripped ("59.99%", "80%").

### Attendance (US13/15/18)
- **Lesson identity:** (course offering, lesson date, lesson number 1–8). Saving the same lesson again **updates** it; it is never duplicated.
- **Statuses:** exactly `present`, `absent`, `excused` (DB CHECK). There is **no "Late"**; the product owner excluded it.
- **Save rules:**
  - only the current assigned teacher, while the course is writable;
  - the date must be inside the semester and not in the future;
  - students must be on the current roster;
  - every status change is written to `attendance_revisions`, and save/edit is audited (`attendance.saved` / `attendance.edited`);
  - a new lesson's form starts with everyone set to Present.
- **Formula:** Attendance % = Present ÷ (Present + Absent) × 100. **Excused is excluded.** Present + Absent = 0 gives **N/A**. Overall figures pool all lessons.
- **Parent attendance alert:** a subject's attendance **< 80** (`LOW_ATTENDANCE_THRESHOLD`), strictly below.
- **Alerts are derived on every request** (never stored), so they follow grade and attendance edits immediately.
- **Group comparison and group reports:**
  - group average = mean of the group's course averages; a course average = mean of the student subject averages in that course (students without grades are skipped);
  - group attendance is pooled;
  - student count = current members plus anyone with records in those courses.

---

## 5. Features by role and navigation

The sidebar is defined in `templates/app.html`. The active item is set by `{% set nav_active = '…' %}` in each page template.

| Role | Sidebar (exact order) |
|---|---|
| Admin | Overview `/academic/admin` · Courses `/academic/courses` · Groups `/academic/groups` · Semesters `/academic/semesters` · Teachers `/academic/teachers` · Assessments `/academic/assessments` · Reports `/academic/reports` · Users `/admin/users` · Activity log `/admin/activity` |
| Teacher | Overview `/dashboard` · My Courses `/academic` · Attendance `/academic/teacher/attendance` · Assessments `/academic/teacher/assessments` · Gradebook `/academic/teacher/gradebook` · Reports `/academic/reports` · Class Comparison `/academic/teacher/compare` · Profile `/profile` |
| Student | Overview `/dashboard` (performance dashboard) · My Courses `/academic` · Grades `/academic/my-grade-history` · Attendance `/academic/my-attendance` · My Group `/academic/my-group` · Profile `/profile` |
| Parent | Overview `/dashboard` · Child Performance `/academic/parent/{id}?tab=courses` (or `/academic/parent` when there are several children) · Profile `/profile` |

The admin's sidebar badges count pending join requests, teachers awaiting approval and pending assessments. The teacher's
Assessments badge counts rejected assessments. `/dashboard` redirects the admin to `/academic/admin`.

### Admin
- **Overview:** stats, the "needs attention" counters, recent course assignments and recent activity.
- **Courses:** tabs Courses / Subjects / Archived; dialogs New subject, Assign course, Edit subject, Replace teacher; course archive/restore.
- **Groups:** list → group detail with add student, import CSV/XLSX, transfer, remove and delete group (soft); tabs Join requests (single and bulk) and Transfers.
- **Semesters:** create (optionally open now); Activate, Close, Reopen, Make current; status log.
- **Teachers:** workload table; approve pending teachers; bulk replacement; replacement history.
- **Assessments:** approval queue with status tabs, approve/reject with a note, bulk actions.
- **Reports:** see US20.
- **Users** (`/admin/users`, the US1–9 actions): block/unblock, approve teacher, issue approval code, reject or revoke teacher, change role (to student or parent), with filters and search.
- **Activity log** (`/admin/activity`): audit table with area tabs, search and pagination.

### Teacher
- **Overview:** stats, courses, recent grading activity, approval decisions.
- **My Courses:** course cards, plus closed or archived courses.
- **Course page** (`/academic/offering/{id}`), tabs:
  - **Students:** roster, including former members.
  - **Assessments:** create, edit drafts, status.
  - **Grades:** per-assessment grading sheet with an Edit grade dialog and history, plus a gradebook matrix.
  - **Attendance:** date and lesson picker, Present/Absent/Excused chooser, Save Attendance, recorded lessons list (click to edit).
- **Other pages:**
  - **Attendance:** courses with lesson counts and %.
  - **Assessments:** all of the teacher's assessments by status.
  - **Gradebook:** courses plus recently graded.
  - **Reports:** only the teacher's groups and students; content limited to the courses they teach.
  - **Class Comparison:** pick ≥ 2 of the teacher's groups in a semester → table and two bar charts.
- Teachers **cannot** change group membership.

### Student
- **Overview** (performance dashboard):
  - semester selector;
  - red low-performance warnings;
  - overall average with letter, attendance %, enrolled courses, group;
  - bar chart (average by subject) and line chart (results over time plus running average);
  - best and weakest subjects (never overlapping);
  - latest grades;
  - Parents card with invite, revoke and unlink (US7).
- **Grades:** semester and subject filters, summary by subject (average, letter, Pass/Fail, attendance), and an all-assessments table.
- **Attendance:** filters, by-subject table, lesson list.
- **Course page** tabs: Overview / Assessments / Grades / Attendance.
- **My Group:** current group, membership history, join request form.

### Parent
- **Overview:** red attendance warnings for every linked child, child cards (group, average, courses, attendance), recent grades, and linked students with unlink.
- **Child Performance** (`/academic/parent/{student_id}`):
  - child selector (only linked children), semester and subject filters;
  - red attendance warnings;
  - tabs **Courses** (summary plus per-course assessments), **Grades**, **Attendance** (percentages and history) and **Grade history**.
- Everything is read-only.
- The separate parent "Attendance" sidebar item was removed in the last commit; the Attendance tab stays.
- `/academic/parent?child=&tab=&semester=&subject=` redirects to a linked child. With no children it shows an empty state.

### Public and account pages
`/`, `/register`, `/login`, `/verify`, `/forgot`, `/reset`, `/teacher-approval`, `/profile` (details, change email, change
password), `/change-email`, `/invite` (shows the invitation code once), `/lang/en|ru`.

### Full route list (from `app.app.routes`)
GET `/`, `/register`, `/verify`, `/teacher-approval`, `/login`, `/dashboard`, `/profile`, `/change-email`, `/forgot`, `/reset`,
`/lang/{lang}`, `/admin/users`, `/admin/activity`, `/academic`, `/academic/admin`, `/academic/courses`, `/academic/semesters`,
`/academic/groups`, `/academic/teachers`, `/academic/assessments`, `/academic/setup` (redirects admins to Overview),
`/academic/join` (= My Group), `/academic/my-group`, `/academic/my-grade-history`, `/academic/my-attendance`,
`/academic/offering/{offering_id}`, `/academic/grade/{grade_id}/history`, `/academic/parent`, `/academic/parent/{student_id}`,
`/academic/teacher/assessments`, `/academic/teacher/gradebook`, `/academic/teacher/attendance`, `/academic/teacher/compare`,
`/academic/reports`, `/academic/reports/download`.
POST `/register`, `/verify`, `/resend`, `/teacher-approval`, `/login`, `/logout`, `/invite`, `/invite/revoke`, `/unlink`, `/profile`,
`/profile/password`, `/profile/email`, `/change-email`, `/forgot`, `/reset`, `/admin/action`, `/academic/subject`,
`/academic/subject/archive`, `/academic/offering`, `/academic/offering/teacher`, `/academic/offering/status`,
`/academic/teacher/reassign`, `/academic/semester`, `/academic/semester/status`, `/academic/group`, `/academic/group/member`,
`/academic/group/member/remove`, `/academic/group/import`, `/academic/group/delete`, `/academic/group/request`,
`/academic/group/requests/review`, `/academic/assessment`, `/academic/assessment/update`, `/academic/assessment/review`,
`/academic/grades`, `/academic/grade`, `/academic/grade/edit`, `/academic/attendance`.

---

## 6. Testing

### Suite (107 tests)
| File | Tests | Needs DB | Covers |
|---|---|---|---|
| `test_basic.py` | 5 | no | password hashing, public pages, RU localisation, CSRF, all templates compile |
| `test_academic.py` | 19 | no | score validation, CSV/XLSX parsing, protected routes, schema text, subject validation, friendly errors, SQL files match code |
| `test_setup_flow.py` | 5 | no | admin templates, sidebar contains role links and no setup guide, assign-course form labels |
| `test_performance.py` | 19 | no | grading and attendance formulas, boundaries (59.99/60, 79.99/80), letters, charts, PDF/XLSX builders |
| `test_integration.py` | 23 | yes | full US10–12 workflows, permissions, closed semester, transfers, deletion/history, CSRF, 16-step acceptance scenario, **migration from the previous schema keeps data** |
| `test_ui.py` | 21 | partly | CSS tokens and no oversized type, all classes defined, confirmations, sidebar per role, **crawls every link for every role**, every POST form targets a real route, role page access, dashboards, tabs, parent read-only, admin user actions |
| `test_us13_21.py` | 15 | yes | US13–US21 acceptance and permission tests plus a regression test and the parent sidebar test |

`tests/conftest.py` **erases `DATABASE_URL`** before the app is imported, so tests can never touch the real database.
DB tests use only `SMARTTRACK_TEST_DATABASE_URL`, and `tests/helpers.py` aborts unless the database name contains `test` and
differs from `DATABASE_URL`. **DB tests drop and recreate every table in that test database.** `tests/helpers.py` provides
`Session` (a logged-in TestClient that handles CSRF and has a `submit()` helper returning the flash messages), `make_user`,
`link_parent`, `q`, `q1` and `ids`. `test_integration.World` and `test_us13_21.W` build ready-made scenarios.

### Commands
```bash
/usr/bin/python3 -m pytest -q
```
Without a DB: unit, template and UI static tests run; DB tests are skipped.
```bash
SMARTTRACK_TEST_DATABASE_URL="postgresql://smarttrack_user:PASSWORD@localhost:5432/smarttrack_test" /usr/bin/python3 -m pytest -q
```
Create the test DB once with `psql postgres -c "CREATE DATABASE smarttrack_test OWNER smarttrack_user"`.

### Actual results (executed in the development container: Linux, Python 3.9.25, PostgreSQL 16.15)
- **Final state (commit d269ea4):** **107 passed** with the test DB.
- **US13–21 commit:** 106 passed with the test DB; 51 passed and 55 skipped without a DB. An extracted copy of the ZIP with a
  fresh `pip install -r requirements.txt` also passed 106/106.
- **Browser checks (Playwright/Chromium against uvicorn):**
  - all role pages at 1360 px and 390 px with no JS errors and no horizontal overflow;
  - the attendance form saved and edited through real clicks;
  - PDF and XLSX opened in poppler and LibreOffice.
- **Not executed:** on the owner's Mac or against their real database.

### Known issues and limitations
- **Possible flaky test:** in 1 of about 10 full runs during US13–21 development, one test failed without its name being
  captured; it did not reproduce in the following runs. Use `pytest -rf` to identify it if it appears.
- **Language:** pages added since US10 are English only.
- **No assessment date field:** the "Date" of a grade, and the trend chart, use `grades.created_at`.
- **Attendance:** `POST /academic/attendance` is an `async` endpoint that reads the form (`status-<student_id>` radio groups) and
  then runs blocking psycopg calls. This is acceptable for local use, and the CSV import works the same way.
- **Sessions:** signed cookies only; logout clears the cookie, and invalidation relies on `session_version`.
- **Hosting:** this is a local MVP. Public hosting needs HTTPS (`COOKIE_SECURE=1`), a strong persistent `SESSION_SECRET`, backups and a security review.

---

## 7. Development environment (owner's macOS)

- **Project folder:** `~/Documents/SmartTrack_Upgrade 2` (the name contains a space, so quote it).
- **Python:** `/usr/bin/python3` (3.9.6). Do **not** use the old `.venv` folder in the project: it is broken (Python 3.12 links).
  Install packages for that interpreter:
  ```bash
  /usr/bin/python3 -m pip install --user -r requirements.txt
  ```
- **PostgreSQL:** Homebrew (`postgresql@17` per the README), database `smarttrack_db`, user `smarttrack_user`.
- **Environment variables:** in `.env`, loaded by `source start-env.sh`; `.env` and `.session_secret` are git-ignored and must never be committed.

  | Variable | Purpose |
  |---|---|
  | `DATABASE_URL` | `postgresql://user:password@localhost:5432/smarttrack_db` (URL-encode special characters) |
  | `SESSION_SECRET` | Optional; if missing, `.session_secret` is generated and reused |
  | `COOKIE_SECURE` | `1` only behind HTTPS |
  | `DEVELOPMENT_EMAIL` | `1` prints email codes in the terminal when SMTP is not configured |
  | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Real email delivery (e.g. Gmail app password) |
  | `ADMIN_EMAIL` | Receives teacher approval codes |
  | `SMARTTRACK_TEST_DATABASE_URL` | Tests only: separate database whose name contains `test` |

- **Start:**
  ```bash
  cd ~/Documents/"SmartTrack_Upgrade 2"
  ```
  ```bash
  source start-env.sh
  ```
  ```bash
  /usr/bin/python3 -m uvicorn app:app --reload
  ```
  Then open http://127.0.0.1:8000.
- **Sharing with others:** `--host 0.0.0.0` for the same Wi-Fi, or `cloudflared tunnel --url http://127.0.0.1:8000` in a second terminal.
  Use `127.0.0.1`, not `localhost`: `localhost` gave a 502 error.
- **Owner workflow:** they receive ZIPs and run `unzip -o ~/Downloads/<zip>` inside the project folder. Remind them that macOS
  saves repeated downloads as `name (1).zip`, and that `unzip` does not delete obsolete files.

---

## 8. Implementation history

| Commit | Summary |
|---|---|
| `f560c34` | Baseline upload: US1–9 working, US10–12 partial/buggy |
| `e236eab` | US10–12 fixed and completed. Fixes: 500 on duplicate group/semester (UniqueViolation), raw JSON 422 pages, confusing draft-semester errors, teachers approvable only by email code, the reopen-demotes-current-semester bug, hard group deletes. Added: assessment approval workflow, batch grading, optimistic-lock edits, soft delete, archive, MIGRATION_V2, PostgreSQL test suite |
| `640b2b4` | Full UI/UX redesign (Notion-inspired): app shell, sidebar per role, tabs, modal dialogs, confirm dialogs, Users and Activity log pages, role overviews on `/dashboard`, teacher Assessments and Gradebook pages, student My Group, UI regression tests |
| `803a36d` | Cache-busting `?v=` for CSS/JS; SVG icons get an intrinsic size (fixes the giant black circles seen with a stale CSS cache) |
| `d1715a2` | US13–US21: `performance.py`, `insights.py`, `reports.py`, `charts.py`, MIGRATION_V3, new pages and tests |
| `d269ea4` | Parent sidebar: removed the redundant Attendance item |

### Key decisions
- **One calculation module** (`performance.py`); templates never calculate.
- **Additive, idempotent migrations** kept in Python lists, plus generated `.sql` copies.
- **History over deletion:** soft delete, archive, snapshots, and revision tables for grades and attendance.
- **Server-side checks for every permission**; 404 for unlinked children.
- **Charts as server SVG** (offline, testable) rather than a JS library or CDN.
- **Friendly form errors:** `academic.FormError(status, message, back)` redirects back with a flash message. `view()` reads `academic_error` and `academic_notice` from the session.
- **Tests never touch the real DB** (conftest plus name check).

### Technical debt
- `academic.py` is large (~1,400 lines) with routes as closures inside `install()`.
- Two query families exist for "student's courses":
  - `academic.student_courses` (current group only), used by My Courses;
  - `performance.student_offerings` (current group plus history), used by the analytics pages.
- Several older templates mix inline styles.
- English-only new pages; no i18n framework.
- `get-pip.py` and the old README history remain in the repo.

### Must not break
- Login and registration, email codes, teacher approval, parent invitations and unlinking, profile/email/password changes.
- CSRF on every POST; role and ownership checks; 404 for unlinked students.
- Course assignment and duplicate prevention; teacher replacement revoking access; transfers and soft delete keeping history.
- Assessment approval before grading; all-or-nothing batch grading; optimistic-lock edits with revisions.
- Closed semester and archived course stay read-only (grades and attendance).
- Attendance uniqueness and history; the attendance formula (Excused excluded, N/A); the strict < 60 and < 80 alert thresholds.
- Identical numbers across student, parent, report and comparison views (`performance.py`).
- Genuine PDF/XLSX downloads with scope checks.
- The test-database safety guard.

---

## 9. Next development phase (not started)

The next task will be a **major refinement** of:
- the assessment and grading workflow;
- teacher navigation;
- admin user management;
- parent navigation.

**Nothing of this has been implemented yet.** The exact requirements will be provided in the new conversation; do not
anticipate them. Keep the "must not break" list above intact unless the new requirements explicitly change a rule, and
when they do, update the tests to the new rule rather than deleting coverage.

---

## 10. Handoff instructions for the next Claude Code session

1. **Inspect first:** read this file, `README.md`, [`docs/archive/US13-21_IMPLEMENTATION.md`](docs/archive/US13-21_IMPLEMENTATION.md), `app.py`, `academic.py` (MIGRATION lists and
   `install()`), `performance.py`, `insights.py`, `templates/app.html` (sidebar) and `tests/helpers.py`.
   Run `git log --oneline` if the project is a git repo.
2. **Environment** (Linux container or Mac):
   1. Create a Python 3.9 virtualenv, for example `uv venv -p 3.9 venv39`.
   2. Run `pip install -r requirements.txt`.
   3. Start a disposable PostgreSQL and create a database named like `smarttrack_test`. Never use the owner's `smarttrack_db`.
3. **Baseline test before any change:**
   ```bash
   SMARTTRACK_TEST_DATABASE_URL=postgresql://USER@127.0.0.1:PORT/smarttrack_test python -m pytest -q -rf
   ```
   Expect 107 passed.
4. **Run the app locally against a separate demo database:**
   1. `DATABASE_URL=… python app.py init-db`
   2. Create users with `tests/helpers.make_user`, or reuse the `W` / `World` classes from the tests, to seed data.
   3. `python -m uvicorn app:app --port 8765`
   4. Check the UI with Playwright (Chromium) at desktop and 390 px widths.
5. **Modify safely:**
   - Put calculations in `performance.py` and routes in `academic.py` / `insights.py`.
   - Make schema changes only as a new additive `MIGRATION_V4` (plus a `migrations/004_*.sql` copy) and register it in `academic.migrate()`.
   - Keep `FormError` friendly errors, CSRF `guard()`, `require()` role checks and ownership checks on every new route.
   - Reuse `_ui.html` / `_perf.html` macros and the CSS tokens. Set `nav_active` in new pages, and update `SIDEBAR` in `tests/test_ui.py` when the sidebar changes.
   - Python 3.9 compatible code only.
6. **Before handing back:**
   - Run the full suite with the test DB and report real numbers.
   - Crawl pages in a browser.
   - Commit.
   - Build the ZIP from tracked files with app.py at the root, excluding `.env`, `.session_secret`, `.venv`, `__pycache__` and dumps:
     ```bash
     git ls-files | grep -v '^\.venv/' | zip -q SmartTrack.zip -@
     ```
   - Tell the owner how to unpack and run it on macOS: `/usr/bin/python3`, `source start-env.sh`, `init-db` after a backup if the schema changed.
7. **Owner communication:** the owner writes mostly in Russian (sometimes English prompts); reply in the language they use.
   Give terminal commands one per code block.
- **Branding:** the site, repository, docs and demo data use only the SmartTrack name; `tests/test_branding.py` fails if any institution-specific name or domain appears in tracked files, commit messages or public pages. Use fictional data in examples.
