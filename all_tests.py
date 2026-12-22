"""Все тесты RASPISITE одним файлом для запуска.

Положите файл рядом с manage.py (C:\\RASPISITE\\all_tests.py) и запустите:

    python all_tests.py                 # все тесты
    python all_tests.py -v 2            # подробно
    python all_tests.py --failfast      # остановиться на первой ошибке
    python all_tests.py --parallel 4    # в несколько процессов (быстрее)
    python all_tests.py --slow-hash     # настоящие хэши паролей (по умолчанию быстрые)
    python all_tests.py diary           # только пакет (diary, schedule, database)
    python all_tests.py schedule.test_pdf_io   # один модуль

или обычным способом Django: python manage.py test all_tests

После прогона короткий отчёт об упавших тестах пишется в test_report.txt
(рядом с manage.py): имя теста и последние строки ошибки, без огромных HTML.
Консоль Windows обрезает длинный вывод, поэтому присылайте этот файл.

Сам файл тестов не содержит: он находит и запускает все модули test*.py
пакетов diary, schedule и database, поэтому новые тестовые файлы подхватываются
сами, а исходные файлы тестов остаются на своих местах (это нужно, потому что
они импортируют друг у друга общие классы).
"""

import importlib
import os
import pkgutil
import sys
import unittest

PACKAGES = ("diary", "schedule", "database")
ROOT = os.path.dirname(os.path.abspath(__file__))


def test_module_names(packages=PACKAGES):
    """Имена всех модулей tests / test_* в указанных пакетах (по алфавиту)."""
    names = []

    for package in packages:
        module = importlib.import_module(package)

        for info in pkgutil.iter_modules(module.__path__):
            if info.name == "tests" or info.name.startswith("test_"):
                names.append(f"{package}.{info.name}")

    return sorted(names)


def load_tests(loader, standard_tests, pattern):
    """Протокол load_tests: собрать один набор из всех тестовых модулей."""
    suite = unittest.TestSuite()

    for name in test_module_names():
        suite.addTests(loader.loadTestsFromName(name))

    return suite


REPORT = os.path.join(ROOT, "test_report.txt")
LINE = 300
TAIL = 14


def _short(traceback):
    """Последние строки трейсбека, каждая не длиннее LINE знаков."""
    lines = [line[:LINE] for line in str(traceback).splitlines() if line.strip()]

    return "\n".join(lines[-TAIL:])


def write_report(result, path=REPORT):
    """Пишет в файл сводку и по абзацу на каждый упавший тест."""
    failures = [("FAIL", test, tb) for test, tb in result.failures]
    errors = [("ERROR", test, tb) for test, tb in result.errors]
    skipped = len(getattr(result, "skipped", []))

    with open(path, "w", encoding="utf-8") as handle:
        handle.write(
            f"Тестов: {result.testsRun}; FAIL: {len(failures)}; "
            f"ERROR: {len(errors)}; пропущено: {skipped}\n"
        )

        handle.writelines(f"\n{'=' * 70}\n{kind}: {test}\n{_short(tb)}\n" for kind, test, tb in errors + failures)

    return path


def main(argv):
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

    import django
    from django.test.runner import DiscoverRunner
    from django.test.utils import override_settings

    django.setup()

    labels = []
    options = {}
    slow_hash = False
    args = list(argv)

    while args:
        arg = args.pop(0)

        if arg in ("-v", "--verbosity") and args:
            options["verbosity"] = int(args.pop(0))
        elif arg == "--failfast":
            options["failfast"] = True
        elif arg == "--keepdb":
            options["keepdb"] = True
        elif arg == "--parallel" and args:
            options["parallel"] = int(args.pop(0))
        elif arg == "--slow-hash":
            slow_hash = True
        else:
            labels.append(arg)

    if not slow_hash:
        # Пароли в тестах хэшируются быстрым хэшем: прогон на порядок короче
        override_settings(
            PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
        ).enable()

    class ReportingRunner(DiscoverRunner):
        def run_suite(self, suite, **kwargs):
            result = super().run_suite(suite, **kwargs)
            print(f"\nОтчёт об упавших тестах: {write_report(result)}")

            return result

    runner = ReportingRunner(**options)

    if not labels:
        labels = ["all_tests"]
    else:
        labels = [
            label for package in labels
            for label in (
                test_module_names((package,)) if package in PACKAGES else [package]
            )
        ]

    failures = runner.run_tests(labels)

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
