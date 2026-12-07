# SmartTrack — US13–US21 implementation

This upgrade extends the existing US1–US12 application (FastAPI + PostgreSQL + Jinja2). It adds no new framework, ORM or
build step. All earlier features, routes and data are preserved.

## 1. Implemented user stories

| Story | Role | What it does | Where |
|---|---|---|---|
| **US13** Record attendance | Teacher | Opens an assigned course → **Attendance** tab, picks a lesson date (and lesson number for a second lesson the same day), marks every student **Present / Absent / Excused**, clicks **Save Attendance**. Reopening a saved lesson edits it. | Course page `?tab=attendance`, sidebar **Attendance** |
| **US14** View grades | Student | Detailed table (subject, assessment, type, date, earned, max, %), per-subject average, letter grade and Pass/Fail, semester + subject filters. | Sidebar **Grades** (`/academic/my-grade-history`) |
| **US15** View attendance | Student | Lesson table (subject, date, status) and attendance % per subject and overall, semester + subject filters. | Sidebar **Attendance** (`/academic/my-attendance`), course page Attendance tab |
| **US16** Performance dashboard | Student | Overall average, attendance %, enrolled courses, best and weakest subjects, **bar chart** (average by subject) and **line chart** (results over time), semester selector. | **Overview** (`/dashboard?semester=`) |
| **US17** Low performance alert | Student | Red warning on the dashboard (and Grades page) for every subject with an average **below 60%**. | Overview, Grades |
| **US18** Attendance alert | Parent | Red warning for every subject in which the linked child's attendance is **below 80%**. | Parent **Overview** and the **child profile** |
| **US19** Child performance | Parent | Child selector, semester + subject filters, tabs Courses / Grades / Attendance / Grade history, with the same numbers as the student sees. | **Child Performance**, **Attendance** |
| **US20** Performance report | Teacher, Admin | Individual student or group report as genuine **PDF** or **Excel (.xlsx)**. | Sidebar **Reports** (`/academic/reports`) |
| **US21** Class comparison | Teacher | Choose two or more of your groups → table (group, subjects, students, average, attendance) and two bar charts. | Sidebar **Class Comparison** (`/academic/teacher/compare`) |

## 2. New features by role

- **Teacher:**
  - Sidebar entries Attendance, Reports and Class Comparison.
  - An Attendance tab on every course, with a lesson list that can be reopened and edited.
  - Reports limited to the teacher's own groups and courses.
- **Student:**
  - A performance dashboard with charts and low-performance warnings.
  - Grades with summary and filters.
  - Attendance with percentages, also shown as an Attendance tab on each course.
- **Parent:**
  - Attendance warnings on the Overview.
  - A child page with a child selector, filters and an Attendance tab.
- **Administrator:** a **Reports** entry for any group or student. Every earlier admin page is unchanged.

## 3. Files added or modified

Added:
- `performance.py`: the grading and attendance policy, all calculations and the shared read queries.
- `charts.py`: server-rendered SVG bar and line charts (no JavaScript library, works offline).
- `reports.py`: PDF (reportlab) and XLSX (openpyxl) report generation.
- `insights.py`: the US13–US21 routes.
- `migrations/003_us13_21_attendance.sql`.
- `static/fonts/DejaVuSans.ttf`, `static/fonts/DejaVuSans-Bold.ttf`, `static/fonts/LICENSE-DejaVu.txt`: Latin and Cyrillic text in PDFs.
- Templates: `_perf.html` (shared blocks), `student_attendance.html`, `teacher_attendance.html`, `reports.html`, `teacher_compare.html`.
- Tests: `tests/test_performance.py` (calculations, no database), `tests/test_us13_21.py` (database acceptance and permission tests).
- `US13-21_IMPLEMENTATION.md` (this file) and `US13-21_QA_REPORT.md`.

Modified:
- `academic.py`:
  - Additive `MIGRATION_V3`.
  - The course page gets an Attendance tab.
  - The parent page gets filters, attendance data and a new tab.
  - The dashboard data includes performance.
  - The old "All my grades" route is replaced by the US14 page at the same URL.
- `app.py`: registers `insights.py`, adds the `pct` filter, takes a semester parameter on `/dashboard`, and its startup schema check also looks for the attendance tables.
- `templates/app.html`: sidebar entries for each role.
- `templates/_ui.html`: three icons.
- `templates/dashboard.html`: student performance dashboard, parent warnings.
- `templates/academic_offering.html`: Attendance tab.
- `templates/academic_parent.html`: selector, filters, Attendance tab.
- `templates/academic_mygrades.html`: US14 page.
- `templates/academic_history.html`: sidebar highlight.
- `static/style.css`: warning cards, attendance chooser, chart frame, filters.
- `requirements.txt`: `reportlab`, `openpyxl`.
- `README.md`.
- `tests/test_ui.py` and `tests/test_setup_flow.py`: the new sidebar entries.

## 4. Database migration (additive)

The migration creates three new tables. Existing tables are not altered.

| Table | Purpose | Key constraints |
|---|---|---|
| `attendance_sessions` | One lesson of one course offering | `UNIQUE(offering_id, lesson_date, lesson_no)`, so saving the same lesson again can never duplicate it; `lesson_no` 1–8; FK → `course_offerings` |
| `attendance_records` | One student's status in one lesson | `UNIQUE(session_id, student_id)`; `CHECK status IN ('present','absent','excused')`; `version`; FKs → sessions, users |
| `attendance_revisions` | Every status change (old → new, editor, time) | FK → `attendance_records` |

Indexes are added on (offering, date), student and revision record, plus `grades(assessment_id)`. Each record links to the
**course offering**, not the student's current group. Historical attendance therefore stays with the right course and semester
when a student changes group, a group is deleted, or a course is archived. The teacher is stored in `recorded_by` and
`updated_by`, and the semester comes from the course offering.

## 5. Calculation rules (single source: `performance.py`)

- **Assessment %** = score ÷ max × 100. Only approved assessments with max > 0 are used.
- **Subject average** = mean of the percentages of the graded assessments.
  - **Ungraded assessments are not counted** (they are never treated as 0).
  - A subject with no graded work has no average and shows **N/A**.
  - Percentages are averaged, not raw points, so assessments with different maximums are comparable.
- **Overall average** = mean of the subject averages that exist.
- **Letter grade:** A ≥ 90, B ≥ 80, C ≥ 70, D ≥ 60, F < 60. **Pass** at ≥ 60%.
  - No scale existed before US14, so this is the one configured policy. Change the constants at the top of `performance.py` to adjust it.
- **GPA is not shown.** The project has no GPA scale, and none is invented.
- **Attendance %** = Present ÷ (Present + Absent) × 100. **Excused is excluded.** Present + Absent = 0 gives **N/A**.
  The overall figure pools all lessons of the period.
- **Alerts** are derived on every page load from current data, so they are never stale:
  - low performance when a subject average is **< 60%**;
  - low attendance when subject attendance is **< 80%**.
  - Decimal arithmetic makes the boundaries exact: 59.99 warns and 60.00 does not; 79.99 warns and 80.00 does not.
- **Which courses belong to a student in a semester:**
  - courses of their current group (active, not archived), plus
  - any course in which they have a grade or attendance record. This keeps history after transfers.
- **Group average (US21 and group reports):** mean of the group's course averages. A course average is the mean of the
  student subject averages in that course; students without graded work are skipped.
  - **Group attendance:** pooled Present ÷ (Present + Absent).
  - **Students:** current members plus anyone with records in those courses.
  - Different subjects are listed per group and labelled as indicators, not identical measures.
- **Trend line:** each graded assessment's result in the order the grade was recorded (`grades.created_at`), plus the running
  average. The dataset has no separate "assessment date" field.

## 6. Security and permissions (all checked on the server)

| Endpoint | Allowed |
|---|---|
| `POST /academic/attendance` | Only the teacher **currently assigned** to the course; open semester, active course; students on the current roster. The date must be inside the semester and not in the future; only the three statuses are accepted; a CSRF token is required |
| `GET /academic/teacher/attendance`, `/academic/teacher/compare` | Teacher; comparison only for groups where the teacher has a course in that semester (other ids → 403) |
| `GET /academic/my-grade-history`, `/academic/my-attendance`, `/dashboard` (student part) | The student's own data only |
| `GET /academic/parent`, `/academic/parent/{id}` | Parent; the link to that child is checked in PostgreSQL on every request (unlinked → 404, nothing revealed) |
| `GET /academic/reports`, `/academic/reports/download` | Teacher: only their groups and students, and only the courses they teach. Admin: everything. Students and parents → 403. Files are generated on request, not stored, and sent with `Cache-Control: no-store` |

Closed semesters, archived courses and deleted groups keep the same read-only rules as grades: attendance is visible but cannot be changed.

## 7. Install dependencies (macOS)

```bash
cd ~/Documents/"SmartTrack_Upgrade 2"
```
```bash
/usr/bin/python3 -m pip install --user -r requirements.txt
```
This adds `reportlab` and `openpyxl`, which are used only for report files. The rest of the app starts even without them.

## 8. Migrate an existing database

Back up first:
```bash
pg_dump -h localhost -U smarttrack_user -d smarttrack_db -F c -f ~/smarttrack_backup_$(date +%Y%m%d_%H%M).dump
```
```bash
source start-env.sh
```
```bash
/usr/bin/python3 app.py init-db
```
This is repeatable and only creates the new tables and indexes. The same SQL is in `migrations/003_us13_21_attendance.sql`.

## 9. Start the application

```bash
source start-env.sh
```
```bash
/usr/bin/python3 -m uvicorn app:app --reload
```

## 10. Run tests

Without a database: unit and template tests run, and database tests are skipped.
```bash
/usr/bin/python3 -m pytest -q
```
Full run against a **separate** database whose name contains `test`:
```bash
SMARTTRACK_TEST_DATABASE_URL="postgresql://smarttrack_user:YOUR_PASSWORD@localhost:5432/smarttrack_test" /usr/bin/python3 -m pytest -q
```

## 11. Manual testing checklist

1. **Admin:**
   1. Create an open semester, two groups, students and subjects.
   2. Assign courses to a teacher (one per group).
   3. Approve the teacher's assessments.
2. **Teacher:**
   1. Open the course and go to the **Attendance** tab.
   2. Pick a date, mark Present / Absent / Excused, and click **Save Attendance**. You should see "Attendance saved…".
   3. Click the lesson under **Recorded lessons** and change a status. You should see "updated: 1 change"; the lesson count stays the same.
   4. Enter grades.
   5. In **Reports**, download a group PDF and an Excel file, then open them.
   6. In **Class Comparison**, tick two groups and compare. The table and bars should show the same values.
3. **Student:**
   1. **Grades:** check the averages, letter and Pass/Fail, then change the filters.
   2. **Attendance:** check that Excused does not change the percentage.
   3. **Overview:**
      - The charts match the Grades page.
      - Have the teacher set a grade so the subject average is below 60%: a red warning appears.
      - Raise it to 60% or more: the warning disappears.
4. **Parent:**
   1. With attendance below 80% in a subject, a red warning shows on the **Overview** and on the **child page**.
   2. Mark more lessons Present until attendance is 80% or more: the warning disappears.
   3. Switch child, semester and subject.
   4. Unlink the child: the page returns "not found".
5. **Closed semester:** close it as admin. The teacher's attendance tab becomes read-only; reopen it and editing works again.

## 12. Known limitations

- New pages are in English; the RU switch keeps working for the US1–9 pages, as with the previous US10–12 pages.
- **Date column and trend line:** they use the date a grade was first recorded, because assessments have no separate due or exam date.
- **Attendance shortcut:** a new lesson starts with everyone marked Present. Teachers change the absent or excused students before saving.
- **Charts:** they are drawn with a built-in SVG helper rather than an external charting library. This keeps the app working
  offline and avoids a CDN.
