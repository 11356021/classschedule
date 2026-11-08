from django.db.models import Sum
from django.utils import timezone

from accounts.services import get_credit_limit
from courses.models import Section, TimeSlot
from enrollments.models import Enrollment


def times_overlap(ts1_start, ts1_end, ts2_start, ts2_end):
    return ts1_start < ts2_end and ts2_start < ts1_end


def get_enrolled_slots(student):
    """回傳學生已選課程的 (時段, 課程) 清單，供批次檢查衝堂使用。"""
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
    """回傳第一個與 section 衝堂的已選課程，沒有衝突時回傳 None。"""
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


def would_exceed_credit_limit(student, section):
    limit = get_credit_limit(student)
    current = Enrollment.objects.filter(student=student, status=Enrollment.Status.ENROLLED).aggregate(
        total=Sum("section__course__credits")
    )["total"] or 0
    return current + section.course.credits > limit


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


def enroll_student(student, section):
    existing = Enrollment.objects.filter(student=student, section=section).first()
    if existing:
        if existing.status == Enrollment.Status.ENROLLED:
            return False, "您已加選此課程。"
        return False, "您曾退選此課程，不得重新加選。"
    if not is_enrollment_open(section):
        return False, "目前非加選期間，無法加選。"
    conflict = find_conflict(section, get_enrolled_slots(student))
    if conflict:
        return False, f"與「{conflict.course.code} {conflict.course.name}」時段衝堂。"
    if would_exceed_credit_limit(student, section):
        return False, "超過學分上限。"
    count_enrolled = Enrollment.objects.filter(section=section, status=Enrollment.Status.ENROLLED).count()
    if count_enrolled >= section.capacity:
        return False, "課程名額已滿。"
    Enrollment.objects.create(student=student, section=section, status=Enrollment.Status.ENROLLED)
    return True, "加選成功。"


def drop_student(student, enrollment):
    if enrollment.student_id != student.id:
        return False, "不得退選他人的課程。"
    if enrollment.status != Enrollment.Status.ENROLLED:
        return False, "此課程已退選。"
    if not is_enrollment_open(enrollment.section):
        return False, "目前非加退選期間，無法退選。"
    enrollment.status = Enrollment.Status.DROPPED
    enrollment.dropped_at = timezone.now()
    enrollment.save(update_fields=["status", "dropped_at"])
    return True, "退選成功。"
