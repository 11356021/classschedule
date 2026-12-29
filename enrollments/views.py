from datetime import time, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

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
DEFAULT_PERIODS = [
    (time(9, 10), time(12, 0)),
    (time(13, 10), time(15, 0)),
    (time(15, 10), time(17, 0)),
    (time(18, 10), time(21, 0)),
]


def build_week_grid(enrollments):
    """固定節次為底的 7 天課表；超出固定節次的時段會另開一列。"""
    enrollment_slots = [
        (enrollment, slot)
        for enrollment in enrollments
        for slot in enrollment.section.timeslots.all()
    ]
    time_rows = set(DEFAULT_PERIODS)
    for _, slot in enrollment_slots:
        if not any(
            start <= slot.start_time and slot.end_time <= end
            for start, end in DEFAULT_PERIODS
        ):
            time_rows.add((slot.start_time, slot.end_time))
    grid = []
    for start_time, end_time in sorted(time_rows):
        cells = []
        for weekday, _label in WEEKDAYS:
            cells.append([
                {"enrollment": enrollment, "slot": slot}
                for enrollment, slot in enrollment_slots
                if slot.weekday == weekday
                and start_time <= slot.start_time
                and slot.end_time <= end_time
            ])
        grid.append({"start_time": start_time, "end_time": end_time, "cells": cells})
    return grid


def _course_list_url(semester_id, keyword, department, plan_ids=()):
    params = {}
    if semester_id:
        params["semester"] = semester_id
    if keyword:
        params["q"] = keyword
    if department:
        params["department"] = department
    if plan_ids:
        params["plan"] = list(plan_ids)
    query = urlencode(params, doseq=True)
    return reverse("course_list") + (f"?{query}" if query else "")


def _parse_plan_ids(request):
    plan_ids = []
    for raw in request.GET.getlist("plan"):
        value = int(raw) if raw.isdigit() else None
        if value and value not in plan_ids:
            plan_ids.append(value)
    return plan_ids


def _ics_escape(value):
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("\r\n", r"\n")
        .replace("\n", r"\n")
        .replace(";", r"\;")
        .replace(",", r"\,")
    )


@login_required
def course_list(request):
    semester_id = request.GET.get("semester")
    keyword = request.GET.get("q", "").strip()
    department = request.GET.get("department", "").strip()
    plan_ids = _parse_plan_ids(request)
    base_params = (semester_id, keyword, department)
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
    for section in sections:
        section.add_plan_url = _course_list_url(*base_params, plan_ids + [section.id])
        section.remove_plan_url = _course_list_url(
            *base_params, [pid for pid in plan_ids if pid != section.id]
        )

    plan_sections = {
        section.id: section
        for section in Section.objects.filter(pk__in=plan_ids)
        .select_related("course", "teacher")
        .prefetch_related("timeslots")
        .annotate(
            enrolled_count=Count(
                "enrollments",
                filter=Q(enrollments__status=Enrollment.Status.ENROLLED),
            ),
        )
    }
    plan_items = []
    plan_entries = list(
        Enrollment.objects.filter(
            student=request.user, status=Enrollment.Status.ENROLLED
        )
        .select_related("section__course")
        .prefetch_related("section__timeslots")
    )
    planned_slots = []
    planned_credits = 0
    for pid in plan_ids:
        section = plan_sections.get(pid)
        if not section or section.id in enrolled_section_ids or section.id in waitlisted_section_ids:
            continue
        conflict = find_conflict(section, enrolled_slots + planned_slots)
        new_total = current_credits + planned_credits + section.course.credits
        over_credit = new_total > credit_limit
        is_full = section.enrolled_count >= section.capacity
        if conflict:
            status = "時段衝堂"
            detail = f"與 {conflict.course.code} {conflict.course.name} 衝堂"
        elif over_credit:
            status = "超過上限"
            detail = f"加選後 {new_total}/{credit_limit} 學分"
        elif is_full:
            status = "可候補"
            detail = "名額已滿，加選後將列入候補"
        else:
            status = "可加選"
            detail = ""
        remaining_plan = [other for other in plan_ids if other != pid]
        plan_items.append({
            "section": section,
            "status": status,
            "detail": detail,
            "conflict": bool(conflict),
            "over_credit": over_credit,
            "is_full": is_full,
            "remove_url": _course_list_url(*base_params, remaining_plan),
            "plan_hidden": remaining_plan,
        })
        if not conflict:
            planned_slots.extend((slot, section) for slot in section.timeslots.all())
            planned_credits += section.course.credits
        plan_entries.append(SimpleNamespace(
            section=section,
            planned=True,
            conflict=bool(conflict),
            over_credit=over_credit,
        ))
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
        "plan_ids": plan_ids,
        "plan_items": plan_items,
        "plan_grid": build_week_grid(plan_entries),
        "planned_credits": planned_credits,
        "plan_total_credits": current_credits + planned_credits,
        "plan_clear_url": _course_list_url(*base_params),
        "weekdays": WEEKDAYS,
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
    plan_ids = [raw for raw in request.POST.getlist("plan") if raw.isdigit()]
    remaining_plan = [pid for pid in dict.fromkeys(plan_ids) if int(pid) != section_id]
    url = reverse("course_list")
    if remaining_plan:
        url += "?" + urlencode({"plan": remaining_plan}, doseq=True)
    return redirect(url)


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


RRULE_BYDAY = {
    1: "MO", 2: "TU", 3: "WE", 4: "TH", 5: "FR", 6: "SA", 7: "SU",
}
DEFAULT_SEMESTER_WEEKS = 18


def _ics_semester_range(semester, today):
    start_date = semester.start_date or (today - timedelta(days=today.weekday()))
    end_date = semester.end_date
    if end_date is None or end_date < start_date:
        end_date = start_date + timedelta(weeks=DEFAULT_SEMESTER_WEEKS) - timedelta(days=1)
    return start_date, end_date


@login_required
def my_schedule_ics(request):
    enrollments = (
        Enrollment.objects.filter(student=request.user, status=Enrollment.Status.ENROLLED)
        .select_related("section__course", "section__semester")
        .prefetch_related("section__timeslots")
        .order_by("section__course__code")
    )
    today = timezone.localdate()
    stamp = timezone.now().strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//classschedule//My Schedule//ZH",
        "CALSCALE:GREGORIAN",
        "X-WR-CALNAME:我的課表",
        "X-WR-TIMEZONE:Asia/Taipei",
        "BEGIN:VTIMEZONE",
        "TZID:Asia/Taipei",
        "BEGIN:STANDARD",
        "DTSTART:19700101T000000",
        "TZOFFSETFROM:+0800",
        "TZOFFSETTO:+0800",
        "TZNAME:CST",
        "END:STANDARD",
        "END:VTIMEZONE",
    ]
    for enrollment in enrollments:
        section = enrollment.section
        course = section.course
        start_date, end_date = _ics_semester_range(section.semester, today)
        for slot in section.timeslots.all():
            first_date = start_date + timedelta(
                days=(slot.weekday - 1 - start_date.weekday()) % 7
            )
            if first_date > end_date:
                continue
            count = (end_date - first_date).days // 7 + 1
            date_str = first_date.strftime("%Y%m%d")
            lines.extend([
                "BEGIN:VEVENT",
                f"UID:enrollment-{enrollment.id}-slot-{slot.id}@classschedule.local",
                f"DTSTAMP:{stamp}",
                f"DTSTART;TZID=Asia/Taipei:{date_str}T{slot.start_time.strftime('%H%M00')}",
                f"DTEND;TZID=Asia/Taipei:{date_str}T{slot.end_time.strftime('%H%M00')}",
                f"RRULE:FREQ=WEEKLY;BYDAY={RRULE_BYDAY[slot.weekday]};COUNT={count}",
                f"SUMMARY:{_ics_escape(f'{course.code} {course.name}')}",
                f"LOCATION:{_ics_escape(slot.location)}",
                "END:VEVENT",
            ])
    lines.append("END:VCALENDAR")
    response = HttpResponse(
        "\r\n".join(lines) + "\r\n", content_type="text/calendar; charset=utf-8"
    )
    response["Content-Disposition"] = 'attachment; filename="my_schedule.ics"'
    return response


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
