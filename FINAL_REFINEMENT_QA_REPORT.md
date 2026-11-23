# SmartTrack final refinement — QA report

Everything below was actually executed in the development container. Nothing was run on the owner's Mac or real database.

**Environment:**
- Linux container with Python 3.9.25 (the same major/minor as the owner's `/usr/bin/python3` 3.9.6).
- The packages from the unchanged `requirements.txt`.
- PostgreSQL 16 in a disposable cluster. The test database was named `smarttrack_test`, and a separate `smarttrack_demo` was used for the browser check.

## 1. Automated test suite

| Run | Result |
|---|---|
| Baseline before any change (previous release) | **107 passed** |
| Final code, with `SMARTTRACK_TEST_DATABASE_URL` (run 3 times) | **132 passed**, 0 failed, 0 skipped (each run ≈ 76–82 s) |
| Final code, without a test database | **63 passed, 69 skipped** (DB tests skip by design) |

| File | Tests | Needs DB | Notes |
|---|---:|---|---|
| `test_basic.py` | 5 | no | unchanged |
| `test_academic.py` | 19 | no | SQL-copy check extended to V3 and V4 (no DROP / TRUNCATE / DELETE in migrations) |
| `test_setup_flow.py` | 5 | no | asserts that the 3 removed teacher links are **absent** from the sidebar |
| `test_performance.py` | 28 | no | weighted grading, provisional vs final, missing ≠ zero, 49.99/50 and 59.99/60 boundaries, letters A–E/F, PDF/XLSX builders |
| `test_integration.py` | 23 | yes | US10–12 workflows. Approval tests rewritten as no-approval tests. The migration test now also checks V4 (legacy assessments untouched, NULL-safe weight CHECK, one-Final unique index) |
| `test_ui.py` | 21 | partly | sidebar per role updated. Crawls every link for every role; every POST form targets a real route; all CSS classes defined |
| `test_us13_21.py` | 15 | yes | US13–21 acceptance, updated to weighted rules |
| `test_final_refinement.py` | 16 | partly | new: see §2 |
| **Total** | **132** | | |

### Tests changed because a rule changed (no coverage removed)

- **Assessment approval:**
  - `test_assessment_approval_workflow` became `test_assessment_workflow_without_approval`. It checks that grading works immediately,
    that no approval UI is shown and that invalid definitions are rejected.
  - The `approved_assessment()` helpers now create a ready-to-grade Pre-Final assessment.
  - The acceptance scenario's "admin approval" step was replaced by "no approval step".
- **Letters and Pass/Fail** (`test_performance.py`): the scale is now A–E pass, F < 50, and the test asserts that a student is never Pass and F at once.
- **US14 / US16 / US20 expectations:**
  - The numbers stay the same where equal weights reproduce them.
  - Letters and Pass are now asserted only after the result is final.
  - The legacy (uncategorized) assessment shows no result until it is configured.
  - The XLSX columns gained Grade status, Weight and Weighted points.
- **Sidebar and dashboards:** the teacher sidebar is updated, and the "Awaiting approval" stat became "Incomplete grading structure".
- **Flaky test fixed:** `test_student_sees_only_own_grades` asserted that the digits `37` (a score) did not occur on the page.
  It failed whenever the page's timestamp contained minute `:37`. This was the intermittent failure noted in the handoff.
  It now compares rendered score cells.

## 2. New tests (`tests/test_final_refinement.py`) — requirement coverage

| Requirement | Test(s) | Result |
|---|---|---|
| Public MATH101 / Calculus demo removed (EN and RU) | `test_public_homepage_has_no_demo_course` | pass |
| No approval UI or route in templates | `test_no_approval_ui_left_in_templates` | pass |
| Teacher sidebar without Attendance / Assessments / Gradebook; parent sidebar without Attendance | `test_sidebars_without_redundant_links`, `test_teacher_navigation_and_parent_attendance_tab` | pass |
| Create without approval, grade immediately, edit after save and after grades exist, change max score, change weight, revision history, grade-edit history | `test_teacher_creates_and_grades_immediately_then_edits` | pass |
| Unauthorized teacher / student / parent / admin cannot create, edit or delete; CSRF required | `test_unauthorized_teacher_cannot_create_edit_delete_or_view` | pass |
| Pre-Final ≤ 60 %, invalid weights, Final always 40 %, only one Final | `test_prefinal_limit_and_single_final_exam` | pass |
| Weighted maths (policy example 80/100), provisional state, missing ≠ 0, results identical in gradebook / student / parent / dashboard, updates after weight, score and max changes | `test_weighted_results_everywhere_and_updates_after_changes` | pass |
| 49.99 Fail + F + warning; 55 Pass + E + warning; 50 Pass; 60 no warning (through the app) | `test_pass_fail_boundaries_and_warning_through_the_app` | pass |
| Legacy assessment: needs setup, not a misleading result, teacher configures it | `test_legacy_assessment_is_configured_by_the_teacher` | pass |
| Teacher deletes: confirmation shows the right count, stale count refused, grades + revisions + edit history removed from PostgreSQL, attendance and unrelated grades intact, stats recalculated, Final deletion leaves an incomplete state | `test_teacher_deletes_assessment_with_grades_and_history` | pass |
| Admin list / details / delete; admin may delete in a closed semester, teacher may not | `test_admin_lists_views_and_deletes_any_assessment` | pass |
| Admin deletes student and parent; no FK reference to the id remains anywhere; old session dead; login fails; others intact | `test_admin_deletes_student_and_parent_permanently` | pass |
| Teacher with an active course is blocked; after the semester closes, deletion detaches history and keeps grades | `test_teacher_deletion_rules_and_blockers` | pass |
| Self-deletion and last admin blocked; non-admins 403; forged CSRF 403; stale confirmation refused | `test_admin_cannot_delete_self_last_admin_or_be_deleted_by_others` | pass |
| Unknown future FK to users blocks deletion with the table name | `test_unknown_foreign_key_blocks_user_deletion` | pass |
| Parent Attendance tab and attendance warning still work | `test_teacher_navigation_and_parent_attendance_tab` | pass |

## 3. Database upgrade check (manual, executed)

1. Created a fresh database with the **previous release's** code (`app.py init-db`, US13–21 schema).
2. Inserted assessments with status `approved`, `pending` and `rejected`, plus a grade and a grade revision.
3. Ran the **new** `app.py init-db` twice.

**Result:**
- The assessment rows (id, status, title), the grades and the grade revisions were identical before and after.
- The new columns are NULL (`category` and `weight`, meaning needs setup).
- The `status` default is now `'approved'`.
- Both runs printed "PostgreSQL tables are ready."

## 4. Browser check (Playwright / Chromium against uvicorn on the demo database)

- **Pages screenshotted at 1360 px and 390 px:**
  - teacher: Pre-Final, Final Exam, Grades overview and grading sheet;
  - admin: Assessments, assessment details, user delete (allowed and blocked), Users;
  - student: Grades, Dashboard and course;
  - parent: Child Performance;
  - the public homepage.
- **Result:** **No JavaScript errors.**
  - Horizontal overflow was found at 390 px on the Grades tab (the assessment picker could not wrap). It was fixed (`.segmented` wraps) and re-checked: no page overflows.
- **Real clicks:**
  1. Opened the delete dialog. It showed "Midterm 1 … 2 student grade(s) … cannot be undone".
  2. **Delete Permanently** worked, with the flash "Midterm 1 and 2 grade(s) were permanently deleted".
  3. Created "Midterm 3" through the dialog and landed on the grading sheet.
  4. Saved a grade ("1 grade(s) saved").
  5. With 60 % allocated, **Create assessment** is disabled.
- **Policy example:** the student Grades page shows Midterm 1/2, Class Activities and the Final Exam with contributions 16 / 18 / 16 / 30 and the course grade **80 / 100, B, Pass**.

## 5. Not run / limitations

- **Not run** on the owner's macOS machine, with the owner's real PostgreSQL 17 database, or with real SMTP email.
  SMTP code was not modified.
- **Not run** in Safari or Firefox; only Chromium was tested.
- **Deleted users and audit history:** activity-log entries by a deleted user are kept with the actor removed (shown without a name).
  The `user.deleted` audit entry records their name and email.
- **Sessions:** they are signed cookies. A deleted account's cookie still decodes, but the server finds no user and treats it as logged out.
- **Language:** pages added since US10 remain English-only (unchanged limitation).
