from datetime import date, timedelta
from io import StringIO

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase

from .models import Course, Section, Semester, TimeSlot


class SeedDemoCommandTests(TestCase):
    def run_seed(self):
        call_command("seed_demo", stdout=StringIO())

    def test_seed_is_idempotent_and_fills_descriptions(self):
        self.run_seed()
        first = (
            Course.objects.count(),
            Section.objects.count(),
            TimeSlot.objects.count(),
        )
        self.assertGreaterEqual(Course.objects.count(), 10)
        self.assertEqual(
            Course.objects.exclude(description="").count(), Course.objects.count()
        )
        self.assertTrue(Semester.objects.get(name="115-1").is_active)

        self.run_seed()

        second = (
            Course.objects.count(),
            Section.objects.count(),
            TimeSlot.objects.count(),
        )
        self.assertEqual(first, second)

    def test_seed_sets_eighteen_week_class_dates(self):
        self.run_seed()

        sem = Semester.objects.get(name="115-1")
        self.assertIsNotNone(sem.start_date)
        self.assertEqual(sem.start_date.weekday(), 0)
        self.assertEqual(
            sem.end_date,
            sem.start_date + timedelta(weeks=18) - timedelta(days=1),
        )


class SemesterValidationTests(TestCase):
    def test_end_date_before_start_date_is_invalid(self):
        sem = Semester(
            name="115-1",
            start_date=date(2026, 9, 14),
            end_date=date(2026, 9, 1),
        )
        with self.assertRaises(ValidationError):
            sem.full_clean()
