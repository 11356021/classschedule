# AGENTS.md (django-demo-1027)

Course-selection demo (Traditional Chinese UI) on Django 6.1 + SQLite. No README, CI, lint, or formatter config exists.

## Commands (use the venv interpreter)
- Run: `.venv/Scripts/python.exe manage.py runserver`
- Check: `.venv/Scripts/python.exe manage.py check`
- All tests: `.venv/Scripts/python.exe manage.py test` (70 tests, ~2.5 min — raise the command timeout; iterate with a single test)
- One test: `.venv/Scripts/python.exe manage.py test enrollments.tests.ClassName.test_method`
- Migrations: `.venv/Scripts/python.exe manage.py makemigrations` / `migrate`
- Admin/shell: `.venv/Scripts/python.exe manage.py createsuperuser` / `shell`
- Deps: `uv add <pkg>` updates `pyproject.toml`, `uv.lock`, and `.venv`
- Seed demo data: `.venv/Scripts/python.exe manage.py seed_demo` (idempotent; refreshes the enroll window)
- Simulate full courses + waitlist: `.venv/Scripts/python.exe manage.py simulate_waitlist` (default codes `IM101 BA101`, `--capacity 5`, `--waitlist 2`; creates `sim01`+ accounts with password `demo12345`)
- Bare `python` on PATH is Python 3.13 + Django 4.1.4, not the project env (3.14.8 + Django 6.1.2); its `check` output differs. Always use `.venv`.

## Layout
- `config/` project config: settings/urls/wsgi/asgi, `DJANGO_SETTINGS_MODULE=config.settings`.
- `accounts/`: `Profile` (OneToOne to built-in `User`; roles STUDENT/TEACHER/ADMIN; `credit_limit` default 18), plus registration (`/accounts/register/`) and profile (`/accounts/profile/`) pages. Profiles are created on demand via `accounts.services.get_or_create_profile`; nothing guarantees `user.profile` exists.
- `courses/`: `Semester`, `Course` (code/name/credits/department/`description`) -> `Section` -> `TimeSlot` catalog. Admin-only; `views.py` is a stub.
- `enrollments/`: all public web code - `urls.py`, `views.py`, `services.py`, `context_processors.py`, `Enrollment`, `Notice`; history page at `/history/`; notices page at `/notices/`; `course_list` supports `q`/`department`/`semester` filters and marks non-full sections that would time-conflict or exceed the credit limit (disabled button plus reason); `my_schedule` builds a 7-day grid via `build_week_grid`.
- `templates/`: project-level dir (`TEMPLATES.DIRS`); every page extends `templates/base.html` (Bootstrap 5.3 via CDN, site-wide navy theme via CSS variable overrides + `.app-navbar`). All UI text is zh-Hant; site-styled auth templates in `templates/registration/` override Django admin fallbacks.

## Enrollment rules
- Business rules live in `enrollments/services.py`; views just call `enroll_student` / `drop_student`, which return `(ok, message)`. Put new rules there, not in views; user-facing messages are zh-Hant. Both services wrap writes in `transaction.atomic()` + `select_for_update()`.
- `Enrollment.Status` has ENROLLED / WAITLISTED / DROPPED; `unique_together(student, section)` means one row per student+section, reused across state transitions.
- `enroll_student` checks, in order: existing row (ENROLLED or WAITLISTED rejected; DROPPED reused) -> semester active and inside `enroll_start`/`enroll_end` -> capacity. If full, automatically creates/updates the row to WAITLISTED (`waitlisted_at` set) **without** conflict/credit checks; otherwise checks time conflict -> credit limit -> ENROLLED.
- `drop_student` (also cancels WAITLISTED) requires ownership and an open enrollment window; sets `status=DROPPED`, `dropped_at`, clears `waitlisted_at`. Never deletes rows. Re-enrolling after a drop is allowed by flipping the same row back to ENROLLED/WAITLISTED.
- On dropping an ENROLLED row, `_promote_waitlist` promotes the earliest `WAITLISTED` entry (order by `waitlisted_at`, `id`) to ENROLLED, skipping entries that now have a time conflict or exceed the credit limit; no promotion when dropping a WAITLISTED entry. Each skipped entry gets a `Notice` (`SKIPPED_CONFLICT` or `SKIPPED_CREDITS`), and the promoted student gets a `PROMOTED` notice, all created inside the drop transaction (zh-Hant messages).
- `Notice` (in `enrollments/models.py`) stores per-student notifications (`student`, `section`, `kind`, `message`, `is_read`, `created_at`); `notices` view at `/notices/` lists them and accepts POST `notice_id` (single) or `mark_all=1` to mark as read, with ownership checks. `enrollments.context_processors.unread_notices` supplies `unread_notices_count` for the navbar badge on every page.
- Capacity and the course-list count include only ENROLLED rows. `course_list.html` shows 已選/候補中 badges, a disabled 時段衝堂/超過上限 button with reason, a 候補 button when full, or a 加選 button otherwise (dropped rows show the normal enroll button again). Waitlisted rows appear in `my_schedule` (候補中 section with 取消候補) and `history`, and do not consume credits or occupy weekly-grid slots.
- No role enforcement: any logged-in user can enroll/drop. `Profile.role` is stored but unused outside admin.

## Web / auth
- URLconf mounts `enrollments.urls` at `/`, `accounts.urls` + `django.contrib.auth.urls` at `/accounts/`; `/` redirects to `course_list`.
- All enrollment views are `@login_required`; custom login template is `templates/registration/login.html` with `accounts.forms.StyledAuthenticationForm` (Bootstrap `form-control`, honors `?next=`); registration auto-logs in and creates a STUDENT profile; `LOGIN_REDIRECT_URL='/'`, `LOGOUT_REDIRECT_URL='/accounts/login/'`, logout is POST-only. `enroll`/`drop` are POST-only too (GET redirects away).
- Email uses Django 6.1's `MAILERS` dict in `config/settings.py` (console backend); `EMAIL_BACKEND` is deprecated, don't reintroduce it. Only password reset sends email; in dev the reset link is printed to the `runserver` console. Enrollment success does not send email.
- Password change/reset are the built-in auth views with project templates: `/accounts/password_change/`, `/accounts/password_reset/`, `/accounts/reset/<uidb64>/<token>/`. Password change uses `accounts.forms.PasswordChangeWithoutOldForm` (new password only, no old password). Logged-in users reach password change from the profile page; the login page links to password reset.
- `my_schedule` offers ICS download at `/my-schedule/ics/` (current week, Asia/Taipei, ENROLLED slots only) and print styles via `.no-print` in `templates/base.html`; `build_week_grid` uses fixed `DEFAULT_PERIODS` plus extra rows for nonstandard times.
- `course_list` 預選課表 is stateless via `?plan=<section_id>` (no DB model); `enroll` POST `plan` hidden fields carry the remaining plan ids on redirect.
- `LANGUAGE_CODE='zh-hant'` and `TIME_ZONE='Asia/Taipei'`; keep UI text and new messages in Traditional Chinese.
- Dev-only settings: `DEBUG=True`, committed `SECRET_KEY`, empty `ALLOWED_HOSTS`.

## Data / git gotchas
- `courses/management/commands/seed_demo.py` seeds an active `115-1` semester (window = now -7d to now +30d), 18 courses (with zh-Hant descriptions) and time slots, and 11 teacher accounts with unusable passwords (TEACHER profiles). Some courses share time slots on purpose so conflict checking can be exercised. It is idempotent, and rerunning it refreshes the window. The committed `db.sqlite3` already contains this data (migrated through `enrollments.0003_add_notices`).
- `.gitignore` ignores `__pycache__/`, `*.pyc`, and `.venv/`; `db.sqlite3` is intentionally committed. Don't `git add -A`; don't delete or rewrite `db.sqlite3`.
- Tests in `accounts/tests.py`, `courses/tests.py`, `enrollments/tests.py` (70 total) build their own fixtures; the committed `db.sqlite3` seed data is not used by the test DB. Run the full suite before finishing changes.
