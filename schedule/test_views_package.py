"""Пакет schedule.views и подписи моделей (раунд 47)."""

from datetime import time
from importlib import import_module

from django.conf import settings
from django.test import SimpleTestCase

from .models import BreakHours, Day, StudyHours

MODULES = (
    "common", "calendar_pages", "cards", "schedule_pages", "editor",
    "changes_pages", "users", "workshop", "log_page",
    "notifications_page", "bulk_pages", "memos_pages", "picker_pages",
)


class ViewsPackageTests(SimpleTestCase):
    def test_every_module_imports(self):
        for name in MODULES:
            import_module(f"schedule.views.{name}")

    def test_every_url_view_is_exposed_by_package(self):
        views = import_module("schedule.views")
        urls = import_module("schedule.urls")

        for pattern in urls.urlpatterns:
            self.assertTrue(
                callable(pattern.callback), str(pattern.pattern)
            )
            callback = pattern.callback

            # из пакета views берутся только его собственные страницы; вход,
            # регистрация, справка и т. п. живут в своих модулях
            if callback.__module__.startswith("schedule.views"):
                self.assertTrue(hasattr(views, callback.__name__), str(pattern.pattern))

    def test_old_names_still_reachable(self):
        views = import_module("schedule.views")

        for name in ("staff_required", "csrf_failed", "group_edit",
                     "workshop", "users_roles", "timezone"):
            self.assertTrue(hasattr(views, name), name)

    def test_csrf_failure_view_resolves(self):
        module, _, name = settings.CSRF_FAILURE_VIEW.rpartition(".")
        self.assertTrue(callable(getattr(import_module(module), name)))

    def test_no_module_is_huge(self):
        folder = settings.BASE_DIR / "schedule" / "views"

        for path in folder.glob("*.py"):
            lines = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLess(lines, 1200, path.name)

    def test_old_single_file_is_gone(self):
        self.assertFalse(
            (settings.BASE_DIR / "schedule" / "views.py").exists(),
            "Удалите старый schedule/views.py: пакет views/ его заменил.",
        )


class ModelLabelTests(SimpleTestCase):
    def test_hours_have_readable_labels(self):
        lesson = StudyHours(
            pair_number=2, pair_start_time=time(9, 40),
            pair_end_time=time(11, 10),
        )
        pause = BreakHours(
            break_number=1, break_start_time=time(9, 30),
            break_end_time=time(9, 40),
        )

        self.assertEqual(str(lesson), "Пара 2: 09:40–11:10")
        self.assertEqual(str(pause), "Перемена 1: 09:30–09:40")

    def test_day_has_label(self):
        self.assertEqual(
            str(Day(group_id=3, weekday_id=2, pair_number=1)),
            "3: день 2, пара 1",
        )
