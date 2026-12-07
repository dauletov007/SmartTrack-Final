# SmartTrack — US13–US21 QA report

**Environment where tests were executed:**
- Linux container with Python 3.9.25 (same major/minor as the target macOS Python 3.9.6), FastAPI 0.128.8, psycopg 3.2,
  reportlab 4.5.1 and openpyxl 3.1.5.
- PostgreSQL 16.15, using a disposable `smarttrack_test` database (database tests refuse any database whose name lacks "test").
- Chromium via Playwright for browser checks, and LibreOffice / poppler to open the generated files.

**Not executed:** nothing was run on the user's Mac or against the user's real `smarttrack_db`.

## Summary of automated results (final code)

| Suite | Result |
|---|---|
| Full suite with test database (`tests/`, 106 tests: 73 earlier US1–12/UI + 33 new) | **106 passed, 0 failed** |
| Full suite without a database | **51 passed, 55 skipped** (database tests skip by design) |
| New US13–US21 tests (`test_us13_21.py` 14 + `test_performance.py` 19) | **33 passed** |
| Repeat runs of the full suite | 10 full runs during development: 9 × 106 passed; **1 run had 1 failure** whose name was not captured, and it did not reproduce in the 9 later runs (see "Open issues") |

Browser checks (Chromium, real uvicorn server, seeded database):
- **Attendance form:** saving, then editing via the radio buttons, updated the same lesson (7 → 8 lessons, not 9), and the student saw the new status.
- **Screens and layout:** every new screen was screenshotted for each role at 1360 px and 390 px, with no JavaScript errors and no horizontal page overflow.
- **Report files:**
  - The group PDF has 5 pages and the student PDF 1 page; both open in poppler.
  - The XLSX opens in LibreOffice.
  - Their values match the UI (Alice: MATH101 87.33% B, CS201 72% C; Bob: MATH101 51% F, attendance 42.86%).

## Per story

### US13 — Record attendance
| Acceptance criterion | Test | Expected | Actual | Status |
|---|---|---|---|---|
| Assigned teacher records attendance; all statuses saved together | `test_us13_teacher_records_edits_without_duplicates`, browser flow | One lesson, one record per student, confirmation shown | As expected ("Attendance saved for …") | Pass |
| Reopen and edit | same test + browser | Same lesson updated, revision stored (absent → excused), audit `attendance.edited` | As expected; version 2, 1 revision | Pass |
| No duplicates on re-save | same test, DB unique constraint check in `test_us13_validation_and_permissions` | 1 session, 2 records after two saves; duplicate INSERT rejected | As expected | Pass |
| Only Present/Absent/Excused | `test_us13_validation_and_permissions` | "late" rejected by form and by DB CHECK | As expected | Pass |
| Unauthorized teacher, student, parent, admin cannot modify; CSRF | same | 403, nothing saved | As expected | Pass |
| Roster, date and semester rules | same | Non-roster 403, future date and out-of-semester rejected, closed semester read-only | As expected | Pass |
| Persists after logout/restart | same test (new login session reads saved statuses) | Saved statuses shown | As expected | Pass |
| Browser form shape (`status-<id>` radio groups) | `test_us13_browser_form_shape_is_accepted`, browser flow | Saved | As expected | Pass |

### US14 — View grades
| Criterion | Test | Expected | Actual | Status |
|---|---|---|---|---|
| Own detailed grades (subject, assessment, type, date, earned, max) | `test_us14_grades_table_filters_summary_and_isolation` | All own assessments, "Not graded" for ungraded | As expected | Pass |
| Percentages with different maxima | same + unit tests | MATH mean(90%, 50%) = 70% C; CS 90% A; overall 80% B | As expected | Pass |
| Ungraded not counted as zero | same + `test_subject_average_uses_percentages_and_ignores_ungraded` | Average unchanged by ungraded "Final" | As expected | Pass |
| Letter scale and Pass/Fail | `test_letter_scale_and_pass` (8 boundary cases) | 90→A, 89.99→B, 60→D/Pass, 59.99→F/Fail | As expected | Pass |
| Subject and semester filters | US14 test | Subject filter limits rows; unknown semester falls back safely | As expected | Pass |
| No other student's data | US14 test | Bob's 25% never shown to Alice | As expected | Pass |
| Empty state | US14 test | "not enrolled in any course" | As expected | Pass |

### US15 — View attendance
| Criterion | Test | Expected | Actual | Status |
|---|---|---|---|---|
| Own table and % per subject | `test_us15_attendance_percentages_excused_and_updates` | 4 lessons, 66.67% (2 present, 1 absent, 1 excused) | As expected | Pass |
| Excused excluded; only Excused → N/A; 0 and 100 cases | unit tests `test_attendance_formula`, `test_excused_never_counts_and_only_excused_is_na` + US15 test | 8/2/3 → 80%, (0,0) → N/A | As expected | Pass |
| Edits reflected | US15 test | 66.67% → 100% after edit | As expected | Pass |
| Unauthorized access blocked | US15 test | Other group student 403 on course tab; parent 403 on student page | As expected | Pass |

### US16 — Performance dashboard
| Criterion | Test | Expected | Actual | Status |
|---|---|---|---|---|
| Metrics match database | `test_us16_dashboard_metrics_charts_and_semesters` | Overall 60%, attendance 50%, 2 courses | As expected | Pass |
| Bar and line charts use real data | same | Bar values MATH101=80%, CS201=40%; line chart present | As expected | Pass |
| Semester selection updates everything | same | Old term shows CS201=95% only; foreign semester id ignored | As expected | Pass |
| Empty semester | `test_us16_empty_dashboard` | Empty state, N/A, no line chart | As expected | Pass |
| GPA | — | Not shown (no GPA policy exists) | Not shown | Pass (by design) |

### US17 — Low performance alert
| Criterion | Test | Expected | Actual | Status |
|---|---|---|---|---|
| 59.99% warns, 60% does not | `test_us17_low_performance_alert_boundaries_and_updates`, `test_alert_thresholds_are_strict` | Warning for Alice (59.99%), none for Bob (60%) | As expected | Pass |
| Updates after grade edits | US17 test | Edit to 60 → gone; edit to 41 → back (41%) | As expected | Pass |
| Not visible to other students | US17 test | Bob never sees Alice's alert | As expected | Pass |

### US18 — Attendance alert (parent)
| Criterion | Test | Expected | Actual | Status |
|---|---|---|---|---|
| Warning on Parent Overview and Child Profile | `test_us18_parent_attendance_alerts_boundaries_and_updates` | 75% → warning on both pages | As expected | Pass |
| 80% is not below threshold; 79.99 is | US18 test (4/5 = 80%) + unit test | No warning at 80%, warning at 79.99 | As expected | Pass |
| Excused does not trigger | US18 test | Adding an excused lesson keeps no warning | As expected | Pass |
| Updates with attendance changes | US18 test | 66.67% after a new absence | As expected | Pass |
| Unlinked parent sees nothing | US18 test | No name on dashboard; child page 404 | As expected | Pass |

### US19 — View child's performance
| Criterion | Test | Expected | Actual | Status |
|---|---|---|---|---|
| Grades, attendance, averages, letters, Pass/Fail | `test_us19_child_selector_filters_consistency_and_unlink` + browser | Shown per child | As expected | Pass |
| Child selector, only linked children | US19 test | Both linked children listed, unlinked child absent; selector with an unlinked id falls back | As expected | Pass |
| Filters | US19 test | Subject filter works | As expected | Pass |
| Same numbers as student view | US19 test | Percentages on parent page equal the student's own page | As expected | Pass |
| Unlink removes access immediately | US19 test | 404 after unlink | As expected | Pass |
| No linked child | US19 test | "No linked child" empty state | As expected | Pass |

### US20 — Performance report
| Criterion | Test | Expected | Actual | Status |
|---|---|---|---|---|
| Teacher group report (PDF, XLSX) | `test_us20_reports_pdf_xlsx_scope_and_values` + manual file check | Valid `%PDF-` file; XLSX with Summary/Grades/Attendance | As expected; opened in poppler and LibreOffice | Pass |
| Teacher individual report | US20 test | Valid PDF and XLSX | As expected | Pass |
| Admin report for any group, empty group | US20 test | PDF/XLSX; student listed with "No courses in this period" | As expected | Pass |
| Values match database | US20 test | Alice 72.5 C Pass 100% attendance; Bob 88 B, 0% attendance | As expected | Pass |
| Unauthorized requests rejected | US20 test | Other group/student 403 for teacher; student/parent 403; bad format 400 | As expected | Pass |
| Correct MIME, attachment, no-store | US20 test | `application/pdf`, spreadsheetml, `attachment`, `no-store` | As expected | Pass |

### US21 — Compare class performance
| Criterion | Test | Expected | Actual | Status |
|---|---|---|---|---|
| Compare two assigned groups, different subjects | `test_us21_compare_groups_values_permissions_and_edge_cases` | SE-2401 MATH101 70%, 2 students, 50%; SE-2402 CS201 90%, 1 student, N/A | As expected | Pass |
| Table and charts match | same | Chart data equals table | As expected | Pass |
| Fewer than two groups / one selected | same | Empty state / "Select at least two groups" | As expected | Pass |
| Unauthorized groups or roles | same | 403 for unknown/foreign groups, other teacher, student, parent, admin | As expected | Pass |
| Groups without results | `test_us21_group_without_results_is_safe` | N/A values, no errors | As expected | Pass |

### Regression (US1–US12)
- **All 73 earlier tests pass.** Two of them needed updating because they check the exact sidebar labels, which now include the new entries.
- **Tests that also cover the new pages:**
  - `test_every_link_on_every_reachable_page_works` crawls every link for all four roles, including the new pages.
  - `test_every_form_posts_to_an_existing_route` checks the new forms too.
  - `test_migration_from_previous_schema_preserves_data` now also applies MIGRATION_V3 to a legacy database without data loss.
- `test_regression_grade_entry_edit_history_still_work_with_attendance`: Pass.

## Open issues

1. **One intermittent failure.** In 1 of 10 full-suite runs during development, one test failed. The run was not verbose, so
   its name was not captured. It did not reproduce in the 9 following runs, including 5 back-to-back runs on the final code.
   Treat it as an unresolved possible flaky test. If it appears again, run `pytest -rf` to see which test it is.
2. **Not run on macOS** or against the production database. Run the migration on a backup first.
