# SmartTrack — Final functional refinement

This release refines the existing US1–US21 system. It is not a rebuild: the stack, design, routes and data are the same
as before, and every earlier feature still works. Test results are in `FINAL_REFINEMENT_QA_REPORT.md`.

**Summary of the changes**
- **Homepage:** the demonstration course (`MATH101 · Calculus I`) has been removed from the public homepage.
- **Assessment approval:** the approval workflow is retired. Teachers create an assessment and can enter grades
  immediately. Teacher account approval is unchanged.
- **Weighted grading:** Pre-Final assessments carry 60 % of the course grade in total, and the single Final Exam carries a fixed 40 %.
- **Pass/Fail:** Pass is at 50 % or more. The low-performance warning stays separate and still fires below 60 %.
- **Deletion:** teachers (in their own courses) and admins can permanently delete assessments. Admins can permanently delete users.
- **Navigation:**
  - The teacher sidebar no longer has Attendance / Assessments / Gradebook; that work happens inside **My Courses**.
  - The parent sidebar is Overview · Child Performance · Profile.
- **Database:** one new additive migration, `MIGRATION_V4`, with a copy in `migrations/004_final_refinement_weighted_grading.sql`.

---

## 1. Assessment creation (teacher)

**Workflow:** My Courses → choose a course → the course page tabs are **Students · Pre-Final · Final Exam · Grades · Attendance**.

- **Pre-Final tab → Create assessment.** The form has these fields:
  - **Assessment name**: required, up to 160 characters.
  - **Description**: optional, multi-line, up to 2000 characters. It is shown to students.
  - **Maximum score**: more than 0 and at most 10 000, with up to 2 decimals.
  - **Weight (%)**: more than 0 and at most 60, with up to 2 decimals.
- **Final Exam tab → Create Final Exam.** It takes a name, a description and a maximum score. The weight is always 40 % and cannot be entered.
- **After Save:** the teacher lands directly on the grading sheet of the new assessment ("You can enter grades now").
  If the semester is still a draft, the teacher returns to the tab instead, because grading needs an open semester (unchanged rule).
- **Who can define assessments:**
  - Only the teacher currently assigned to the course, and only while the semester is not closed, the course and
    subject are not archived and the group is not deleted.
  - A draft semester is allowed, so a course can be prepared before it opens.
  - Admins do not create or edit assessments.

## 2. Pre-Final 60 % configuration

- Every tab of the grading area shows a **Grading structure** bar. For example:
  `Pre-Final: 45 / 60 allocated. 15 remaining.  Final Exam: 40%  [Incomplete — results are provisional]`
  When Pre-Final totals 60 % and a Final Exam exists, it shows **Complete — 100%**.
- **The 60 % limit:**
  - The server rejects any create or edit that would push the Pre-Final total above 60 %. The message shows what is already allocated, what remains and what was requested.
  - The course row is locked during the check, so two simultaneous saves cannot exceed 60 %.
  - The database also checks each single weight (0 < weight ≤ 60).
- **Incomplete structures:**
  - An incomplete structure (for example 45 / 60) can be saved while the course is being prepared.
  - It never produces a final course grade: results stay *provisional* (see §4).
- The **Pre-Final** tab table lists each assessment's name, description, max score, weight and graded count, plus a
  **Total Pre-Final** row. Each row has **Enter grades**, **Edit** and **Delete** actions.
- **My Courses** cards and the teacher overview show a structure badge for each course: `60% + 40%`, or for example
  `Pre-Final 45/60 · no Final`. The overview counts courses with an incomplete structure.

## 3. Final Exam 40 %

- Each course has **exactly one** Final Exam, with weight **40 %**.
  - The server enforces this: whatever weight is posted, the Final Exam is saved with 40.
  - The database enforces it too, with `CHECK (category='final' AND weight=40)` and a unique index `one_final_exam_per_offering`.
- A second Final Exam is refused with "This course already has a Final Exam. Edit it instead."
- **Editable fields:** name, description and maximum score. The weight field is shown as "40% (fixed)" and is disabled.
- **Deleting the Final Exam** (see §6) leaves the course in an incomplete state. The Final Exam tab then shows
  **Create Final Exam** again. The course itself is never deleted.

## 4. Weighted grading (single grading service: `performance.py`)

All pages and files use the same functions:
- the teacher gradebook;
- student Grades, the dashboard and the course page;
- the parent's Child Performance pages;
- alerts;
- PDF and XLSX reports;
- Class Comparison.

Templates do not calculate anything.

| Term | Definition |
|---|---|
| Contribution | `score ÷ max_score × weight` |
| **Final course grade** (points out of 100) | Sum of all contributions. It exists only when the structure is complete (Pre-Final = 60 and the Final Exam exists) **and** the student has a score for every assessment |
| **Provisional percentage** | Sum of contributions of the *graded* assessments ÷ sum of their weights × 100. Shown with the label **provisional** |
| Course percentage (charts, warnings, "average") | Final grade if it exists, otherwise the provisional percentage |
| Overall average | Mean of the course percentages. Its letter and Pass/Fail are shown only when every course is final |
| Group / class comparison | Course average = mean of the students' course percentages; group average = mean of course averages (unchanged method) |

**Worked example** (the policy example, tested in `test_performance.py` and `test_final_refinement.py`):

| Assessment | Score | Weight | Contribution |
|---|---:|---:|---:|
| Midterm 1 | 80 / 100 | 20 % | 16 |
| Midterm 2 | 90 / 100 | 20 % | 18 |
| Class Activities | 40 / 50 | 20 % | 16 |
| Final Exam | 75 / 100 | 40 % | 30 |
| **Total** | | **100 %** | **80 / 100 → B, Pass** |

Before the Final Exam is graded, the same student sees **83.33 % provisional**, calculated as (16 + 18 + 16) ÷ 60. They see no
letter and no Pass/Fail, only **In progress**.

**Missing grades vs zero:**
- A missing score is *not graded yet* and is never counted as 0.
- A teacher who wants a zero enters `0`, which counts.
- Grading sheets say "Empty fields are skipped (not graded yet — never counted as zero)".

**States shown to users:**

| State | Meaning |
|---|---|
| Final grade (points / 100) | Structure complete and every assessment graded |
| Provisional % | Some work is graded but the result is not final |
| N/A + "No grades" | Nothing graded yet |
| "Not configured" | The course only has legacy assessments without weights |

All arithmetic uses `Decimal`. Displays round to 2 decimals and strip trailing zeros (`48.33%`, `80`).

## 5. Grade entry and grade editing

- **Workflow:** course → Pre-Final / Final Exam → **Enter grades** (or the Grades tab → choose an assessment).
  - The sheet lists the enrolled students and shows the maximum score in the header (`max score 100`).
  - Type the scores, then click **Save grades**.
- **Batch entry is all-or-nothing:**
  - Scores must be numeric, 0 … max, with up to 2 decimals (a comma is accepted).
  - Any invalid value saves nothing.
- **Correcting a saved score:** reopen the assessment and use **Edit grade** on the student.
  - Optimistic locking applies: a stale version is refused.
  - An optional reason can be given.
  - Every change goes to `grade_revisions` and is visible under **History**.
- **Editing assessments after grades exist** (name, description, max score, weight) is allowed:
  - **Lower maximum:** if any saved score is above the new maximum, the update is **blocked**. The message names the students
    and scores (e.g. `Maximum score not changed: 1 saved score(s) are above 90 (Bob O'Neil: 95)`). Nothing is clamped or deleted.
  - **Weight change:** re-validated against the 60 % limit.
  - **History:** every change is written to the new `assessment_revisions` table (e.g. `Max score: 100 → 120; Weight: 20% → 25%`)
    and to the activity log. The admin's assessment details page shows the history.
  - **Results:** they are computed on every request, so percentages, contributions, final grades, warnings, charts, reports
    and comparisons reflect the change immediately.
- **Permissions (unchanged):**
  - Only the assigned teacher can enter or edit grades, and only while the semester is open.
  - Other teachers get 403, and admins do not grade.

## 6. Assessment deletion (permanent)

- **Who can delete:**
  - **Teachers:** the **Delete** (bin) button on each Pre-Final row and on the Final Exam, only in courses they are currently
    assigned to and only while the course is editable.
  - **Admins:** Admin → Assessments, or the assessment details page, in any course (closed semesters included).
- **The confirmation dialog** shows the assessment name and its current number of grades:
  > Are you sure you want to permanently delete **Midterm 1**? This assessment contains **25** student grade(s). Deleting it will
  > permanently remove the assessment, all of those grades and their change history from the database. **This action cannot be undone.**
  > [Cancel] [Delete Permanently]
- **The server does not trust the dialog.** `POST /academic/assessment/delete` runs these steps in **one PostgreSQL transaction**:
  1. Checks CSRF.
  2. Rechecks authorization: admin, or the assigned teacher on an editable course.
  3. Locks the course and assessment rows.
  4. Requires `confirm=delete`.
  5. Recounts the grades. If the count differs from the number shown in the dialog, nothing is deleted ("now has N grade(s), not M … confirm again").
  6. Deletes the `grade_revisions` of those grades, then the `grades`, then the `assessment_revisions`, then the `assessments` row.
  7. Writes an audit entry (`assessment.deleted`, with name, course and counts).

  Any error rolls back everything. Attendance, courses and users are never touched.
- **No soft delete:** there is no archive or recovery for deleted assessments. Statistics recalculate on the next request.

## 7. Permanent user deletion (admin)

**Where:** Admin → Users → Actions → **Delete user…**. This opens a confirmation page (`/admin/users/{id}/delete`) built
from the **current** database state. It shows:
- the user's name, email, user ID and role;
- what will be **permanently deleted** with the account;
- what is **kept**, with only the reference to the user removed;
- any **blocking reason**.

**[Cancel]** and **[Delete Permanently]** are offered only when nothing blocks the deletion.

**Policy** (`user_deletion.py`): every foreign key to `users(id)` is classified.

| Kind | What happens | Tables |
|---|---|---|
| Owned by the person | **Deleted** | profile, codes, the student's invitations, parent–child links, group memberships, join requests, the student's **own** grades with their revisions, the student's **own** attendance records with their revisions, the login-throttle entry |
| Shared academic history | **Kept**, reference set to NULL | grades entered for other students (`created_by`/`updated_by`), grade revisions they made, assessments created or edited, attendance lessons and records taken, teacher-assignment history, invitations used, past courses (shown as "No teacher"), activity-log entries (`actor_id`) |

Courses, subjects, groups, other students' grades and attendance are never deleted.

**Blocked, with the exact reason shown:**
- **Your own account:** deleting the account you are logged in with is refused.
- **The last active administrator** cannot be deleted.
- **A teacher still assigned to an active course** in an open or draft semester is blocked, with the course list. Reassign
  the courses first (Teachers → Replace teacher) so no running course is left without a teacher. After the semester is
  closed, the teacher can be deleted and their past courses keep all grades.
- **An unknown reference:** before deleting, the code reads the PostgreSQL catalog for *all* foreign keys to `users`. If a table
  is not covered by the policy (for example a future table), the deletion is refused and the table and column are named.

**Safety:**
- **Transaction and checks:** the POST re-runs the whole plan inside one transaction with the user row locked, then checks CSRF and admin role.
- **Fingerprint:** it requires a fingerprint of the counts shown on the confirmation page. If anything changed since then (e.g. a new
  grade), nothing is deleted and the admin is asked to review again.
- **Integrity:** foreign keys stay enabled throughout. A test checks that no reference to the deleted id remains in any table.
- **Afterwards:**
  - The user disappears from Users.
  - Their sessions stop working at once, because sessions are signed cookies holding the user id and that id no longer exists.
  - They cannot log in.
  - The activity log records `user.deleted` with name, email, role and counts.
- **Unchanged:** Block / Unblock, approve/reject/revoke teacher and change role still work as before.

## 8. Pass/Fail rules and letters

| Course grade | Letter | Result |
|---|---|---|
| ≥ 90 | A | Pass |
| ≥ 80 | B | Pass |
| ≥ 70 | C | Pass |
| ≥ 60 | D | Pass |
| ≥ 50 | **E** | Pass |
| < 50 | F | Fail |

- **Pass threshold:** Pass at **50 % or more** (49.99 → Fail, 50.00 → Pass, 79 → Pass).
- **The new letter E (50–59.99)** keeps letters consistent with Pass: a student can never be both "Pass" and "F".
- **When it is shown:** letter and Pass/Fail appear **only for a final course grade**. A provisional result shows "In progress".
- **Low-performance warning (US17):** stays separate, with the course percentage **strictly below 60 %**:
  - 49 → Fail + warning
  - 55 → Pass + warning
  - 60 → no warning

  During the semester the warning uses the provisional percentage, and its text says "current (provisional) result".
- **Attendance:** rules are unchanged. Present / Absent / Excused, with Excused excluded; N/A when nothing counts; parent warning below 80 %.

## 9. Updated navigation

| Role | Sidebar |
|---|---|
| Admin | Overview · Courses · Groups · Semesters · Teachers · Assessments · Reports · Users · Activity log (the Assessments approval badge was removed) |
| Teacher | Overview · My Courses · Reports · Class Comparison · Profile |
| Student | unchanged: Overview · My Courses · Grades · Attendance · My Group · Profile |
| Parent | Overview · Child Performance · Profile (tabs Courses · Grades · Attendance · Grade history unchanged) |

- **Old teacher pages:** `/academic/teacher/attendance`, `/academic/teacher/assessments` and `/academic/teacher/gradebook` still work;
  they are just not in the sidebar.
- **Old course links:** `?tab=assessments` links open the Pre-Final tab.
- **Admin → Assessments** now lists all assessments with:
  - course, teacher, name, category, max score, weight and number of grades;
  - **View details** and **Delete**;
  - category tabs (All / Pre-Final / Final Exam / Needs setup), search and a semester filter.

  The details page (`/academic/assessment/{id}`) shows the definition, every grade with percentage and weighted points,
  and the edit history.
- **Public homepage:** the demonstration card (`MATH101 · Calculus I`, fake scores, "Awaiting approval") was replaced by a neutral
  "What you get" list in the same card, in EN and RU. The layout, colours, navigation and buttons are unchanged.
  No database data was touched.

## 10. Database migration (`MIGRATION_V4`)

Additive and idempotent, and registered in `academic.migrate()`. A copy is in `migrations/004_final_refinement_weighted_grading.sql`.
Earlier migrations are unchanged.

| Change | Purpose |
|---|---|
| `assessments.category TEXT` (`prefinal` / `final` / NULL) + CHECK | Assessment category; NULL = created before weighted grading ("needs setup") |
| `assessments.description TEXT DEFAULT ''` | Description |
| `assessments.weight NUMERIC(5,2)` + CHECK (NULL-safe): category NULL ⇔ weight NULL; final ⇒ 40; prefinal ⇒ 0 < w ≤ 60 | Weight |
| `assessments.updated_by` → users | Edit tracking |
| `assessment_revisions(id, assessment_id, editor_id, edited_at, changes)` | Assessment edit history |
| Unique index `one_final_exam_per_offering ON assessments(offering_id) WHERE category='final'` | One Final Exam per course |
| `ALTER COLUMN status SET DEFAULT 'approved'` | Approval retired; the legacy column is kept but never read |

**Conversion of existing assessments:**
- **Nothing is deleted, renamed or recalculated in place.** No migration statement deletes, drops or truncates anything.
  - A database created by the previous release was upgraded twice; its assessment rows (id, status, title), grades and
    grade revisions were identical before and after.
  - The automated migration test also compares users, parent links, invitations, grades and revisions.
- **Status:** old approval values (`draft`, `pending`, `rejected`, `approved`, plus reviewer and notes) remain as historical
  data, but no code reads them. All existing assessments are visible and gradable.
- **No invented weights:** existing assessments get **category NULL / weight NULL**. Old `exam` items are *not*
  automatically turned into a Final Exam.
- **Teacher configuration:** they appear in the course's **Pre-Final** tab under **Needs setup**, with their former type. The
  assigned teacher clicks **Configure** and chooses **Pre-Final + weight** or **Final Exam** (if the course has none yet).
  The configuration is recorded in `assessment_revisions`.
- **Effect on results:** until they are configured, they are listed (with their scores) but do not count. A course with only such items shows
  **N/A / Not configured**, never a misleading final grade.
- **Closed semesters:** to configure assessments of a closed semester, the admin can **Reopen** it (Semesters), let the
  teacher configure, then close it again.

### Upgrade an existing installation (macOS)

1. Back up:
   ```bash
   pg_dump -h localhost -U smarttrack_user -F c -f ~/smarttrack_before_final_refinement.dump smarttrack_db
   ```
2. Unpack the new ZIP over the project folder:
   ```bash
   cd ~/Documents/"SmartTrack_Upgrade 2"
   ```
   ```bash
   unzip -o ~/Downloads/SmartTrack_final_refinement.zip
   ```
   macOS saves repeated downloads as `name (1).zip`, so check the file name.
3. Load the settings and upgrade the schema (safe to run more than once):
   ```bash
   source start-env.sh
   ```
   ```bash
   /usr/bin/python3 app.py init-db
   ```
4. Start the app:
   ```bash
   /usr/bin/python3 -m uvicorn app:app --reload
   ```
   Open http://127.0.0.1:8000.

To restore the backup if needed:
```bash
pg_restore -h localhost -U smarttrack_user -d smarttrack_db --clean --if-exists ~/smarttrack_before_final_refinement.dump
```

No new Python packages are needed; `requirements.txt` is unchanged.

## 11. Files

**New**
- `user_deletion.py`: user-deletion policy, plan and execution.
- `migrations/004_final_refinement_weighted_grading.sql`.
- `templates/academic_assessment.html`: assessment details.
- `templates/admin_user_delete.html`: user deletion confirmation.
- `templates/_delete_assessment.html`: shared delete dialog.
- `tests/test_final_refinement.py`: 16 tests.
- This file and `FINAL_REFINEMENT_QA_REPORT.md`.

**Modified**
- **Grading:** `performance.py` (weighted grading service, letters, Pass ≥ 50).
- **Routes:**
  - `academic.py`: V4 migration; create, update, configure, delete and details for assessments; new admin list; course page; queries without approval.
  - `app.py`: user-deletion routes, sidebar counters, `category` filter, schema check.
  - `insights.py`: policy text.
- **Reports:** `reports.py` (final/provisional grade, category, weight and points columns).
- **Styles:** `static/style.css` (structure bar, wrapping assessment picker).
- **Templates:** `academic_offering.html`, `academic_assessments.html`, `admin_users.html`, `app.html`, `home.html`,
  `dashboard.html`, `academic_home.html`, `academic_admin.html`, `teacher_assessments.html`, `academic_parent.html`,
  `academic_mygrades.html`, `academic_history.html`, `teacher_compare.html`, `_perf.html`.
- **Tests:** `test_integration.py`, `test_us13_21.py`, `test_ui.py`, `test_performance.py`, `test_academic.py`,
  `test_setup_flow.py` and `conftest.py`, updated to the new rules; the approval tests became no-approval tests.

## 12. Manual verification checklist

1. **Homepage:** `/` (EN and RU) shows no MATH101 / Calculus / fake scores. The layout and buttons are as before.
2. **Teacher sidebar:** log in as a teacher. The sidebar is Overview · My Courses · Reports · Class Comparison · Profile.
3. **Pre-Final setup:** My Courses → course → **Pre-Final**.
   1. Create Midterm 1 (100, 20 %), Midterm 2 (100, 20 %) and Class Activities (50, 20 %).
   2. The bar shows 60 / 60.
   3. **Create assessment** is disabled.
   4. A 4th assessment with weight 1 is refused.
4. **Final Exam:** create the Final Exam (100). The weight shows "40% (fixed)". A second Final Exam is refused.
5. **Grade entry:** after each Save you land on the grading sheet. Enter scores 80 / 90 / 40 / 75 for one student.
   - The **Grades** tab shows **80 / 100, Pass**.
   - A student missing the Final shows *provisional* and **In progress**.
6. **Edit an assessment:** change Midterm 1's maximum to a value below a saved score; it is refused with the student's name.
   Change a weight; the results update. Edit a grade with a reason; History shows it.
7. **Delete as teacher:** delete an assessment. The dialog shows the right grade count; after deletion the grades are gone and the averages change.
   Delete the Final Exam; **Create Final Exam** appears again.
8. **Admin → Assessments:** the list, filters, View details and Delete work. There are no Approve / Reject / Pending items anywhere.
9. **Admin → Users → Delete user…:**
   1. On a student: the summary lists their grades and attendance; Delete Permanently removes them.
   2. That user can no longer log in. Other students' data is unchanged.
   3. Your own admin account and a teacher with an active course show a blocking reason.
10. **Student views:** Grades / Dashboard / course page show weighted results, provisional labels, letters only for final grades,
    and the warning below 60 %.
11. **Parent:** the sidebar is Overview · Child Performance · Profile. The Attendance tab and attendance warnings still work.
12. **Reports and comparison:** Reports → PDF and Excel show "Course grade" (final/provisional), category, weight and points.
    Class Comparison still works.
13. **Regression:** registration, login, email codes, forgot/reset password, teacher approval, groups, semesters, course
    assignment, attendance recording and editing, parent invite and unlink.
