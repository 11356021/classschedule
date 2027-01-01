# AGENTS.md (django-demo-1027)

Course-selection demo with a Traditional Chinese (`zh-Hant`) UI on Django 6.1 + SQLite. No README, CI, pre-commit, linter, or formatter config exists (`pyproject.toml` only declares `django>=6.1.2`, Python `>=3.14.7`).

## Commands & environment
- Always run Django via `.venv/Scripts/python.exe` (Python 3.14.7 + Django 6.1.2). Bare `python` on PATH is a different 3.14.7 install **without Django** (`ModuleNotFoundError`).
  - Run server: `.venv/Scripts/python.exe manage.py runserver`
  - Check: `.venv/Scripts/python.exe manage.py check`
  - Tests: `.venv/Scripts/python.exe manage.py test` (76 tests, ~45–50s; password hashing dominates — set command timeout >= 120s). Focused: `.venv/Scripts/python.exe manage.py test enrollments.tests.ClassName.test_method` (or `accounts`, `courses`, `enrollments`).
  - Migrations: `.venv/Scripts/python.exe manage.py makemigrations` / `migrate`
  - Deps: `uv add <pkg>` (`uv` is on PATH; updates `pyproject.toml`, `uv.lock`, `.venv`).
- Seed demo data: `.venv/Scripts/python.exe manage.py seed_demo` (idempotent; refreshes active `115-1` enrollment window to `now-7d`..`now+30d` and class `start_date`/`end_date` to 18 weeks from current Monday).
- Simulate full courses + waitlist: `.venv/Scripts/python.exe manage.py simulate_waitlist` (in `enrollments/management/commands/`; defaults `--codes IM101 BA101 --capacity 5 --waitlist 2`).
- Both `seed_demo` and `simulate_waitlist` write directly to the committed `db.sqlite3`. In particular, `simulate_waitlist` **overwrites `Section.capacity`**, creates 50+ `sim01`+ accounts (password `demo12345`), and inserts ENROLLED/WAITLISTED rows. Back up `db.sqlite3` before running them if you must preserve its exact prior state.
- Tests never touch `db.sqlite3`: Django builds a fresh test DB and tests create their own fixtures (`EnrollmentTestDataMixin` in `enrollments/tests.py`).

## Windows encoding & git gotchas
- Source files and templates are **UTF-8 without BOM**, but this Windows host's ANSI codepage is **CP950 (Big5)**.
  - PowerShell `Get-Content` without `-Encoding UTF8` misreads Chinese as mojibake, and `Set-Content`/`>` without `-Encoding UTF8` rewrites files in the wrong encoding. Prefer the `read`/`edit`/`write` tools; in shell always pass `-Encoding UTF8`.
  - Python's stdout encoding here is `cp950`, so zh-Hant printed by `manage.py` arrives garbled when captured. For readable output run with `$env:PYTHONIOENCODING='utf-8'; [Console]::OutputEncoding = [System.Text.Encoding]::UTF8`.
- `db.sqlite3` is intentionally committed (explicitly not ignored in `.gitignore`); don't delete or regenerate it casually.
- `git` is installed at `C:\Program Files\Git\cmd\git.exe` but is **not on PATH** by default in this shell — run `$env:PATH = "C:\Program Files\Git\cmd;$env:PATH"` first (also `$env:GIT_TERMINAL_PROMPT='0'` for non-interactive commands).

## Layout & data model
- `config/` settings/urls; `accounts/` `Profile` + register/profile views; `courses/` catalog models + `seed_demo` (public views are a stub; catalog admin is via `/admin/`); `enrollments/` all public course/enrollment web code, services, and `simulate_waitlist`.
- `Semester` has **two separate date ranges**: `enroll_start`/`enroll_end` (enrollment window datetimes) vs `start_date`/`end_date` (class start/end `DateField`s, nullable, `clean()` rejects `end_date < start_date`, used for ICS export).
- `Section.teacher` is a FK to `User` (`related_name="teaching_sections"`, `SET_NULL`), not to a separate teacher model.
- `Course.code` is globally unique and `Section` has `unique_together(course, semester)` — **only one section per course per semester** (fixture helper `make_section` needs distinct course codes). `TimeSlot.weekday` is `1`=Mon .. `7`=Sun.
- `Profile` (roles STUDENT/TEACHER/ADMIN, `credit_limit` default 18, `student_id`) is **not** created by a signal. Only `StudentRegistrationForm.save()`, `get_or_create_profile()`, admin, and management commands create it.
  - Never assume `user.profile` exists. Use `accounts.services.get_or_create_profile(user)` (staff get ADMIN, others STUDENT; also used by `my_schedule` so GET creates one) or `get_credit_limit(user)` (falls back to 18 without creating a profile).
  - `student_id` uniqueness is enforced only in forms (`clean_student_id`), not a DB constraint.
- `Profile.role` is not enforced anywhere outside admin: any logged-in user can enroll/drop, including teachers/admins.

## Enrollment rules (`enrollments/services.py`)
- Put all business rules in `services.py`, not views. `enroll_student`/`drop_student` run inside `transaction.atomic()` + `select_for_update()` and return `(ok, message)` with zh-Hant strings. Views surface these via `django.contrib.messages`.
- `Enrollment` statuses: `ENROLLED`, `WAITLISTED`, `DROPPED`; `unique_together(student, section)` means one row per pair, **reused** across re-enrollment (never deleted; `drop_student` sets `DROPPED` + `dropped_at` and clears `waitlisted_at`).
- Only `ENROLLED` counts toward section capacity and consumed credits. `WAITLISTED` does not consume credits or appear in the weekly grid; it shows in `my_schedule`'s separate waitlist section (取消候補) and `/history/`.
- `enroll_student` check order:
  1. Existing row: reject if `ENROLLED` or `WAITLISTED`; reuse if `DROPPED`.
  2. Enrollment window: `semester.is_active` and within `enroll_start`/`enroll_end` (either bound may be null; compares `timezone.now()`).
  3. Capacity (`ENROLLED` count >= `capacity`): immediately becomes `WAITLISTED` (`waitlisted_at` set) **without** time-conflict or credit-limit checks. Full sections are always waitlistable by design.
  4. Otherwise: time conflict (`find_conflict`) -> credit limit -> `ENROLLED`.
- `drop_student` (also cancels `WAITLISTED`) requires ownership, status not already `DROPPED`, and an open enrollment window. Promotion runs **only** when dropping an `ENROLLED` row (not when cancelling a `WAITLISTED` one).
- `_promote_waitlist` walks `WAITLISTED` ordered by `(waitlisted_at, id)` and **keeps scanning past ineligible students**: each skipped entry gets a `Notice` (`SKIPPED_CONFLICT` or `SKIPPED_CREDITS`), and the first eligible entry is promoted to `ENROLLED` with a `PROMOTED` notice. If none are eligible, everyone remaining in line gets a skip notice and nobody is promoted.
- `Notice` is an in-app notification only — promotion/skip never sends email. `notices` view (`/notices/`) marks read via POST `notice_id` or `mark_all` (scoped to `student=request.user`). `enrollments.context_processors.unread_notices` supplies `unread_notices_count` for the navbar badge on every page (0 for anonymous).

## Views, URLs & templates
- `config/urls.py`: `/` is a lambda redirect to `course_list` (`/courses/`); `enrollments.urls` is mounted at root; `accounts.urls` is included **before** `django.contrib.auth.urls` under `/accounts/` so custom `login`/`password_change` win.
- All enrollment views are `@login_required`. `enroll` and `drop` only act on POST, but on GET they **redirect** (`course_list` / `my_schedule`) rather than returning 405. `logout` is also POST-only (Django's default).
- `drop` takes an `enrollment_id` (`/drop/<enrollment_id>/`), not `section_id`, and redirects to `my_schedule`; `enroll` takes `section_id` and redirects to `course_list`.
- `course_list` filters: `semester` (defaults to active semester by `-name`, else first), `q` (code/name/description/teacher username+name icontains), `department` (exact). Non-full sections get `block_reason` (`時段衝堂` / `超過上限`); full sections intentionally never get `block_reason`.
- 預選課表 is stateless via **repeated** `?plan=<section_id>&plan=...` query params (`request.GET.getlist("plan")`, not comma-separated); no DB model. `enroll` POST `plan` hidden inputs carry remaining ids onto the `course_list` redirect.
- `build_week_grid` uses four fixed `DEFAULT_PERIODS` (`09:10-12:00`, `13:10-15:00`, `15:10-17:00`, `18:10-21:00`) and appends extra rows for slots **not fully contained** in one block — e.g. a `09:00` start creates its own row above `09:10`, which can surprise tests asserting row counts.
- `my_schedule_ics` (`/my-schedule/ics/`) exports only `ENROLLED` slots as **weekly recurring** events (`RRULE:FREQ=WEEKLY;BYDAY=...;COUNT=...`), one VEVENT per TimeSlot with a stable series UID (no date in UID) and `TZID=Asia/Taipei`. Range comes from `section.semester.start_date`/`end_date`; if `start_date` is missing (or `end_date` missing/inverted) it falls back to current week's Monday + 18 weeks. First occurrence is the first matching weekday >= `start_date`; slots with no occurrence in range are skipped.
- Auth quirks:
  - Password change uses `accounts.forms.PasswordChangeWithoutOldForm` (a `SetPasswordForm` — **no old password required**).
  - Registration (`/accounts/register/`, `StudentRegistrationForm`) requires a unique `student_id`, creates a STUDENT `Profile`, and auto-logs in.
  - Password reset and password change done pages come from `django.contrib.auth.urls` with templates in `templates/registration/`. Only password reset sends email.
  - Email uses Django 6.1's `MAILERS` dict in `config/settings.py` (console backend); **do not reintroduce deprecated `EMAIL_BACKEND`**. In dev, the reset link is printed to the `runserver` console.
- UI conventions: all user-facing text/messages in Traditional Chinese (`LANGUAGE_CODE='zh-hant'`, `TIME_ZONE='Asia/Taipei'`, `USE_TZ=True` — use `timezone.now()`). Every page extends `templates/base.html` (Bootstrap 5.3 via CDN, navy theme via `:root` CSS variable overrides; `.no-print` hides elements when printing). `MESSAGE_TAGS` maps `debug` to `secondary` because Bootstrap has no `alert-debug`.
- Dev-only settings intentionally in repo: `DEBUG=True`, hardcoded `SECRET_KEY`, `ALLOWED_HOSTS=[]`.
