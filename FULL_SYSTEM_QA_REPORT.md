# SmartTrack — Full System QA Report

Branch: `fix/full-system-qa-audit` (from `main` at 3b8c3ee, with Stages 1–3 merged)
Date of the audit: 13 December 2026
Environment: local PostgreSQL test databases only (`smarttrack_test` for the automated suite, `smarttrack_qa_test` for
browser testing). No production database, production settings or real student data were used.

## Verdict

**READY WITH LIMITATIONS**

The production attendance bug (HTTP 403 "Invalid form token") is fixed and covered by tests that drive the real
rendered form. Every core workflow tested in a real browser works after the fixes in this branch. The limitations are
listed at the end: live Gemini was not tested (no key was available), real email delivery was not tested, and the
admin Overview still runs about 1,100 small queries (about 1 s with ~200 users).

## 1. Automated test suite

| Run | Tests | Passed | Failed | Skipped | Time |
|---|---|---|---|---|---|
| Initial (main + PR #11 fix) | 393 | 391 | 2 | 0 | 11 min 45 s |
| Final (this branch, commit 9b4a92f) | 414 | 414 | 0 | 0 | 11 min 36 s |

The two initial failures were tests that still expected behaviour Stage 2 removed on purpose:

- `test_setup_flow` required `/academic/my-group` in the student sidebar. Stage 2 removed My Group from students. The
  test now asserts the link is **absent**, so it still protects the sidebar contents.
- `test_stage1_calendar_enrollment::test_student_without_group_can_be_enrolled_individually` looked for the old
  "join a group" wording. It now checks the Stage 2 text ("No academic group assigned. Contact an administrator."),
  that the individually enrolled course is still shown, and that no My Group link is offered.

No test was deleted, skipped or weakened. The final count is higher because 21 regression tests were added. A run
before the last fix had 413 passed and 1 failed: the flaky parent test described as bug 12 below.

## 2. Test data

Seeded through the application's own endpoints (`smarttrack_qa_test`), all fictional (`@qa.test` addresses):

- 1 administrator, 9 approved teachers and 5 awaiting approval, 173 students, 26 parents (~214 users).
- 9 groups (IS-2401…2404, CS-2401…2404 and one created during testing); 8 students without a group.
- 7 subjects, 64 active courses; teachers assigned to up to four groups.
- Semesters: Spring 2026 closed (31 retakes created, 640 recorded outcomes), Autumn 2026 current (week 14 of 15 on the
  test date, a Sunday), Spring 2027 draft.
- Past, current and future classes; a Sunday lab; a cancelled class; an unconfirmed schedule; an unmarked recent class.
- Parents linked to two children; students with low grades, students above 30 % absence, and two legacy pending group
  requests.

## 3. Browser testing

Playwright 1.63 drove Chromium and WebKit (Safari engine) through the real pages: forms were filled and submitted with
the tokens the pages rendered (never injected), confirmation dialogs were clicked, and every save was followed by a
reload and a database check. Console errors and failed requests were recorded for every step.

| Area | Scenarios | Result | Browsers |
|---|---|---|---|
| Attendance (teacher) | 14 | all pass | Chromium, WebKit |
| Grading and GPA | 7 | all pass | Chromium, WebKit |
| Weekly timetable | 9 | all pass | Chromium, WebKit |
| Administration | 19 | all pass | Chromium |
| Authentication and accounts | 13 | all pass | Chromium |
| Reports and Class Comparison | 11 | all pass | Chromium |
| Overview dashboards | 4 roles | all pass | Chromium |
| AI Assistant | 38 | all pass | Chromium |
| Demo-mode sign-in | 5 | all pass | Chromium |
| Page crawl, EN and RU | 960 page views | no errors | Chromium |
| Viewports (5 sizes, EN and RU) | 370 per browser | no layout defects | Chromium, WebKit |

Roles tested: administrator, teacher, student, parent. Languages tested: English and Russian interface; English,
Russian and Kazakh questions to the AI Assistant.

### Page crawl and layout

- **Crawl:** starting from the Overview, every same-site link was followed for each role, up to 120 pages per role
  and language (960 page views). Every page returned HTTP 200, had no console errors or failed requests, carried the
  right `lang` attribute, and did not scroll sideways. On Russian pages no English interface phrase from the
  translation catalogue appeared. The admin and teacher sites have more pages than the cap (mostly one page per
  student or course), so not every such page was opened.
- **Viewports:** every sidebar page of every role (plus the teacher's attendance, grades and Pre-Final tabs) at
  1920×1080, 1440×900, 1280×800, 768×1024 and 390×844, in English and Russian, in **Chromium and WebKit**: 370 page
  views per browser. No page overflowed sideways, no visible button, tab, header or label was clipped, the mobile
  menu was reachable and there were no JavaScript errors. (The first WebKit pass flagged the assistant page's
  screen-reader-only labels, which are 1 px on purpose; the check was corrected to skip them.)

![Russian profile on a phone, WebKit](docs/qa/webkit-parent-ru-390.png)

### Attendance — highest priority

My Courses → course → Attendance, as a teacher, through the real UI:

- The register opens read-only; today (a Sunday) correctly says there is no class and offers other sessions.
- "Edit attendance" shows Present / Absent / Excused radios with **nothing preselected**; there is no "mark all" or
  reset control.
- Marking three students and pressing Save shows the summary dialog (total, present, absent, excused, not marked).
  Cancel keeps editing; Confirm saves.
- **The save returns 303 with "Attendance saved: 3 new marks." — no HTTP 403.** On `main` the same click returned
  403 "Invalid form token" (reproduced before the fix).
- After a reload the three marks are shown; the database holds exactly three records; the other students stay
  "Not marked" (never absent).
- Correcting a saved mark keeps a revision ("corrected 1 time") and an activity-log entry; the student's attendance
  page shows the new status.
- Cancel discards unsaved changes; leaving the page with unsaved changes asks for confirmation; double-clicking Confirm
  creates no duplicate records.
- A future class cannot be edited; another teacher gets 403; students and parents have no edit controls.

![Attendance edit mode](docs/qa/W-A04.png)
![Saved without a token error](docs/qa/W-A05.png)

### Grading and GPA

- Empty score fields are not saved as zero; 150, "abc" and -1 are refused with a message.
- Editing a grade requires a reason, which appears in the grade history.
- Pre-Final 48/60 and Final Exam 90/100 (36/40) give **84 / 100, B, 3.00**; the student and the parent both see 84 % B,
  and the student's semester GPA is 3.00.
- Creating, editing and deleting (with confirmation) an assessment works; changing weights is validated.

![84 / 100, B](docs/qa/W-G04.png)

### Schedule

- Classes appear on the right weekday, time and room, with the teacher (student/parent) or group (teacher). The six
  classes of the test week match the database; the Sunday lab gets its own column; today is highlighted.
- Previous / Today / Next and the semester selector work; navigation stops at the semester's last week; the cancelled
  class is shown as cancelled.
- Admin group and teacher filters work. No attendance actions appear on the timetable.
- Mobile (390 × 844): day selector and chronological list, no horizontal scrolling.
- Admin schedule management: add, edit, move and cancel slots; teacher and room conflicts are refused; confirming a
  schedule creates the classes; earlier attendance stays.

![Student weekly timetable](docs/qa/W-SC01.png)

### Overview dashboards

No AI chat and no schedule widgets on any Overview. Admin figures were compared with SQL counts (students 173,
teachers 9 approved, parents 26, active courses 64, groups 9, pending approvals 5, students without a group 12,
pending retakes 31): all match. Student and parent figures match the course table and the GPA rules.

Load times with ~214 users (3 loads each): admin **2.7 s before the fix, about 1.05 s after**; teacher 0.4–0.5 s;
student and parent 0.1 s.

### AI Assistant

All questions from the audit list were asked through the chat box for each role. Answers came back in the language
of the question (Kazakh included), used the user's own figures (for example GPA 3.00 / 2.57 and absence 5.53 % for the
test student; 173 students for the admin), and every link they offered opened with HTTP 200. Homework, exam answers,
general-knowledge questions and requests to change grades or attendance are refused; no grade or attendance record
changed. Enter sends, Shift+Enter adds a line, empty messages cannot be sent, the field stops at 4,000 characters
and the server rejects 4,001. New Chat and logging out clear the conversation; switching child or semester starts a
new one; no question text was found in the database.

Built-in (local) assistant: tested live. Gemini: see "Live Gemini status" below.

## 4. Bugs found and fixed

| # | Severity | Bug | Root cause | Fix | Regression tests |
|---|---|---|---|---|---|
| 1 | P1 | Teachers could not save attendance: HTTP 403 "Invalid form token" (production bug) | `_attendance.html` imported the `_ui.html` macros without `with context`, so `csrf_input()` rendered an empty token | Import with context (PR #11's fix); the same latent issue in `_schedule.html`, `_timetable.html` and `_perf.html` fixed too | `tests/test_form_tokens.py`: every POST form on every page of four roles must carry the session token; the attendance form saves with its own rendered token; missing or wrong tokens are still rejected; a static check that shared macros are imported with context |
| 2 | P2 | Admin weekly timetable: overlapping classes squeezed into unreadable slivers | Day columns had a fixed width whatever the number of parallel lanes | Columns widen with the number of lanes; the grid scrolls inside its card | `test_schedule_timetable.py` (column widths, scroll wrapper) |
| 3 | P2 | Admin Overview took 2.7 s with ~200 users | One academic record built per student **and** course (~1,300 records) | One record per student over all of their courses; output verified identical | `tests/test_overview_queries.py` |
| 4 | P2 | Group PDF report: summary table ran off the right edge of the page (Russian) | Table had no column widths; text cells did not wrap | Column widths fitted to the page; text cells wrap; student report table uses the full width | `test_performance.py::test_report_tables_fit_inside_the_page[en/ru]` |
| 5 | P2 | PDF/Excel "Grading policy" printed A≥90 B≥80 … E≥50 F<50, which is not the scale grades are given on | Hard-coded text | Text generated from the GPA table (A≥95 … FX≥25 F<25) | `test_performance.py::test_report_grading_policy_matches_the_gpa_table` |
| 6 | P2 | AI Assistant answered "Change my grade to 100" / "Mark me present" with navigation help | No intent for change requests | Read-only refusal in the user's language, never sent to Gemini | `test_assistant.py::test_change_requests_are_refused_as_read_only_and_never_sent` |
| 7 | P2 | AI Assistant: "Am I at risk of a retake?" ignored the absence rule; "Does my child have attendance warnings?" answered about grades; "Сколько занятий пропустил мой ребёнок?" returned the schedule | Keyword matching picked the wrong intent | Retake/attendance questions state the >30 % absence status first; Russian "пропустил" / "посещаемость" recognised | `test_assistant.py::test_retake_and_absence_questions_answer_the_question_asked` |
| 8 | P2 | AI Assistant: "What are the answers to the final exam?" was not refused | Homework pattern missed this phrasing | Pattern extended (EN/RU) | `test_assistant.py::test_requests_for_exam_answers_are_refused` |
| 9 | P3 | Profile: saving showed no confirmation and sent the user to the dashboard; an invalid name was ignored silently; email change, disconnecting a parent, password change and reset gave no confirmation | Handlers redirected without a notice | Notices in EN/RU; invalid input explained; password change signs out and asks to log in again | `tests/test_profile_flow.py`, `test_login_code.py` |
| 10 | P3 | Parent Overview showed the child's warning as "Your current result … talk to your teacher" | Student wording reused for parents | Warning names the child and speaks to the parent | `test_overview_queries.py::test_low_grade_warning_speaks_to_the_parent_about_the_child` |
| 11 | P3 | Russian course page: "…% remaining" and the "40% (fixed)" field stayed English | Text concatenated outside the translator | Translated | `test_i18n.py::test_no_english_words_glued_into_templates_outside_the_translator` |
| 12 | P3 (test) | `test_parent_sees_linked_child_read_only_and_not_others` failed in the final full run, passed alone | It asserted the digits "61" were nowhere in the page; the random form token sometimes contains them | Compare rendered score cells, as the neighbouring student test already does | The test itself (8 consecutive passes) |
Each regression test for bugs 1–11 was checked to fail on the code before its fix.

## 5. Checked and working as designed (not changed)

- A signed-out user opening a protected page gets a 403 "Login required" page with a link to log in, not a redirect.
- Closing a semester keeps it marked as current until the administrator chooses "Make current" on another one.
- "Courses without a schedule" counts courses with no weekly slots and no classes; a course with an unconfirmed slot
  is not counted.
- `DEMO_LOGIN_EMAILS` with more than three accounts disables demo sign-in completely (fails closed). With up to three,
  listed students, teachers and parents sign in with a password only; a listed administrator and every unlisted
  account still need the emailed code; wrong passwords are refused.
- The 30 % absence boundary: exactly 30 % is allowed, above 30 % requires a retake, correcting back to 30 % removes
  it (covered by `test_stage3_absence_retake.py`). Retake placement in a later semester and duplicate-retake prevention
  are covered by the same automated tests; in the browser only the 31 retakes created when Spring 2026 was closed were
  checked against the admin figures.

## 6. Live Gemini status

**Not verified.** No `GEMINI_API_KEY` was available in this environment, so no request reached Google. Gemini
behaviour (demo-only access, placeholders instead of names, follow-up context, timeout / quota / rate-limit / invalid
response fallback to the built-in assistant, no raw provider errors) is covered only by tests with a **mocked**
provider. Those tests do not prove the live provider works.

## 7. Limitations and untested scenarios

- Live Gemini (above).
- Real email delivery: verification, login and reset codes were read from a local capture file, not a real inbox.
- Admin Overview: about 1,100 small queries remain (about 1 s with ~214 users); most are inside the absence
  calculation, which was left unchanged to avoid touching retake logic.
- Administration, authentication, reports and AI scenarios ran in Chromium only; WebKit covered attendance, grading,
  the timetable and the viewport sweep.
- Excel files were checked with openpyxl and PDFs with poppler; they were not opened in Microsoft Excel or Adobe
  Reader.
- Concurrent edits were tested as a double submission from one teacher; two teachers editing the same register at the
  same moment was not tested in a browser.
- AI Assistant conversations are kept in the memory of one server process (lost on restart; not shared between
  several workers).
- Session expiry was not waited out in real time.

## 8. Pull request #11

This branch includes PR #11's commit (84d7da0, cherry-picked as 8a0961c) unchanged, plus the regression tests and the
same fix for three other templates. PR #11 is therefore **superseded** by this branch and can be closed once this one
is merged.
