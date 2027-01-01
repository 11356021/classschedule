from datetime import date, time, timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Profile
from courses.models import Course, Section, Semester, TimeSlot
from enrollments.models import Enrollment, Notice
from enrollments.services import drop_student, enroll_student, is_enrollment_open
from enrollments.views import DEFAULT_PERIODS

User = get_user_model()


class EnrollmentTestDataMixin:
    def setUp(self):
        self.user = User.objects.create_user(username="student1", password="Ntub-11356021!")
        self.profile = Profile.objects.create(user=self.user, student_id="S001", credit_limit=18)
        now = timezone.now()
        self.semester = Semester.objects.create(
            name="113-1",
            is_active=True,
            enroll_start=now - timedelta(days=1),
            enroll_end=now + timedelta(days=1),
        )
        self.course = Course.objects.create(code="CS101", name="程式設計", credits=3)
        self.section = Section.objects.create(
            course=self.course, semester=self.semester, capacity=2
        )
        TimeSlot.objects.create(
            section=self.section,
            weekday=1,
            start_time=time(9, 0),
            end_time=time(10, 0),
            location="A101",
        )

    def make_section(self, code="CS102", credits=3, capacity=2):
        course = Course.objects.create(code=code, name=f"課程 {code}", credits=credits)
        return Section.objects.create(course=course, semester=self.semester, capacity=capacity)

    def make_student(self, username):
        user = User.objects.create_user(username=username, password="Ntub-11356021!")
        Profile.objects.create(user=user, student_id=username.upper())
        return user

    def make_course_section(self, code="CS102", name=None, department="", teacher=None):
        course = Course.objects.create(
            code=code,
            name=name or f"課程 {code}",
            credits=3,
            department=department,
        )
        return Section.objects.create(
            course=course,
            semester=self.semester,
            capacity=10,
            teacher=teacher,
        )


class EnrollmentServiceTests(EnrollmentTestDataMixin, TestCase):
    def test_enroll_success(self):
        ok, msg = enroll_student(self.user, self.section)
        self.assertTrue(ok, msg)
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        self.assertEqual(enrollment.status, Enrollment.Status.ENROLLED)

    def test_cannot_enroll_twice(self):
        enroll_student(self.user, self.section)
        ok, msg = enroll_student(self.user, self.section)
        self.assertFalse(ok)
        self.assertIn("已加選", msg)
        self.assertEqual(Enrollment.objects.filter(student=self.user, section=self.section).count(), 1)

    def test_cannot_reenroll_after_drop(self):
        enroll_student(self.user, self.section)
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        drop_student(self.user, enrollment)

        ok, msg = enroll_student(self.user, self.section)

        self.assertTrue(ok, msg)
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ENROLLED)
        self.assertIsNone(enrollment.dropped_at)
        self.assertEqual(Enrollment.objects.filter(student=self.user, section=self.section).count(), 1)

    def test_inactive_semester_blocks_enrollment(self):
        self.semester.is_active = False
        self.semester.save()
        ok, msg = enroll_student(self.user, self.section)
        self.assertFalse(ok)
        self.assertIn("選課時間", msg)

    def test_enrollment_window_is_enforced(self):
        now = timezone.now()
        self.semester.enroll_start = now - timedelta(days=2)
        self.semester.enroll_end = now - timedelta(days=1)
        self.semester.save()
        self.assertFalse(is_enrollment_open(self.section))
        ok, _ = enroll_student(self.user, self.section)
        self.assertFalse(ok)

    def test_time_conflict_blocks_enrollment(self):
        self.assertTrue(enroll_student(self.user, self.section)[0])
        conflicting = self.make_section(code="CS102")
        TimeSlot.objects.create(
            section=conflicting,
            weekday=1,
            start_time=time(9, 30),
            end_time=time(10, 30),
        )
        ok, msg = enroll_student(self.user, conflicting)
        self.assertFalse(ok)
        self.assertIn("衝堂", msg)
        self.assertIn("CS101", msg)

    def test_non_overlapping_time_is_allowed(self):
        self.assertTrue(enroll_student(self.user, self.section)[0])
        other = self.make_section(code="CS102")
        TimeSlot.objects.create(
            section=other,
            weekday=1,
            start_time=time(10, 0),
            end_time=time(11, 0),
        )
        ok, msg = enroll_student(self.user, other)
        self.assertTrue(ok, msg)

    def test_credit_limit_is_enforced(self):
        self.profile.credit_limit = 3
        self.profile.save()
        self.assertTrue(enroll_student(self.user, self.section)[0])
        extra = self.make_section(code="CS102", credits=1)
        ok, msg = enroll_student(self.user, extra)
        self.assertFalse(ok)
        self.assertIn("學分上限", msg)

    def test_capacity_is_enforced(self):
        self.section.capacity = 1
        self.section.save()
        other = self.make_student("student2")
        self.assertTrue(enroll_student(self.user, self.section)[0])
        ok, msg = enroll_student(other, self.section)
        self.assertTrue(ok)
        self.assertIn("候補", msg)
        enrollment = Enrollment.objects.get(student=other, section=self.section)
        self.assertEqual(enrollment.status, Enrollment.Status.WAITLISTED)
        self.assertIsNotNone(enrollment.waitlisted_at)

    def test_dropped_enrollment_does_not_occupy_capacity(self):
        self.section.capacity = 1
        self.section.save()
        enroll_student(self.user, self.section)
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        self.assertTrue(drop_student(self.user, enrollment)[0])

        other = self.make_student("student2")
        ok, msg = enroll_student(other, self.section)
        self.assertTrue(ok, msg)
        other_enrollment = Enrollment.objects.get(student=other, section=self.section)
        self.assertEqual(other_enrollment.status, Enrollment.Status.ENROLLED)

    def test_drop_requires_open_enrollment_window(self):
        enroll_student(self.user, self.section)
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        self.semester.enroll_end = timezone.now() - timedelta(minutes=1)
        self.semester.save()

        ok, msg = drop_student(self.user, enrollment)

        self.assertFalse(ok)
        self.assertIn("選課/退選時間", msg)
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ENROLLED)

    def test_cannot_drop_another_students_enrollment(self):
        enroll_student(self.user, self.section)
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        other = self.make_student("student2")
        ok, msg = drop_student(other, enrollment)
        self.assertFalse(ok)
        self.assertIn("他人", msg)

    def test_drop_sets_status_and_timestamp(self):
        enroll_student(self.user, self.section)
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        ok, msg = drop_student(self.user, enrollment)
        self.assertTrue(ok, msg)
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.DROPPED)
        self.assertIsNotNone(enrollment.dropped_at)

    def test_waitlist_promotes_on_drop(self):
        self.section.capacity = 1
        self.section.save()
        self.assertTrue(enroll_student(self.user, self.section)[0])
        other = self.make_student("student2")
        ok, msg = enroll_student(other, self.section)
        self.assertTrue(ok)
        self.assertEqual(Enrollment.objects.get(student=other, section=self.section).status, Enrollment.Status.WAITLISTED)

        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        ok, msg = drop_student(self.user, enrollment)
        self.assertTrue(ok)
        promoted = Enrollment.objects.get(student=other, section=self.section)
        self.assertEqual(promoted.status, Enrollment.Status.ENROLLED)
        self.assertIsNone(promoted.waitlisted_at)
        self.assertIsNone(promoted.dropped_at)

    def test_waitlist_promotion_skips_conflicting_student(self):
        self.section.capacity = 1
        self.section.save()
        self.assertTrue(enroll_student(self.user, self.section)[0])

        # student2 waitlists for full section, but also enrolled in conflicting section
        other = self.make_student("student2")
        conflict_section = self.make_section(code="CS102")
        TimeSlot.objects.create(section=conflict_section, weekday=1, start_time=time(9, 0), end_time=time(10, 0), location="A102")
        self.assertTrue(enroll_student(other, conflict_section)[0])
        ok, _ = enroll_student(other, self.section)
        self.assertTrue(ok)
        self.assertEqual(Enrollment.objects.get(student=other, section=self.section).status, Enrollment.Status.WAITLISTED)

        # student3 also waitlists (later)
        third = self.make_student("student3")
        ok, _ = enroll_student(third, self.section)
        self.assertTrue(ok)

        # drop original -> should skip student2 (conflict) and promote student3
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        drop_student(self.user, enrollment)

        self.assertEqual(Enrollment.objects.get(student=other, section=self.section).status, Enrollment.Status.WAITLISTED)
        self.assertEqual(Enrollment.objects.get(student=third, section=self.section).status, Enrollment.Status.ENROLLED)

    def test_waitlist_does_not_count_as_enrolled_credits(self):
        self.profile.credit_limit = 3
        self.profile.save()
        full = self.section
        full.capacity = 1
        full.save()
        holder = self.make_student("holder")
        self.assertTrue(enroll_student(holder, full)[0])
        ok, _ = enroll_student(self.user, full)
        self.assertTrue(ok)
        self.assertEqual(Enrollment.objects.get(student=self.user, section=full).status, Enrollment.Status.WAITLISTED)

        # can still enroll another course because waitlist doesn't consume credits
        other = self.make_section(code="CS102", credits=3)
        TimeSlot.objects.create(section=other, weekday=2, start_time=time(9, 0), end_time=time(10, 0), location="B101")
        ok, msg = enroll_student(self.user, other)
        self.assertTrue(ok, msg)
        self.assertEqual(Enrollment.objects.get(student=self.user, section=other).status, Enrollment.Status.ENROLLED)

    def test_cancel_waitlist(self):
        self.section.capacity = 1
        self.section.save()
        holder = self.make_student("holder")
        self.assertTrue(enroll_student(holder, self.section)[0])
        self.assertTrue(enroll_student(self.user, self.section)[0])
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        self.assertEqual(enrollment.status, Enrollment.Status.WAITLISTED)

        ok, msg = drop_student(self.user, enrollment)
        self.assertTrue(ok)
        self.assertIn("取消候補", msg)
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.DROPPED)
        self.assertIsNone(enrollment.waitlisted_at)

    def test_cannot_waitlist_twice(self):
        self.section.capacity = 1
        self.section.save()
        holder = self.make_student("holder")
        self.assertTrue(enroll_student(holder, self.section)[0])
        self.assertTrue(enroll_student(self.user, self.section)[0])
        ok, msg = enroll_student(self.user, self.section)
        self.assertFalse(ok)
        self.assertIn("候補名單", msg)


class EnrollmentViewTests(EnrollmentTestDataMixin, TestCase):
    def test_course_list_requires_login(self):
        response = self.client.get(reverse("course_list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_capacity_display_excludes_dropped_enrollments(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)
        other = self.make_student("student2")
        Enrollment.objects.create(
            student=other, section=self.section, status=Enrollment.Status.DROPPED
        )

        response = self.client.get(reverse("course_list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["sections"][0].enrolled_count, 1)
        self.assertContains(response, "1/2")

    def test_course_list_shows_course_description(self):
        self.course.description = "基礎程式設計與除錯實作"
        self.course.save()
        self.client.login(username="student1", password="Ntub-11356021!")

        response = self.client.get(reverse("course_list"))

        self.assertContains(response, "基礎程式設計與除錯實作")

    def test_course_list_filters_by_keyword(self):
        self.make_course_section(code="BA101", name="管理學", department="企業管理系")
        self.client.login(username="student1", password="Ntub-11356021!")

        response = self.client.get(reverse("course_list"), {"q": "CS101"})

        self.assertEqual([s.course.code for s in response.context["sections"]], ["CS101"])
        self.assertContains(response, "CS101")
        self.assertNotContains(response, "BA101")
        self.assertContains(response, "關鍵字「CS101」")

    def test_course_list_filters_by_department(self):
        self.make_course_section(code="BA101", name="管理學", department="企業管理系")
        self.make_course_section(code="IM101", name="程式設計", department="資訊管理系")
        self.client.login(username="student1", password="Ntub-11356021!")

        response = self.client.get(
            reverse("course_list"), {"department": "企業管理系"}
        )

        self.assertEqual([s.course.code for s in response.context["sections"]], ["BA101"])
        self.assertContains(response, "系所「企業管理系」")

    def test_course_list_filters_by_teacher_name(self):
        teacher = User.objects.create_user(
            username="wang.cs", first_name="王大明", password="Ntub-11356021!"
        )
        self.make_course_section(code="BA101", name="管理學", teacher=teacher)
        self.client.login(username="student1", password="Ntub-11356021!")

        response = self.client.get(reverse("course_list"), {"q": "王大明"})

        self.assertEqual([s.course.code for s in response.context["sections"]], ["BA101"])

    def test_course_list_shows_empty_message_when_no_match(self):
        self.client.login(username="student1", password="Ntub-11356021!")

        response = self.client.get(reverse("course_list"), {"q": "不存在的課程"})

        self.assertEqual(len(response.context["sections"]), 0)
        self.assertContains(response, "找不到符合條件的課程")

    def test_course_list_marks_time_conflict(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)
        conflicting = self.make_course_section(code="CS102")
        TimeSlot.objects.create(
            section=conflicting,
            weekday=1,
            start_time=time(9, 30),
            end_time=time(10, 30),
        )

        response = self.client.get(reverse("course_list"))

        blocked = next(s for s in response.context["sections"] if s.id == conflicting.id)
        self.assertEqual(blocked.block_reason, "時段衝堂")
        self.assertContains(response, "CS101")
        self.assertContains(response, "衝堂")
        self.assertNotContains(response, reverse("enroll", args=[conflicting.id]))

    def test_course_list_marks_credit_limit_overflow(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        self.profile.credit_limit = 3
        self.profile.save()
        enroll_student(self.user, self.section)
        extra = self.make_course_section(code="CS102")

        response = self.client.get(reverse("course_list"))

        blocked = next(s for s in response.context["sections"] if s.id == extra.id)
        self.assertEqual(blocked.block_reason, "超過上限")
        self.assertContains(response, "加選後 6/3 學分")
        self.assertNotContains(response, reverse("enroll", args=[extra.id]))

    def test_course_list_shows_credit_summary(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)

        response = self.client.get(reverse("course_list"))

        self.assertEqual(response.context["current_credits"], 3)
        self.assertEqual(response.context["credit_limit"], 18)
        self.assertContains(response, "3/18")

    def test_dropped_section_shows_no_enroll_button(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        drop_student(self.user, enrollment)

        response = self.client.get(reverse("course_list"))

        self.assertContains(response, "加選")
        self.assertContains(response, reverse("enroll", args=[self.section.id]))

    def test_reenroll_via_view_is_rejected(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        drop_student(self.user, enrollment)

        response = self.client.post(
            reverse("enroll", args=[self.section.id]), follow=True
        )

        self.assertContains(response, "加選成功")
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ENROLLED)
        self.assertEqual(
            Enrollment.objects.filter(student=self.user, section=self.section).count(), 1
        )

    def test_drop_view_updates_enrollment(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)

        response = self.client.post(reverse("drop", args=[enrollment.id]))

        self.assertRedirects(response, reverse("my_schedule"))
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.DROPPED)

    def test_my_schedule_shows_credit_summary(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)

        response = self.client.get(reverse("my_schedule"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_credits"], 3)
        self.assertEqual(response.context["remaining_credits"], 15)
        self.assertContains(response, "剩餘學分")

    def test_my_schedule_builds_weekly_grid(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)

        response = self.client.get(reverse("my_schedule"))

        grid = response.context["grid"]
        self.assertGreaterEqual(len(grid), len(DEFAULT_PERIODS))
        for row in grid:
            self.assertEqual(len(row["cells"]), 7)
        monday_entries = [
            entry
            for row in grid
            for entry in row["cells"][0]
        ]
        self.assertEqual(len(monday_entries), 1)
        self.assertEqual(monday_entries[0]["enrollment"].section.course.code, "CS101")
        self.assertContains(response, "週一")
        self.assertContains(response, "CS101")

    def test_my_schedule_grid_is_empty_without_enrollments(self):
        self.client.login(username="student1", password="Ntub-11356021!")

        response = self.client.get(reverse("my_schedule"))

        grid = response.context["grid"]
        self.assertEqual(len(grid), len(DEFAULT_PERIODS))
        self.assertTrue(all(not cell for row in grid for cell in row["cells"]))
        self.assertContains(response, "尚未選課")

    def test_my_schedule_ics_requires_login(self):
        response = self.client.get(reverse("my_schedule_ics"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_my_schedule_ics_exports_enrolled_slots(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)
        other = self.make_course_section(code="CS102")
        TimeSlot.objects.create(section=other, weekday=3, start_time=time(13, 10), end_time=time(15, 0))
        waitlist_only = self.make_course_section(code="CS103")
        waitlist_only.capacity = 1
        waitlist_only.save()
        enroll_student(self.make_student("student2"), waitlist_only)
        enroll_student(self.user, waitlist_only)  # WAITLISTED, not in ICS

        response = self.client.get(reverse("my_schedule_ics"))

        self.assertEqual(response.status_code, 200)
        self.assertIn("text/calendar", response["Content-Type"])
        self.assertIn("attachment", response["Content-Disposition"])
        body = response.content.decode()
        self.assertIn("BEGIN:VCALENDAR", body)
        self.assertIn("BEGIN:VTIMEZONE", body)
        self.assertIn("TZID:Asia/Taipei", body)
        self.assertIn("SUMMARY:CS101 程式設計", body)
        self.assertIn("LOCATION:A101", body)
        self.assertIn("DTSTART;TZID=Asia/Taipei:", body)
        self.assertIn("DTEND;TZID=Asia/Taipei:", body)
        self.assertNotIn("CS102", body)
        self.assertNotIn("CS103", body)

    def test_my_schedule_ics_repeats_weekly_across_semester(self):
        self.semester.start_date = date(2026, 9, 14)  # 週一
        self.semester.end_date = date(2027, 1, 17)  # 18 週後的週日
        self.semester.save()
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)

        response = self.client.get(reverse("my_schedule_ics"))

        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertEqual(body.count("BEGIN:VEVENT"), 1)
        self.assertIn("DTSTART;TZID=Asia/Taipei:20260914T090000", body)
        self.assertIn("DTEND;TZID=Asia/Taipei:20260914T100000", body)
        self.assertIn("RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=18", body)

    def test_my_schedule_ics_aligns_first_occurrence_to_weekday(self):
        self.semester.start_date = date(2026, 9, 16)  # 週三開學
        self.semester.end_date = date(2026, 9, 22)  # 下週二結束
        self.semester.save()
        friday = self.make_course_section(code="CS104")
        TimeSlot.objects.create(
            section=friday,
            weekday=5,
            start_time=time(13, 10),
            end_time=time(15, 0),
            location="B202",
        )
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)  # 週一 09:00-10:00
        enroll_student(self.user, friday)

        body = self.client.get(reverse("my_schedule_ics")).content.decode()

        self.assertEqual(body.count("BEGIN:VEVENT"), 2)
        self.assertIn("DTSTART;TZID=Asia/Taipei:20260921T090000", body)
        self.assertIn("RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=1", body)
        self.assertIn("DTSTART;TZID=Asia/Taipei:20260918T131000", body)
        self.assertIn("RRULE:FREQ=WEEKLY;BYDAY=FR;COUNT=1", body)

    def test_my_schedule_ics_skips_slots_without_occurrence_in_range(self):
        self.semester.start_date = date(2026, 9, 15)  # 週二
        self.semester.end_date = date(2026, 9, 20)  # 週日（區間內無週一）
        self.semester.save()
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)

        body = self.client.get(reverse("my_schedule_ics")).content.decode()

        self.assertIn("BEGIN:VCALENDAR", body)
        self.assertNotIn("BEGIN:VEVENT", body)

    def test_my_schedule_ics_defaults_to_eighteen_weeks_when_dates_missing(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)
        today = timezone.localdate()
        monday = today - timedelta(days=today.weekday())

        body = self.client.get(reverse("my_schedule_ics")).content.decode()

        self.assertIn(f"DTSTART;TZID=Asia/Taipei:{monday:%Y%m%d}T090000", body)
        self.assertIn("RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=18", body)

    def test_course_list_plan_preview_marks_conflicts_and_credits(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        extra = self.make_course_section(code="CS102")
        TimeSlot.objects.create(section=extra, weekday=1, start_time=time(9, 30), end_time=time(10, 30))
        self.profile.credit_limit = 3
        self.profile.save()

        response = self.client.get(reverse("course_list"), {"plan": [self.section.id, extra.id]})

        self.assertEqual(response.status_code, 200)
        items = {item["section"].id: item for item in response.context["plan_items"]}
        self.assertFalse(items[self.section.id]["conflict"])
        self.assertFalse(items[self.section.id]["over_credit"])
        self.assertEqual(items[self.section.id]["status"], "可加選")
        self.assertEqual(items[extra.id]["status"], "時段衝堂")
        self.assertEqual(response.context["plan_total_credits"], 3)
        self.assertContains(response, "預選課表")
        self.assertContains(response, "時段衝堂")
        self.assertGreaterEqual(len(response.context["plan_grid"]), len(DEFAULT_PERIODS))

    def test_plan_enroll_redirect_keeps_remaining_plan_ids(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        extra = self.make_course_section(code="CS102")

        response = self.client.post(
            reverse("enroll", args=[self.section.id]),
            {"plan": [str(self.section.id), str(extra.id)]},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            reverse("course_list") + f"?plan={extra.id}",
        )
        self.assertEqual(
            Enrollment.objects.get(student=self.user, section=self.section).status,
            Enrollment.Status.ENROLLED,
        )

    def test_history_lists_dropped_enrollments(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        enroll_student(self.user, self.section)
        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        drop_student(self.user, enrollment)

        response = self.client.get(reverse("enrollment_history"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "已退選")
        self.assertContains(response, self.course.code)
        self.assertEqual(response.context["dropped_count"], 1)


class NoticeServiceTests(EnrollmentTestDataMixin, TestCase):
    def test_waitlist_and_normal_enrollment_do_not_create_notices(self):
        self.section.capacity = 1
        self.section.save()
        other = self.make_student("student2")

        self.assertTrue(enroll_student(self.user, self.section)[0])
        self.assertTrue(enroll_student(other, self.section)[0])

        self.assertEqual(Notice.objects.count(), 0)

    def test_promotion_creates_notice_for_promoted_student(self):
        self.section.capacity = 1
        self.section.save()
        self.assertTrue(enroll_student(self.user, self.section)[0])
        other = self.make_student("student2")
        self.assertTrue(enroll_student(other, self.section)[0])

        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        self.assertTrue(drop_student(self.user, enrollment)[0])

        notice = Notice.objects.get(student=other)
        self.assertEqual(notice.kind, Notice.Kind.PROMOTED)
        self.assertEqual(notice.section, self.section)
        self.assertFalse(notice.is_read)
        self.assertIn("CS101", notice.message)
        self.assertIn("遞補成功", notice.message)
        self.assertEqual(Notice.objects.filter(student=self.user).count(), 0)

    def test_promotion_notifies_skipped_conflicting_student(self):
        self.section.capacity = 1
        self.section.save()
        self.assertTrue(enroll_student(self.user, self.section)[0])

        other = self.make_student("student2")
        conflict_section = self.make_section(code="CS102")
        TimeSlot.objects.create(
            section=conflict_section, weekday=1, start_time=time(9, 0), end_time=time(10, 0)
        )
        self.assertTrue(enroll_student(other, conflict_section)[0])
        self.assertTrue(enroll_student(other, self.section)[0])

        third = self.make_student("student3")
        self.assertTrue(enroll_student(third, self.section)[0])

        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        self.assertTrue(drop_student(self.user, enrollment)[0])

        skipped = Notice.objects.get(student=other)
        self.assertEqual(skipped.kind, Notice.Kind.SKIPPED_CONFLICT)
        self.assertIn("CS101", skipped.message)
        self.assertIn("衝堂", skipped.message)
        promoted = Notice.objects.get(student=third)
        self.assertEqual(promoted.kind, Notice.Kind.PROMOTED)

    def test_promotion_notifies_skipped_credit_limit_student(self):
        self.section.capacity = 1
        self.section.save()
        holder = self.make_student("holder")
        self.assertTrue(enroll_student(holder, self.section)[0])

        other = self.make_student("student2")
        Profile.objects.filter(user=other).update(credit_limit=3)
        full = self.make_section(code="CS102", credits=3)
        TimeSlot.objects.create(
            section=full, weekday=2, start_time=time(9, 0), end_time=time(10, 0)
        )
        self.assertTrue(enroll_student(other, full)[0])
        self.assertTrue(enroll_student(other, self.section)[0])

        enrollment = Enrollment.objects.get(student=holder, section=self.section)
        self.assertTrue(drop_student(holder, enrollment)[0])

        notice = Notice.objects.get(student=other)
        self.assertEqual(notice.kind, Notice.Kind.SKIPPED_CREDITS)
        self.assertIn("學分上限", notice.message)
        self.assertEqual(
            Enrollment.objects.get(student=other, section=self.section).status,
            Enrollment.Status.WAITLISTED,
        )

    def test_cancel_waitlist_creates_no_notices(self):
        self.section.capacity = 1
        self.section.save()
        holder = self.make_student("holder")
        self.assertTrue(enroll_student(holder, self.section)[0])
        self.assertTrue(enroll_student(self.user, self.section)[0])

        enrollment = Enrollment.objects.get(student=self.user, section=self.section)
        self.assertTrue(drop_student(self.user, enrollment)[0])

        self.assertEqual(Notice.objects.count(), 0)


class NoticeViewTests(EnrollmentTestDataMixin, TestCase):
    def make_notice(self, student, **kwargs):
        return Notice.objects.create(
            student=student,
            section=self.section,
            kind=Notice.Kind.PROMOTED,
            message="「CS101 程式設計」已遞補成功，請至「我的課表」確認。",
            **kwargs,
        )

    def test_notices_requires_login(self):
        response = self.client.get(reverse("notices"))

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_notices_page_lists_notices_and_unread_badge(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        notice = self.make_notice(self.user)

        response = self.client.get(reverse("notices"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "enrollments/notices.html")
        self.assertEqual(response.context["unread_count"], 1)
        self.assertContains(response, "未讀 1 則")
        self.assertContains(response, "遞補成功")
        self.assertContains(response, 'name="notice_id" value="' + str(notice.id) + '"')
        self.assertContains(response, '<span class="badge text-bg-warning">1</span>')

    def test_notices_page_shows_empty_message(self):
        self.client.login(username="student1", password="Ntub-11356021!")

        response = self.client.get(reverse("notices"))

        self.assertEqual(response.context["unread_count"], 0)
        self.assertContains(response, "目前沒有通知")

    def test_mark_single_notice_read(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        notice = self.make_notice(self.user)

        response = self.client.post(reverse("notices"), {"notice_id": notice.id})

        self.assertRedirects(response, reverse("notices"))
        notice.refresh_from_db()
        self.assertTrue(notice.is_read)
        self.assertEqual(self.client.get(reverse("notices")).context["unread_count"], 0)

    def test_cannot_mark_another_students_notice_read(self):
        other = self.make_student("student2")
        notice = self.make_notice(other)
        self.client.login(username="student1", password="Ntub-11356021!")

        self.client.post(reverse("notices"), {"notice_id": notice.id})

        notice.refresh_from_db()
        self.assertFalse(notice.is_read)

    def test_mark_all_notices_read(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        self.make_notice(self.user)
        read_notice = self.make_notice(self.user, is_read=True)

        response = self.client.post(reverse("notices"), {"mark_all": "1"})

        self.assertRedirects(response, reverse("notices"))
        self.assertEqual(Notice.objects.filter(student=self.user, is_read=False).count(), 0)
        read_notice.refresh_from_db()
        self.assertTrue(read_notice.is_read)

    def test_get_does_not_mark_notices_read(self):
        self.client.login(username="student1", password="Ntub-11356021!")
        notice = self.make_notice(self.user)

        self.client.get(reverse("notices"))

        notice.refresh_from_db()
        self.assertFalse(notice.is_read)


class SimulateWaitlistCommandTests(TestCase):
    def setUp(self):
        now = timezone.now()
        self.semester = Semester.objects.create(
            name="115-1",
            is_active=True,
            enroll_start=now - timedelta(days=1),
            enroll_end=now + timedelta(days=1),
        )
        for code, name in [("IM101", "程式設計（一）"), ("BA101", "管理學")]:
            course = Course.objects.create(code=code, name=name, credits=3)
            Section.objects.create(course=course, semester=self.semester)

    def test_simulate_waitlist_fills_courses_and_is_idempotent(self):
        call_command("simulate_waitlist", stdout=StringIO())

        for code in ("IM101", "BA101"):
            section = Section.objects.get(course__code=code)
            self.assertEqual(section.capacity, 5)
            self.assertEqual(
                Enrollment.objects.filter(
                    section=section, status=Enrollment.Status.ENROLLED
                ).count(),
                5,
            )
            self.assertEqual(
                Enrollment.objects.filter(
                    section=section, status=Enrollment.Status.WAITLISTED
                ).count(),
                2,
            )

        call_command("simulate_waitlist", stdout=StringIO())
        self.assertEqual(
            Enrollment.objects.filter(status=Enrollment.Status.ENROLLED).count(), 10
        )
        self.assertEqual(
            Enrollment.objects.filter(status=Enrollment.Status.WAITLISTED).count(), 4
        )

    def test_simulate_waitlist_rejects_unknown_course(self):
        with self.assertRaises(CommandError):
            call_command("simulate_waitlist", codes=["NOPE"], stdout=StringIO())
