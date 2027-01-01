from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import Profile
from courses.models import Section
from enrollments.models import Enrollment

DEFAULT_CODES = ("IM101", "BA101")
DEMO_PASSWORD = "demo12345"


class Command(BaseCommand):
    help = "建立模擬學生，把指定課程塞滿並預放候補生，方便測試加退選與遞補（可重複執行）。"

    def add_arguments(self, parser):
        parser.add_argument(
            "--codes",
            nargs="+",
            default=list(DEFAULT_CODES),
            help="要模擬的課程代碼（預設：IM101 BA101）",
        )
        parser.add_argument(
            "--capacity",
            type=int,
            default=5,
            help="這幾門課的名額上限（預設：5）",
        )
        parser.add_argument(
            "--waitlist",
            type=int,
            default=2,
            help="每門課至少要維持幾位候補學生（預設：2）",
        )
        parser.add_argument(
            "--semester",
            default=None,
            help="學期名稱（預設：目前開放選課的學期）",
        )

    def handle(self, *args, **options):
        if options["capacity"] < 1 or options["waitlist"] < 0:
            raise CommandError("--capacity 需 >= 1，--waitlist 需 >= 0。")

        semester_name = options["semester"]
        filters = {"course__code__in": options["codes"]}
        if semester_name:
            filters["semester__name"] = semester_name
        else:
            filters["semester__is_active"] = True
        sections = list(
            Section.objects.filter(**filters)
            .select_related("course", "semester")
            .prefetch_related("timeslots")
        )
        found_codes = {s.course.code for s in sections}
        missing = [code for code in options["codes"] if code not in found_codes]
        if missing:
            raise CommandError("找不到課程：" + "、".join(missing) + "（可先執行 seed_demo）。")

        user_model = get_user_model()
        needed = max(50, options["capacity"] + options["waitlist"])
        students = []
        password_hash = make_password(DEMO_PASSWORD)
        for i in range(1, needed + 1):
            username = f"sim{i:02d}"
            student, created = user_model.objects.get_or_create(
                username=username,
                defaults={"first_name": f"模擬學生{i:02d}", "password": password_hash},
            )
            Profile.objects.update_or_create(
                user=student, defaults={"role": Profile.Role.STUDENT}
            )
            students.append(student)

        now = timezone.now()
        for section in sections:
            section.capacity = options["capacity"]
            section.save(update_fields=["capacity"])

            enrolled_count = Enrollment.objects.filter(
                section=section, status=Enrollment.Status.ENROLLED
            ).count()
            used_ids = set(
                Enrollment.objects.filter(section=section).values_list("student_id", flat=True)
            )
            for student in students:
                if enrolled_count >= section.capacity:
                    break
                if student.id in used_ids:
                    continue
                Enrollment.objects.update_or_create(
                    student=student,
                    section=section,
                    defaults={
                        "status": Enrollment.Status.ENROLLED,
                        "dropped_at": None,
                        "waitlisted_at": None,
                    },
                )
                enrolled_count += 1
                used_ids.add(student.id)

            waitlisted_count = Enrollment.objects.filter(
                section=section, status=Enrollment.Status.WAITLISTED
            ).count()
            extra = [s for s in students if s.id not in used_ids]
            to_add = max(0, options["waitlist"] - waitlisted_count)
            for index, student in enumerate(extra[:to_add]):
                Enrollment.objects.update_or_create(
                    student=student,
                    section=section,
                    defaults={
                        "status": Enrollment.Status.WAITLISTED,
                        "dropped_at": None,
                        "waitlisted_at": now + timedelta(seconds=index),
                    },
                )

            final_enrolled = Enrollment.objects.filter(
                section=section, status=Enrollment.Status.ENROLLED
            ).count()
            final_waitlisted = Enrollment.objects.filter(
                section=section, status=Enrollment.Status.WAITLISTED
            ).count()
            self.stdout.write(self.style.SUCCESS(
                f"{section.course.code} {section.course.name}（{section.semester.name}）："
                f"名額 {section.capacity}，已選 {final_enrolled} 人，候補 {final_waitlisted} 人。"
            ))

        self.stdout.write(
            f"模擬學生帳號為 sim01、sim02 …（密碼 {DEMO_PASSWORD}），可登入查看候補或通知。"
        )
