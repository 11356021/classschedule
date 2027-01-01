from django.conf import settings
from django.db import models

from courses.models import Section


class Enrollment(models.Model):
    class Status(models.TextChoices):
        ENROLLED = "ENROLLED", "Enrolled"
        WAITLISTED = "WAITLISTED", "Waitlisted"
        DROPPED = "DROPPED", "Dropped"

    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="enrollments")
    section = models.ForeignKey(Section, on_delete=models.CASCADE, related_name="enrollments")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ENROLLED)
    enrolled_at = models.DateTimeField(auto_now_add=True)
    dropped_at = models.DateTimeField(null=True, blank=True)
    waitlisted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ("student", "section")

    def __str__(self):
        return f"{self.student.username} - {self.section} [{self.status}]"


class Notice(models.Model):
    class Kind(models.TextChoices):
        PROMOTED = "PROMOTED", "遞補成功"
        SKIPPED_CONFLICT = "SKIPPED_CONFLICT", "遞補跳過：時段衝堂"
        SKIPPED_CREDITS = "SKIPPED_CREDITS", "遞補跳過：超過學分上限"

    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notices"
    )
    section = models.ForeignKey(Section, on_delete=models.CASCADE, related_name="notices")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    message = models.CharField(max_length=255)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.student.username} - {self.get_kind_display()}"
