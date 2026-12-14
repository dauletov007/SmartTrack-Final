# Retakes

## Rule

When a semester closes, every student's outcome in each course is recorded. A student must repeat the whole subject if:

| Condition | Reason shown |
|---|---|
| Absence strictly above 30% | Excessive absence |
| Final course grade strictly below 50% | Low grade |
| Both | Excessive absence and low grade |

- The course grade is the usual weighted result: Pre-Final 60% + Final Exam 40%. There is no separate Final Exam minimum.
- Exactly 30% absence and exactly 50% grade pass. Exact values are compared, before display rounding.
- Only a **final** grade can cause a grade retake. A missing or provisional grade never does.
- A retake attempt earns no credits. Grades, attendance and earlier attempts are kept.
- One retake record per student and course outcome, even when both conditions apply.
- During an open semester, absence above 30% shows **At risk of retake**. The 60% low-performance warning is separate and does not cause a retake.

## Retakes page

**Retakes** (admin only) is read-only: filters (semester, group, reason, status, student search), four summary cards
(required retakes, pending, enrolled, unique students) and one row per subject attempt. There are no actions on it.

## Enrolling a retake student

Use the normal course enrollment: **Courses** → the later offering of the same subject → **Students** → **Enroll student**.
Students who owe that subject are marked "retake pending" in the list. After enrollment the retake changes from **Pending**
to **Enrolled** and is linked to the earlier attempt. Assigning the subject to the student's group has the same effect.
Withdrawing the enrollment, or the student leaving that group, turns it back to **Pending**. Nothing is enrolled automatically.

## Deployment

1. Deploy the code. The start command runs `python app.py init-db`, which adds the nullable `course_outcomes.retake_reason`
   column (`migrations/011_retake_reasons.sql`) and fills it for existing retakes. Nothing is deleted.
2. Optional, for semesters closed before this change: older closes recorded a final grade below 50% as a fail without a retake.
   Check what would change (dry run, nothing written):

   ```bash
   python app.py reconcile-retakes
   ```

   Then apply it:

   ```bash
   python app.py reconcile-retakes --apply
   ```

   It only changes those outcomes to retakes with reason "Low grade", creates their retake records and links any existing
   later enrollment. Grades and attendance are not touched. Running it again finds nothing. It writes one Activity log entry.
