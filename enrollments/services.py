from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from accounts.services import get_credit_limit
from courses.models import Section, TimeSlot
from enrollments.models import Enrollment, Notice


def times_overlap(ts1_start, ts1_end, ts2_start, ts2_end):
    return ts1_start < ts2_end and ts2_start < ts1_end


def get_enrolled_slots(student):
    """回傳學生已選課程的 (時段, 課程) 清單，供多次檢查衝堂使用。"""
    enrolled_sections = (
        Section.objects.filter(
            enrollments__student=student,
            enrollments__status=Enrollment.Status.ENROLLED,
        )
        .select_related("course")
        .prefetch_related("timeslots")
        .distinct()
    )
    return [
        (slot, enrolled_section)
        for enrolled_section in enrolled_sections
        for slot in enrolled_section.timeslots.all()
    ]


def find_conflict(section, enrolled_slots):
    """回傳第一個與 section 衝堂的已選課程；沒有衝堂則回傳 None。"""
    for slot in section.timeslots.all():
        for enrolled_slot, enrolled_section in enrolled_slots:
            if slot.weekday == enrolled_slot.weekday and times_overlap(
                slot.start_time,
                slot.end_time,
                enrolled_slot.start_time,
                enrolled_slot.end_time,
            ):
                return enrolled_section
    return None


def has_time_conflict(student, section):
    return find_conflict(section, get_enrolled_slots(student)) is not None


def current_enrolled_credits(student):
    return Enrollment.objects.filter(
        student=student, status=Enrollment.Status.ENROLLED
    ).aggregate(total=Sum("section__course__credits"))["total"] or 0


def would_exceed_credit_limit(student, section, current_credits=None):
    limit = get_credit_limit(student)
    if current_credits is None:
        current_credits = current_enrolled_credits(student)
    return current_credits + section.course.credits > limit


def is_enrollment_open(section):
    sem = section.semester
    if not sem.is_active:
        return False
    now = timezone.now()
    if sem.enroll_start and now < sem.enroll_start:
        return False
    if sem.enroll_end and now > sem.enroll_end:
        return False
    return True


def _enrolled_count(section):
    return Enrollment.objects.filter(
        section=section, status=Enrollment.Status.ENROLLED
    ).count()


def _add_notice(student, kind, section, message):
    """在同一筆 transaction 內建立通知，確保遞補失敗時不會留下通知。"""
    return Notice.objects.create(
        student=student, section=section, kind=kind, message=message
    )


def _promote_waitlist(section):
    """依候補順序遞補，跳過目前衝堂或超學分者並寄通知；回傳遞補到的 Enrollment 或 None。"""
    course_label = f"{section.course.code} {section.course.name}"
    waitlisted = (
        Enrollment.objects.filter(section=section, status=Enrollment.Status.WAITLISTED)
        .select_related("student", "section__course")
        .order_by("waitlisted_at", "id")
    )
    for entry in waitlisted:
        slots = get_enrolled_slots(entry.student)
        conflict = find_conflict(section, slots)
        if conflict:
            _add_notice(
                entry.student,
                Notice.Kind.SKIPPED_CONFLICT,
                section,
                f"「{course_label}」有空缺釋出，但與已選的「{conflict.course.code} {conflict.course.name}」時段衝堂，已跳過此次遞補。",
            )
            continue
        if would_exceed_credit_limit(entry.student, section):
            _add_notice(
                entry.student,
                Notice.Kind.SKIPPED_CREDITS,
                section,
                f"「{course_label}」有空缺釋出，但加選後會超過學分上限，已跳過此次遞補。",
            )
            continue
        entry.status = Enrollment.Status.ENROLLED
        entry.enrolled_at = timezone.now()
        entry.dropped_at = None
        entry.waitlisted_at = None
        entry.save(update_fields=["status", "enrolled_at", "dropped_at", "waitlisted_at"])
        _add_notice(
            entry.student,
            Notice.Kind.PROMOTED,
            section,
            f"「{course_label}」已遞補成功，請至「我的課表」確認。",
        )
        return entry
    return None


def enroll_student(student, section):
    with transaction.atomic():
        section = Section.objects.select_for_update().select_related("semester", "course").get(
            pk=section.pk
        )
        existing = (
            Enrollment.objects.select_for_update()
            .filter(student=student, section=section)
            .first()
        )
        if existing:
            if existing.status == Enrollment.Status.ENROLLED:
                return False, "你已加選此課程。"
            if existing.status == Enrollment.Status.WAITLISTED:
                return False, "你已在此課程候補名單中。"
            # DROPPED: allow re-enroll by reusing the same row (keeps unique constraint)
            enrollment = existing
        else:
            enrollment = Enrollment(student=student, section=section)

        if not is_enrollment_open(section):
            return False, "目前不在此學期的選課時間內。"

        # 候補不佔學分、不算衝堂；遞補為 ENROLLED 時才檢查。
        if _enrolled_count(section) >= section.capacity:
            enrollment.status = Enrollment.Status.WAITLISTED
            enrollment.waitlisted_at = timezone.now()
            enrollment.dropped_at = None
            if enrollment.pk:
                enrollment.save(update_fields=["status", "waitlisted_at", "dropped_at"])
            else:
                enrollment.save()
            return True, "課程人數已滿，已列入候補名單。"

        conflict = find_conflict(section, get_enrolled_slots(student))
        if conflict:
            return False, f"與「{conflict.course.code} {conflict.course.name}」時段衝堂。"
        if would_exceed_credit_limit(student, section):
            return False, "超過學分上限。"

        enrollment.status = Enrollment.Status.ENROLLED
        enrollment.enrolled_at = timezone.now()
        enrollment.dropped_at = None
        enrollment.waitlisted_at = None
        if enrollment.pk:
            enrollment.save(update_fields=["status", "enrolled_at", "dropped_at", "waitlisted_at"])
        else:
            enrollment.save()
        return True, "加選成功。"


def drop_student(student, enrollment):
    with transaction.atomic():
        enrollment = Enrollment.objects.select_for_update().select_related(
            "section__semester", "section__course"
        ).get(pk=enrollment.pk)
        if enrollment.student_id != student.id:
            return False, "不能操作他人的課程紀錄。"
        if enrollment.status == Enrollment.Status.DROPPED:
            return False, "此課程已不是修課中或候補中狀態。"
        if not is_enrollment_open(enrollment.section):
            return False, "目前不在此學期的選課/退選時間內。"

        was_enrolled = enrollment.status == Enrollment.Status.ENROLLED
        enrollment.status = Enrollment.Status.DROPPED
        enrollment.dropped_at = timezone.now()
        enrollment.waitlisted_at = None
        enrollment.save(update_fields=["status", "dropped_at", "waitlisted_at"])

        if was_enrolled:
            _promote_waitlist(enrollment.section)

        if was_enrolled:
            return True, "退選成功。"
        return True, "已取消候補。"
