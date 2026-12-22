from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render

from accounts.services import get_credit_limit, get_or_create_profile
from courses.models import Section, Semester, TimeSlot
from enrollments.models import Enrollment, Notice
from enrollments.services import (
    drop_student,
    enroll_student,
    find_conflict,
    get_enrolled_slots,
)

WEEKDAYS = list(TimeSlot.WEEKDAY_LABELS.items())


def build_week_grid(enrollments):
    enrollment_slots = [
        (enrollment, slot)
        for enrollment in enrollments
        for slot in enrollment.section.timeslots.all()
    ]
    time_rows = sorted({(slot.start_time, slot.end_time) for _, slot in enrollment_slots})
    grid = []
    for start_time, end_time in time_rows:
        cells = []
        for weekday, _label in WEEKDAYS:
            cells.append([
                {"enrollment": enrollment, "slot": slot}
                for enrollment, slot in enrollment_slots
                if slot.weekday == weekday
                and slot.start_time == start_time
                and slot.end_time == end_time
            ])
        grid.append({"start_time": start_time, "end_time": end_time, "cells": cells})
    return grid


@login_required
def course_list(request):
    semester_id = request.GET.get("semester")
    keyword = request.GET.get("q", "").strip()
    department = request.GET.get("department", "").strip()
    semesters = Semester.objects.all().order_by("-name")
    if semester_id:
        semester = get_object_or_404(Semester, pk=semester_id)
    else:
        semester = semesters.filter(is_active=True).first() or semesters.first()
    sections = (
        Section.objects.filter(semester=semester)
        .select_related("course", "teacher")
        .prefetch_related("timeslots")
        .annotate(
            enrolled_count=Count(
                "enrollments",
                filter=Q(enrollments__status=Enrollment.Status.ENROLLED),
            ),
            waitlisted_count=Count(
                "enrollments",
                filter=Q(enrollments__status=Enrollment.Status.WAITLISTED),
            ),
        )
        .order_by("course__code")
        if semester
        else Section.objects.none()
    )
    departments = list(
        sections.exclude(course__department="")
        .values_list("course__department", flat=True)
        .distinct()
        .order_by("course__department")
    )
    if keyword:
        sections = sections.filter(
            Q(course__code__icontains=keyword)
            | Q(course__name__icontains=keyword)
            | Q(course__description__icontains=keyword)
            | Q(teacher__username__icontains=keyword)
            | Q(teacher__first_name__icontains=keyword)
            | Q(teacher__last_name__icontains=keyword)
        )
    if department:
        sections = sections.filter(course__department=department)
    statuses = list(
        Enrollment.objects.filter(student=request.user).values_list("section_id", "status")
    )
    enrolled_section_ids = {
        section_id for section_id, status in statuses if status == Enrollment.Status.ENROLLED
    }
    waitlisted_section_ids = {
        section_id for section_id, status in statuses if status == Enrollment.Status.WAITLISTED
    }
    dropped_section_ids = {
        section_id for section_id, status in statuses if status == Enrollment.Status.DROPPED
    }
    sections = list(sections)
    current_credits = (
        Enrollment.objects.filter(
            student=request.user, status=Enrollment.Status.ENROLLED
        ).aggregate(total=Sum("section__course__credits"))["total"]
        or 0
    )
    credit_limit = get_credit_limit(request.user)
    enrolled_slots = get_enrolled_slots(request.user)
    available_count = 0
    for section in sections:
        section.block_reason = ""
        section.block_detail = ""
        section.is_full = section.enrolled_count >= section.capacity
        if section.id in enrolled_section_ids or section.id in waitlisted_section_ids:
            continue
        # 額滿時一律可候補，衝堂／學分上限留待遞補時檢查
        if section.is_full:
            continue
        conflict = find_conflict(section, enrolled_slots)
        if conflict:
            section.block_reason = "時段衝堂"
            section.block_detail = (
                f"與 {conflict.course.code} {conflict.course.name} 衝堂"
            )
            continue
        new_total = current_credits + section.course.credits
        if new_total > credit_limit:
            section.block_reason = "超過上限"
            section.block_detail = f"加選後 {new_total}/{credit_limit} 學分"
            continue
        available_count += 1
    return render(request, "enrollments/course_list.html", {
        "semesters": semesters,
        "semester": semester,
        "sections": sections,
        "departments": departments,
        "keyword": keyword,
        "selected_department": department,
        "has_filters": bool(keyword or department),
        "enrolled_section_ids": enrolled_section_ids,
        "waitlisted_section_ids": waitlisted_section_ids,
        "dropped_section_ids": dropped_section_ids,
        "current_credits": current_credits,
        "credit_limit": credit_limit,
        "available_count": available_count,
    })


@login_required
def enroll(request, section_id):
    if request.method != "POST":
        return redirect("course_list")
    section = get_object_or_404(Section, pk=section_id)
    ok, msg = enroll_student(request.user, section)
    if ok:
        messages.success(request, msg)
    else:
        messages.error(request, msg)
    return redirect("course_list")


@login_required
def drop(request, enrollment_id):
    if request.method != "POST":
        return redirect("my_schedule")
    enrollment = get_object_or_404(Enrollment, pk=enrollment_id)
    ok, msg = drop_student(request.user, enrollment)
    if ok:
        messages.success(request, msg)
    else:
        messages.error(request, msg)
    return redirect("my_schedule")


@login_required
def my_schedule(request):
    enrollments = list(
        Enrollment.objects.filter(student=request.user, status=Enrollment.Status.ENROLLED)
        .select_related("section__course", "section__semester", "section__teacher")
        .prefetch_related("section__timeslots")
        .order_by("section__course__code")
    )
    waitlisted = list(
        Enrollment.objects.filter(student=request.user, status=Enrollment.Status.WAITLISTED)
        .select_related("section__course", "section__semester", "section__teacher")
        .prefetch_related("section__timeslots")
        .order_by("waitlisted_at", "id")
    )
    total_credits = sum(enrollment.section.course.credits for enrollment in enrollments)
    credit_limit = get_or_create_profile(request.user).credit_limit
    return render(request, "enrollments/my_schedule.html", {
        "enrollments": enrollments,
        "waitlisted": waitlisted,
        "course_count": len(enrollments),
        "total_credits": total_credits,
        "credit_limit": credit_limit,
        "remaining_credits": credit_limit - total_credits,
        "weekdays": WEEKDAYS,
        "grid": build_week_grid(enrollments),
    })


@login_required
def enrollment_history(request):
    enrollments = (
        Enrollment.objects.filter(student=request.user)
        .select_related("section__course", "section__semester", "section__teacher")
        .prefetch_related("section__timeslots")
        .order_by("-enrolled_at")
    )
    return render(request, "enrollments/history.html", {
        "enrollments": enrollments,
        "enrolled_count": enrollments.filter(status=Enrollment.Status.ENROLLED).count(),
        "waitlisted_count": enrollments.filter(status=Enrollment.Status.WAITLISTED).count(),
        "dropped_count": enrollments.filter(status=Enrollment.Status.DROPPED).count(),
    })


@login_required
def notices(request):
    if request.method == "POST":
        if request.POST.get("mark_all"):
            updated = Notice.objects.filter(
                student=request.user, is_read=False
            ).update(is_read=True)
            if updated:
                messages.success(request, "已將所有通知標記為已讀。")
        else:
            notice_id = request.POST.get("notice_id", "")
            if notice_id.isdigit():
                updated = Notice.objects.filter(
                    pk=notice_id, student=request.user, is_read=False
                ).update(is_read=True)
                if updated:
                    messages.success(request, "已標記為已讀。")
        return redirect("notices")

    items = list(
        Notice.objects.filter(student=request.user)
        .select_related("section__course")
    )
    unread_count = sum(1 for notice in items if not notice.is_read)
    return render(request, "enrollments/notices.html", {
        "notices": items,
        "unread_count": unread_count,
    })
