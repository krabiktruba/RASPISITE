"""Витрина RASPISITE: ровно две группы, в которых задействован почти весь
функционал сайта.

  * ЭК-1xx — 1 курс, 1 смена, общеобразовательные предметы;
  * ПО-2xx — 2 курс, 2 смена, профессиональные предметы (факультет ПО).

Запуск из корня проекта (рядом с manage.py), с включённым venv:

    python database/seed_showcase.py                  # создать витрину
    python database/seed_showcase.py --weeks 10       # оценки за 10 недель
    python database/seed_showcase.py --accounts show.csv
    python database/seed_showcase.py --clear          # убрать витрину

Что внутри (всё связано настоящими моделями сайта, как после ручной работы):
  * факультеты ЭК и ПО (если они уже есть, берутся ваши), теги преподавателей;
  * 12 преподавателей с учётными записями, кураторы, дежурные, ~26 студентов;
  * пары с описаниями, процентные и зачётные; расписание обеих смен с
    верхней и нижней неделей, особыми кабинетами, парой, стоящей в дне дважды,
    субботой; у ПО прошлая версия расписания (срок действия записей);
  * разовые правки: отмены с причиной, замены преподавателя, переносы;
  * оценки всех типов, «Н», «Б», «З»/«НЗ», курсовая, экзамен и пересдача;
  * прошлый семестр: один закрытый предмет и один законченный, но не
    закрытый (у одного студента нет итога);
  * экзаменационные события всех видов, допуск вручную, пересдача, правила
    допуска и нагрузки, учебный план в часах;
  * периоды (каникулы, сессия, практика), записки в субботней карточке;
  * практика: предприятия, назначения, записи дневника, отчёты в разных
    состояниях, картинка; уведомления и журнал действий.

Ваши данные не трогаются. Логины витрины: showadmin@gmail.com,
showteacher01@gmail.com …, showstudent01@gmail.com …; пароль один
(SHOWCASE_PASSWORD ниже). `--clear` удаляет только созданное этим скриптом.
Это для разработки: на рабочем сервере запускать не нужно.

Элеватор (перевод групп на следующий курс) скрипт не трогает.
"""

import argparse
import csv
import random
import sys
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from database import seed_demo as demo  # noqa: E402

SHOWCASE_PASSWORD = "Show12345"
SUFFIX = " (витрина)"
LOGIN_REGEX = r"^show(admin|teacher[0-9]+|student[0-9]+)@gmail\.com$"
ADMIN_LOGIN = "showadmin@gmail.com"

FACULTIES = {
    "ЭК": ("Экономика", "#16a34a"),
    "ПО": ("Программное обеспечение", "#2563eb"),
}
TEACHER_TAGS = [
    ("Высшая категория", "#16a34a"),
    ("Первая категория", "#2563eb"),
    ("Вторая категория", "#9333ea"),
    ("Совместитель", "#ea580c"),
    ("Мастер производственного обучения", "#0891b2"),
]

# ---------------------------------------------------------------------------
# Люди
# ---------------------------------------------------------------------------

# ключ, ФИО (фамилия, имя, отчество), тег
TEACHERS = [
    ("math", ("Ахметова", "Гульнара", "Бауыржановна"), "Высшая категория"),
    ("rus", ("Соколова", "Ирина", "Павловна"), "Первая категория"),
    ("kaz", ("Кенжебаева", "Аида", "Серикқызы"), "Высшая категория"),
    ("eng", ("Петров", "Дмитрий", "Олегович"), "Совместитель"),
    ("pe", ("Нурпеисов", "Ерлан", "Маратович"), "Вторая категория"),
    ("hist", ("Иванова", "Светлана", "Андреевна"), "Первая категория"),
    ("phys", ("Беков", "Азамат", "Касымович"), "Первая категория"),
    ("prog", ("Ли", "Виктор", "Сергеевич"), "Высшая категория"),
    ("db", ("Дьяченко", "Олег", "Николаевич"), "Первая категория"),
    ("web", ("Мусин", "Тимур", "Русланович"), "Совместитель"),
    ("net", ("Калиев", "Рустем", "Асхатович"), "Вторая категория"),
    ("qa", ("Романова", "Елена", "Викторовна"),
     "Мастер производственного обучения"),
]

STUDENTS_1 = [
    ("Абдрахманов", "Данияр", "Ерланович"), ("Бекенова", "Томирис", "Асылбековна"),
    ("Васильев", "Кирилл", "Игоревич"), ("Гончарова", "Алина", "Сергеевна"),
    ("Жумабаев", "Нурлан", "Куатович"), ("Зайцева", "Мария", "Дмитриевна"),
    ("Исаев", "Арман", "Талгатович"), ("Ким", "Вероника", ""),
    ("Мамытова", "Айдана", "Рахатовна"), ("Назарбеков", "Тимур", "Бахытжанович"),
    ("Орлова", "Дарья", "Алексеевна"), ("Сагындыков", "Алихан", "Нурланович"),
    ("Тихонова", "Полина", "Владимировна"), ("Утебаев", "Айбек", "Маратович"),
]
STUDENTS_2 = [
    ("Аманжолов", "Руслан", "Серикович"), ("Бородин", "Артём", "Юрьевич"),
    ("Волкова", "Екатерина", "Андреевна"), ("Галиев", "Эльдар", "Маратович"),
    ("Дарменова", "Сабина", "Ерлановна"), ("Ермаков", "Игорь", "Петрович"),
    ("Жакупова", "Аружан", "Бериковна"), ("Захаров", "Максим", ""),
    ("Искаков", "Алмас", "Нуржанович"), ("Кузнецова", "Анастасия", "Олеговна"),
    ("Леонтьев", "Павел", "Денисович"), ("Мухамедова", "Лаура", "Асановна"),
]

# Характер студента: вероятность пропуска, средний балл, разброс
ARCHETYPES = [
    (0.02, 91, 5),    # отличник
    (0.05, 79, 8),    # хорошист
    (0.08, 66, 10),   # середняк
    (0.12, 47, 12),   # слабый
    (0.30, 60, 12),   # прогульщик
    (0.04, 83, 7),
    (0.06, 70, 9),    # болел
]
SICK_INDEX = 6

# ---------------------------------------------------------------------------
# Предметы и расписание
# ---------------------------------------------------------------------------

# ключ: (название, преподаватель, процентный/зачётный, описание, лабораторный)
SUBJECTS_1 = {
    "math": ("Математика", "math", "percent", "Алгебра и начала анализа, "
             "геометрия: уравнения, функции, векторы, планиметрия.", False),
    "rus": ("Русский язык и литература", "rus", "percent",
            "Орфография, пунктуация, развитие речи; русская классика.", False),
    "kaz": ("Казахский язык", "kaz", "percent",
            "Грамматика, чтение и устная речь на казахском языке.", False),
    "eng": ("Английский язык", "eng", "percent",
            "Общий английский, уровень A2–B1.", False),
    "pe": ("Физическая культура", "pe", "credit",
           "Общая физическая подготовка; сдаётся зачётом.", False),
    "hist": ("История Казахстана", "hist", "percent",
             "От древности до наших дней.", False),
    "phys": ("Физика", "phys", "percent",
             "Механика, молекулярная физика, электричество.", True),
    "inf": ("Информатика", "phys", "percent",
            "Устройство компьютера, офисные программы, основы алгоритмов.",
            True),
}
SUBJECTS_2 = {
    "prog": ("Программирование", "prog", "percent",
             "Python и основы ООП; в семестре курсовой проект.", True),
    "db": ("Базы данных", "db", "percent",
           "Реляционная модель, SQL, проектирование схемы.", True),
    "web": ("Веб-разработка", "web", "percent",
            "HTML, CSS, JavaScript, основы серверной части.", True),
    "os": ("Операционные системы", "net", "percent",
           "Процессы, память, файловые системы, Linux.", False),
    "net": ("Компьютерные сети", "net", "percent",
            "Модель OSI, адресация, маршрутизация.", False),
    "qa": ("Тестирование ПО", "qa", "percent",
           "Виды тестирования, тест-кейсы, автоматизация.", True),
    "design": ("Основы проектирования", "qa", "credit",
               "UML и архитектура; сдаётся зачётом.", False),
    "eng": ("Профессиональный английский", "eng", "percent",
            "Английский для ИТ: документация, переписка.", False),
    # Предметы прошлого семестра (старая версия расписания)
    "algo": ("Основы алгоритмизации", "prog", "percent",
             "Блок-схемы, сортировки, оценка сложности.", False),
    "it": ("Информационные технологии", "db", "percent",
           "Офисные пакеты, облачные сервисы, информационная безопасность.",
           False),
}

# День недели (1–6): [(номер пары, ключ предмета, неделя 0/1/2, кабинет)]
SCHEDULE_1 = {
    1: [(1, "math", 0, ""), (2, "rus", 0, ""), (3, "eng", 0, ""),
        (4, "pe", 0, "Спортзал")],
    2: [(1, "kaz", 0, ""), (2, "hist", 0, ""), (3, "phys", 1, "Каб. 210"),
        (3, "inf", 2, "Каб. 210"), (4, "math", 0, "")],
    3: [(1, "rus", 0, ""), (2, "math", 0, ""), (3, "eng", 0, "")],
    4: [(1, "phys", 0, "Каб. 210"), (2, "kaz", 0, ""), (3, "hist", 1, ""),
        (3, "inf", 2, "Каб. 210"), (4, "pe", 0, "Спортзал")],
    5: [(1, "math", 0, ""), (2, "rus", 0, ""), (3, "inf", 0, "Каб. 210"),
        (4, "eng", 0, "")],
    6: [(1, "hist", 0, ""), (2, "kaz", 0, "")],
}
SCHEDULE_2 = {
    1: [(1, "prog", 0, "Лаб. 3"), (2, "prog", 0, "Лаб. 3"),
        (3, "db", 0, "Лаб. 3"), (4, "eng", 0, "")],
    2: [(1, "os", 0, ""), (2, "web", 0, "Лаб. 2"), (3, "db", 1, "Лаб. 3"),
        (3, "qa", 2, "Лаб. 3")],
    3: [(1, "net", 0, ""), (2, "design", 0, ""), (3, "web", 0, "Лаб. 2"),
        (4, "prog", 0, "Лаб. 3")],
    4: [(1, "db", 0, "Лаб. 3"), (2, "os", 0, ""), (3, "qa", 0, "Лаб. 3"),
        (4, "net", 0, "")],
    5: [(1, "web", 0, "Лаб. 2"), (2, "eng", 1, ""), (2, "design", 2, ""),
        (3, "prog", 0, "Лаб. 3")],
    6: [(1, "qa", 0, "Лаб. 3"), (2, "net", 0, "")],
}
# Прошлая версия расписания ПО: только предметы прошлого семестра
SCHEDULE_2_OLD = {
    1: [(1, "algo", 0, "")],
    2: [(2, "algo", 0, "")],
    3: [(3, "it", 0, "")],
    4: [(1, "it", 0, "")],
}

NO_NUMBER = 4  # номер пары для итоговых оценок вне расписания: в нём пусто

COMPANIES = [
    ("ТОО «Алем Софт»", "г. Алматы, ул. Абая, 52", "Сатыбалдиев Ержан Маратович",
     "Технический директор"),
    ("ТОО «Дата Лайн»", "г. Алматы, пр. Достык, 91", "Орлова Марина Викторовна",
     "Руководитель отдела разработки"),
    ("АО «Номад Телеком»", "г. Алматы, ул. Тимирязева, 28",
     "Касенов Бауыржан Нурланович", "Начальник ИТ-отдела"),
    ("ИП «Веб-студия Ландо»", "г. Алматы, ул. Жандосова, 15",
     "Ландо Антон Игоревич", "Директор"),
]

PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0f01f00050001ff899a5ea30000"
    "000049454e44ae426082"
)

say = demo.say


# ---------------------------------------------------------------------------
# Небольшие помощники
# ---------------------------------------------------------------------------

def school_day_on_or_after(day, holidays, taken=()):
    """Ближайший учебный день не раньше `day`, которого нет в `taken`."""
    while day.isoweekday() == 7 or day in holidays or day in taken:
        day += timedelta(days=1)

    return day


def school_day_on_or_before(day, holidays, taken=()):
    while day.isoweekday() == 7 or day in holidays or day in taken:
        day -= timedelta(days=1)

    return day


def aware(day, hour=9):
    return datetime.combine(day, time(hour, 0), tzinfo=timezone.utc)


def login_of(kind, number):
    return f"show{kind}{number:02d}@gmail.com"


def pick_number(course):
    """Свободный номер группы: три цифры не повторяются ни у каких факультетов."""
    from schedule.group_names import number_owner

    for number in range(1, 100):
        if number_owner(course, number) is None:
            return number

    raise RuntimeError("Свободных номеров групп нет.")


# ---------------------------------------------------------------------------
# Работа с базой
# ---------------------------------------------------------------------------

def showcase_exists():
    from django.contrib.auth import get_user_model

    return get_user_model().objects.filter(username__regex=LOGIN_REGEX).exists()


def clear_showcase(assume_yes=False):
    from django.contrib.auth import get_user_model
    from django.db import transaction

    from schedule.models import (
        ActionLog,
        Group,
        GroupTag,
        Memo,
        Pair,
        Period,
        PracticeCompany,
        Profile,
        Teacher,
    )

    User = get_user_model()
    users = User.objects.filter(username__regex=LOGIN_REGEX)
    groups = Group.objects.filter(
        pk__in=Profile.objects.filter(user__in=users, group__isnull=False)
        .values("group_id")
    ) | Group.objects.filter(group_tag__tag_name__endswith=SUFFIX)

    say("Будет удалено:")
    say(f"  групп: {groups.distinct().count()}, пользователей: {users.count()}")

    if not assume_yes and input("Введите ДА, чтобы удалить: ").strip() != "ДА":
        say("Отменено.")

        return

    with transaction.atomic():
        teacher_ids = list(
            Profile.objects.filter(user__in=users, teacher__isnull=False)
            .values_list("teacher_id", flat=True)
        )
        Memo.objects.filter(author__in=users).delete()
        ActionLog.objects.filter(actor__in=users).delete()
        Period.objects.filter(name__endswith=SUFFIX).delete()
        PracticeCompany.objects.filter(
            name__in=[name for name, *_ in COMPANIES]
        ).delete()
        Pair.objects.filter(teacher_id__in=teacher_ids).delete()
        groups.distinct().delete()
        users.delete()
        Teacher.objects.filter(pk__in=teacher_ids).delete()
        GroupTag.objects.filter(
            tag_name__endswith=SUFFIX, groups__isnull=True, pairs__isnull=True
        ).delete()

    say("Готово. Семестры, звонки, календарь, правила и типы оценок остались.")


def build(args):
    from django.contrib.auth.hashers import make_password
    from django.db import transaction

    from diary.grade_types import ensure_initial_types
    from schedule.limits import LAST_PAIR

    today = args.today or date.today()
    academic_year = today.year if today.month >= 7 else today.year - 1
    first_monday = today - timedelta(days=today.weekday(), weeks=args.weeks)
    calendar_range = (
        min(date(academic_year, 9, 1), first_monday - timedelta(days=7)) - timedelta(days=200),
        max(date(academic_year + 1, 6, 30), today + timedelta(days=90)),
    )

    say("Хэширую пароль (один раз для всех)…")
    password_hash = make_password(SHOWCASE_PASSWORD)
    rng = random.Random(args.seed)

    with transaction.atomic():
        say("Справочники, звонки, семестры, календарь, типы оценок…")
        made = demo.ensure_reference(LAST_PAIR, calendar_range, academic_year)
        ensure_initial_types()

        if made:
            say("  добавлено: " + ", ".join(made))

        ctx = Context(today, rng, args.weeks)
        say("Факультеты, преподаватели, студенты, группы…")
        ctx.people(password_hash)
        say("Пары и расписание (обе смены, прошлая версия у ПО)…")
        ctx.pairs_and_schedule()
        say("Экзамены, периоды, разовые правки…")
        ctx.events_and_periods()
        ctx.changes()
        say(f"Оценки и отметки за {args.weeks} нед. и прошлый семестр…")
        ctx.marks()
        ctx.exam_results()
        ctx.previous_semester()
        say("Правила, часы, записки, практика, уведомления, журнал…")
        ctx.rules_and_hours()
        ctx.memos()
        ctx.practices()
        ctx.notifications()
        ctx.action_log()

    if args.accounts:
        ctx.write_accounts(args.accounts)
        say(f"Список логинов записан в {args.accounts}")

    say()
    say("Готово. Пароль у всех пользователей витрины: " + SHOWCASE_PASSWORD)
    say(f"  администратор: {ADMIN_LOGIN}")
    say(f"  преподаватель: {login_of('teacher', 1)} (куратор ЭК), "
        f"{login_of('teacher', 8)} (куратор ПО)")

    for key in ("g1", "g2"):
        group = ctx.groups[key]
        first = ctx.students[key][0]
        say(f"  группа {group.group_name}: студент {first['login']} "
            f"({first['name']})")

    say("Убрать витрину: python database/seed_showcase.py --clear")

    return ctx


class Context:
    """Всё, что скрипт создаёт, в одном месте: так проще вызывать из тестов."""

    def __init__(self, today, rng, weeks):
        from diary.lessons import holiday_dates
        from schedule.models import Semester

        self.today = today
        self.rng = rng
        self.weeks = weeks
        self.holidays = holiday_dates(
            today - timedelta(days=400), today + timedelta(days=200)
        )

        cur = Semester.objects.filter(
            start_date__lte=today, end_date__gte=today
        ).first() or Semester.objects.filter(
            start_date__lte=today
        ).order_by("-start_date").first()
        self.semester = cur
        self.version_start = cur.start_date if cur else today - timedelta(days=70)
        self.previous = Semester.objects.filter(
            end_date__lt=self.version_start
        ).order_by("-end_date").first()

        self.teachers = {}
        self.users = {}
        self.admin = None
        self.faculties = {}
        self.groups = {}
        self.students = {}
        self.pairs = {"g1": {}, "g2": {}}
        self.exams = []
        self.session_by_group = {}

    # --- люди -----------------------------------------------------------

    def people(self, password_hash):
        from django.contrib.auth import get_user_model

        from schedule.group_names import make_name
        from schedule.models import (
            ROLE_ADMIN,
            ROLE_STUDENT,
            ROLE_TEACHER,
            Course,
            Group,
            GroupTag,
            Profile,
            Shift,
            Teacher,
            TeacherTag,
        )

        User = get_user_model()

        for code, (title, color) in FACULTIES.items():
            tag = GroupTag.objects.filter(code=code).first()

            if tag is None:
                tag = GroupTag.objects.create(
                    code=code, tag_name=title + SUFFIX, tag_color=color
                )

            self.faculties[code] = tag

        tags = {
            name: TeacherTag.objects.get_or_create(
                tag_name=name, defaults={"tag_color": color}
            )[0]
            for name, color in TEACHER_TAGS
        }

        self.admin = User.objects.create(
            username=ADMIN_LOGIN, email=ADMIN_LOGIN, password=password_hash,
            first_name="Витрина", last_name="Администратор", is_staff=True,
        )
        Profile.objects.create(user=self.admin, role=ROLE_ADMIN)

        for number, (key, (last, first, patronymic), tag) in enumerate(
            TEACHERS, start=1
        ):
            teacher = Teacher.objects.create(
                teacher_name=f"{last} {first[0]}. {patronymic[0]}.",
                teacher_tag=tags[tag],
            )
            user = User.objects.create(
                username=login_of("teacher", number),
                email=login_of("teacher", number), password=password_hash,
                first_name=first, last_name=last,
            )
            Profile.objects.create(
                user=user, role=ROLE_TEACHER, teacher=teacher,
                patronymic=patronymic,
            )
            self.teachers[key] = teacher
            self.users[key] = user

        for course in range(1, 5):
            Course.objects.get_or_create(course_id=course)

        specs = (
            ("g1", "ЭК", 1, 1, "112", "math", STUDENTS_1),
            ("g2", "ПО", 2, 2, "305", "prog", STUDENTS_2),
        )
        number = 0

        for key, code, course, shift, room, curator, people in specs:
            group_number = pick_number(course)
            room_taken = Group.objects.filter(shift_id=shift, room=room).exists()
            group = Group.objects.create(
                group_tag=self.faculties[code],
                group_name=make_name(code, course, group_number),
                group_course_id=course,
                shift=Shift.objects.get_or_create(shift_id=shift)[0],
                room="" if room_taken else room,
                group_curator=self.teachers[curator],
            )
            self.groups[key] = group
            self.students[key] = []

            for index, (last, first, patronymic) in enumerate(people):
                number += 1
                login = login_of("student", number)
                user = User.objects.create(
                    username=login, email=login, password=password_hash,
                    first_name=first, last_name=last,
                )
                Profile.objects.create(
                    user=user, role=ROLE_STUDENT, group=group,
                    patronymic=patronymic,
                )
                self.students[key].append({
                    "user": user, "login": login, "index": index,
                    "name": f"{last} {first}",
                    "profile": ARCHETYPES[index % len(ARCHETYPES)],
                    "sick": index % len(ARCHETYPES) == SICK_INDEX,
                })

        # Преподавателя ПО без группы нет: преподаватели 8–12 ведут ПО,
        # 1–7 — ЭК; общий только Петров (английский в обеих группах)

    # --- пары и расписание --------------------------------------------------

    def pairs_and_schedule(self):
        from schedule.models import (
            GRADING_CREDIT,
            GRADING_PERCENT,
            Day,
            Duty,
            Pair,
            PairGroup,
        )

        sets = (
            ("g1", self.groups["g1"], SUBJECTS_1, SCHEDULE_1, None),
            ("g2", self.groups["g2"], SUBJECTS_2, SCHEDULE_2, SCHEDULE_2_OLD),
        )

        for key, group, subjects, current, old in sets:
            used = {item[1] for rows in current.values() for item in rows}

            if old:
                used |= {item[1] for rows in old.values() for item in rows}

            for subject_key, (name, teacher, grading, text, lab) in subjects.items():
                if subject_key not in used:
                    continue

                pair = Pair.objects.create(
                    teacher=self.teachers[teacher], pair_name=name,
                    faculty=group.group_tag, course=group.group_course,
                    description=text,
                    grading=GRADING_CREDIT if grading == "credit"
                    else GRADING_PERCENT,
                )
                PairGroup.objects.create(pair=pair, group=group)
                self.pairs[key][subject_key] = pair

            for weekday, rows in current.items():
                for number, subject_key, week, room in rows:
                    Day.objects.create(
                        group=group, pair=self.pairs[key][subject_key],
                        pair_number=number, weekday_id=weekday,
                        week=week, room=room, valid_from=self.version_start,
                    )

            if old and self.previous:
                for weekday, rows in old.items():
                    for number, subject_key, week, room in rows:
                        Day.objects.create(
                            group=group, pair=self.pairs[key][subject_key],
                            pair_number=number, weekday_id=weekday,
                            week=week, room=room,
                            valid_from=self.previous.start_date,
                            valid_to=self.previous.end_date,
                        )

        # Дежурные: по смене и дню недели, по одному-два преподавателя
        duty_1 = ["math", "rus", "kaz", "eng", "pe", "hist"]
        duty_2 = ["prog", "db", "web", "net", "qa", "prog"]

        for weekday in range(1, 7):
            Duty.objects.create(
                shift_id=1, weekday=weekday, teacher=self.teachers[duty_1[weekday - 1]]
            )
            Duty.objects.create(
                shift_id=2, weekday=weekday, teacher=self.teachers[duty_2[weekday - 1]]
            )

        Duty.objects.get_or_create(
            shift_id=1, weekday=3, teacher=self.teachers["phys"]
        )

    # --- экзамены и периоды -------------------------------------------------

    def events_and_periods(self):
        from schedule.models import (
            EXAM_CONSULT,
            EXAM_CREDIT,
            EXAM_DEFENSE,
            EXAM_EXAM,
            EXAM_QUALIFYING,
            EXAM_RETAKE,
            PERIOD_HIDES,
            PERIOD_NONE,
            PERIOD_SESSION,
            ExamEvent,
            Period,
        )

        today = self.today
        busy = defaultdict(set)

        def event(group_key, kind, subject, offset, time_text, room,
                  examiner, commission="", note=""):
            group = self.groups[group_key]
            wanted = today + timedelta(days=offset)
            day = (
                school_day_on_or_before if offset < 0 else school_day_on_or_after
            )(wanted, self.holidays, busy[group_key])
            busy[group_key].add(day)
            row = ExamEvent.objects.create(
                group=group, pair=self.pairs[group_key][subject], kind=kind,
                date=day, time_text=time_text, room=room,
                examiner=self.teachers[examiner], commission=commission,
                note=note,
            )
            self.exams.append((group_key, row))

            return row

        # Прошедшие: экзамен и пересдача по «Базам данных»
        self.exam_past = event(
            "g2", EXAM_EXAM, "db", -9, "10:00", "Лаб. 3", "db",
            "Дьяченко О. Н., Ли В. С.", "Письменная часть и защита проекта.",
        )
        self.retake_past = event(
            "g2", EXAM_RETAKE, "db", -3, "после занятий", "Лаб. 3", "db",
            "", "Пересдача для не набравших проходной балл.",
        )

        # Предстоящие
        event("g1", EXAM_CONSULT, "math", 8, "13:00", "112", "math",
              "", "Консультация перед экзаменом.")
        event("g1", EXAM_CREDIT, "pe", 9, "9:00", "Спортзал", "pe",
              "", "Нормативы: бег 1000 м, прыжок в длину.")
        self.exam_g1 = event("g1", EXAM_EXAM, "math", 12, "9:00", "112", "math",
                             "Ахметова Г. Б., Беков А. К.")
        event("g1", EXAM_EXAM, "rus", 14, "9:00", "112", "rus",
              "Соколова И. П.", "Диктант и сочинение.")
        event("g2", EXAM_CONSULT, "prog", 8, "14:40", "Лаб. 3", "prog")
        event("g2", EXAM_DEFENSE, "prog", 10, "14:40", "Лаб. 3", "prog",
              "Ли В. С., представитель ТОО «Алем Софт»",
              "Защита курсовых проектов.")
        self.exam_g2 = event("g2", EXAM_EXAM, "prog", 13, "14:40", "Лаб. 3",
                             "prog", "Ли В. С., Дьяченко О. Н.")
        event("g2", EXAM_EXAM, "net", 15, "14:40", "305", "net")
        event("g2", EXAM_QUALIFYING, "qa", 20, "10:00", "Лаб. 3", "qa",
              "Романова Е. В., представитель ТОО «Дата Лайн», Ли В. С.",
              "Квалификационный экзамен по модулю «Тестирование».")

        # Допуск вручную: у ПО один не допущен, один допущен по заявлению
        from diary.models import ExamEntry

        g2 = self.students["g2"]
        ExamEntry.objects.create(
            event=self.exam_g2, student=g2[4]["user"], admitted=False,
            note="Не сданы лабораторные работы.",
        )
        ExamEntry.objects.create(
            event=self.exam_g2, student=g2[3]["user"], admitted=True,
            note="Допущен по заявлению куратора.",
        )
        ExamEntry.objects.create(
            event=self.exam_g1, student=self.students["g1"][4]["user"],
            admitted=False, note="Пропуски без уважительной причины.",
        )

        practice_start = today - timedelta(days=50)
        self.practice_window = (practice_start, practice_start + timedelta(days=14))

        def period(name, text, color, effect, first, last, groups=None):
            row = Period.objects.create(
                name=name + SUFFIX, description=text, color=color,
                effect=effect, start_date=first, end_date=last,
                for_all_groups=groups is None,
            )

            if groups:
                row.groups.set(groups)

            return row

        both = list(self.groups.values())
        period(
            "Экзаменационная сессия", "Пар нет, идут экзамены.", "#2563eb",
            PERIOD_SESSION, today + timedelta(days=7), today + timedelta(days=21),
            both,
        )
        period(
            "Зимние каникулы", "Занятий нет у всех групп.", "#16a34a",
            PERIOD_HIDES, today + timedelta(days=25), today + timedelta(days=38),
        )
        period(
            "Учебная практика", "Группа на предприятиях.", "#ea580c",
            PERIOD_HIDES, *self.practice_window, [self.groups["g2"]],
        )
        period(
            "Производственная практика", "Практика по профессиональному модулю.",
            "#9333ea", PERIOD_HIDES, today + timedelta(days=40),
            today + timedelta(days=61), [self.groups["g2"]],
        )
        period(
            "День открытых дверей", "Только цвет в календаре.", "#0891b2",
            PERIOD_NONE, today + timedelta(days=3), today + timedelta(days=3),
        )

    # --- разовые правки -----------------------------------------------------

    def _held(self, group, monday):
        from diary.lessons import week_lessons
        from schedule.changes import (
            STATUS_CANCEL,
            STATUS_MOVED_FROM,
            STATUS_MOVED_TO,
            STATUS_REPLACE,
            STATUS_REPLACE_IN,
            STATUS_REPLACE_OUT,
        )

        special = {
            STATUS_CANCEL, STATUS_MOVED_FROM, STATUS_MOVED_TO, STATUS_REPLACE,
            STATUS_REPLACE_IN, STATUS_REPLACE_OUT,
        }

        return [
            (day, [lesson for lesson in lessons
                   if lesson["status"] not in special])
            for day, lessons in week_lessons(group.pk, monday)
        ]

    def changes(self):
        from schedule.limits import LAST_PAIR
        from schedule.models import Calendar, ScheduleChange

        monday = self.today - timedelta(days=self.today.weekday())
        calendar = {
            row.date: row.pk for row in Calendar.objects.filter(
                date__range=(monday - timedelta(days=21),
                             monday + timedelta(days=21))
            )
        }
        self.change_rows = []

        def take(group_key, week_offset, day_offset, position):
            week = monday + timedelta(weeks=week_offset)
            days = self._held(self.groups[group_key], week)

            # первый день с занятиями, начиная с нужного (праздники пропускаем)
            for shift in range(len(days)):
                day, lessons = days[(day_offset + shift) % len(days)]

                if lessons:
                    return day, lessons[position % len(lessons)]

            return None

        def make(group_key, week_offset, day_offset, position, kind, **extra):
            found = take(group_key, week_offset, day_offset, position)

            if found is None:
                return None

            day, lesson = found

            if day not in calendar:
                return None

            if any(r[0] == group_key and r[2] == day and r[3] == lesson["number"]
                   for r in self.change_rows):
                return None

            row = ScheduleChange(
                calendar_id=calendar[day], group=self.groups[group_key],
                pair_id=lesson["pair_id"], old_pair_number=lesson["number"],
                change_type=kind, **extra,
            )
            row.save()
            self.change_rows.append((group_key, kind, day, lesson["number"]))

            return row

        def spare_teacher(group_key, lesson_pair_teacher):
            keys = ("rus", "kaz", "hist") if group_key == "g1" else (
                "web", "qa", "net"
            )

            for key in keys:
                if self.teachers[key].pk != lesson_pair_teacher:
                    return self.teachers[key]

        for key in ("g1", "g2"):
            # прошлая неделя: отмена с причиной и замена с новым названием
            found = take(key, -1, 1, 0)

            if found:
                make(key, -1, 1, 0, "CANCEL", reason="Болезнь преподавателя")
                make(key, -1, 3, 1, "REPLACE",
                     new_teacher=spare_teacher(key, found[1]["pair_teacher_id"]),
                     new_pair_name="Повторение пройденного",
                     reason="Замена: преподаватель на курсах")
            # эта неделя: отмена, замена без нового названия
            make(key, 0, 4, 0, "CANCEL", reason="Совещание в колледже")
            found = take(key, 0, 5, 0)

            if found:
                make(key, 0, 5, 0, "REPLACE",
                     new_teacher=spare_teacher(key, found[1]["pair_teacher_id"]))
            # следующая неделя: перенос на свободную пару другого дня
            for day_offset in range(0, 4):
                found = take(key, 1, day_offset, 0)

                if found is None:
                    continue

                day, lesson = found
                target = day + timedelta(days=1)
                busy = {
                    item["number"] for d, ls in self._held(
                        self.groups[key], monday + timedelta(weeks=1)
                    ) if d == target for item in ls
                }
                free = [n for n in range(1, LAST_PAIR + 1) if n not in busy]

                if target in calendar and free and target not in self.holidays:
                    make(key, 1, day_offset, 0, "MOVE",
                         new_calendar_id=calendar[target],
                         new_pair_number=free[-1],
                         reason="Перенос по просьбе преподавателя")
                    break

    # --- оценки ---------------------------------------------------------

    def _types(self):
        from diary.grade_types import type_by_code

        if not hasattr(self, "_type_cache"):
            self._type_cache = {
                code: type_by_code(code)
                for code in ("regular", "test", "lab", "selfwork",
                             "coursework", "exam", "retake", "credit")
            }

        return self._type_cache

    def marks(self):
        from diary.models import (
            MARK_ABSENT,
            MARK_FAIL,
            MARK_ILL,
            MARK_PASS,
            MARK_SCORE,
            Mark,
        )

        types = self._types()
        rng = self.rng
        today = self.today
        monday = today - timedelta(days=today.weekday())
        start = max(
            self.version_start,
            monday - timedelta(weeks=self.weeks - 1),
        )
        mondays = []
        current = start - timedelta(days=start.weekday())

        while current <= monday:
            mondays.append(current)
            current += timedelta(weeks=1)

        sick_from = today - timedelta(days=12)
        sick_to = today - timedelta(days=7)
        credit_pairs = {
            pair.pk for key in self.pairs for pair in self.pairs[key].values()
            if pair.grading == "credit"
        }
        lab_pairs = set()
        coursework_pair = self.pairs["g2"]["prog"].pk

        for key, subjects in (("g1", SUBJECTS_1), ("g2", SUBJECTS_2)):
            for subject_key, pair in self.pairs[key].items():
                if subjects.get(subject_key, (0, 0, 0, 0, False))[4]:
                    lab_pairs.add(pair.pk)

        batch = []
        counters = defaultdict(int)

        def score_of(profile):
            _absent, mean, spread = profile

            return max(0, min(100, int(round(rng.gauss(mean, spread)))))

        for key in ("g1", "g2"):
            group = self.groups[key]
            people = self.students[key]
            lesson_no = defaultdict(int)

            for week_start in mondays:
                for day, lessons in self._held_all(group, week_start):
                    if day >= today or day < self.version_start:
                        continue

                    if key == "g2" and (
                        self.practice_window[0] <= day <= self.practice_window[1]
                    ):
                        continue

                    for lesson in lessons:
                        pair_id = lesson["pair_id"]
                        lesson_no[pair_id] += 1
                        index = lesson_no[pair_id]
                        graded = rng.random() < 0.6
                        is_credit = pair_id in credit_pairs
                        # одно занятие по «Программированию» — защита курсовой
                        is_cw = pair_id == coursework_pair and index == 5

                        base = dict(
                            pair_id=pair_id, lesson_date=day,
                            pair_number=lesson["number"],
                            teacher_id=lesson["teacher_id"],
                        )

                        for person in people:
                            absent_p, _mean, _spread = person["profile"]
                            sick_now = person["sick"] and sick_from <= day <= sick_to

                            if sick_now:
                                batch.append(Mark(
                                    student=person["user"], kind=MARK_ILL, **base
                                ))
                                counters["ill"] += 1
                                continue

                            if rng.random() < absent_p:
                                batch.append(Mark(
                                    student=person["user"], kind=MARK_ABSENT, **base
                                ))
                                counters["absent"] += 1
                                continue

                            if is_credit:
                                if index % 3 == 0:
                                    fail = rng.random() < (
                                        0.45 if person["profile"][1] < 55 else 0.04
                                    )
                                    batch.append(Mark(
                                        student=person["user"],
                                        kind=MARK_FAIL if fail else MARK_PASS,
                                        grade_type=types["credit"], **base,
                                    ))
                                    counters["credit"] += 1
                                continue

                            if is_cw:
                                batch.append(Mark(
                                    student=person["user"], kind=MARK_SCORE,
                                    score=score_of(person["profile"]),
                                    grade_type=types["coursework"], **base,
                                ))
                                counters["coursework"] += 1
                            elif graded:
                                roll = rng.random()
                                code = (
                                    "lab" if pair_id in lab_pairs and roll < 0.4
                                    else "test" if roll < 0.55
                                    else "selfwork" if roll < 0.68
                                    else "regular"
                                )
                                batch.append(Mark(
                                    student=person["user"], kind=MARK_SCORE,
                                    score=score_of(person["profile"]),
                                    grade_type=types[code], **base,
                                ))
                                counters["score"] += 1

        Mark.objects.bulk_create(batch, batch_size=2000)
        self.mark_counters = dict(counters)

    def _held_all(self, group, monday):
        from diary.lessons import week_lessons

        return week_lessons(group.pk, monday)

    def exam_results(self):
        """Результаты прошедшего экзамена и пересдачи по «Базам данных»."""
        from diary.models import MARK_SCORE, ExamEntry, Mark
        from schedule.models import NOTE_EXAM

        types = self._types()
        rng = self.rng
        pair = self.pairs["g2"]["db"]
        weak = []

        for person in self.students["g2"]:
            _absent, mean, spread = person["profile"]
            score = max(0, min(100, int(rng.gauss(mean - 3, spread))))
            Mark.objects.create(
                student=person["user"], pair=pair, lesson_date=self.exam_past.date,
                pair_number=1, kind=MARK_SCORE, score=score,
                grade_type=types["exam"], teacher=self.teachers["db"],
            )

            if score < 50:
                weak.append((person, score))

        if len(weak) < 2:
            # гарантируем пересдачу: двое слабых провалили экзамен
            for person in self.students["g2"][3:5]:
                Mark.objects.filter(
                    student=person["user"], pair=pair,
                    lesson_date=self.exam_past.date,
                ).update(score=38)

            weak = [(p, 38) for p in self.students["g2"][3:5]]

        for index, (person, _score) in enumerate(weak):
            ExamEntry.objects.create(
                event=self.retake_past, student=person["user"],
                note="Пересдача экзамена",
            )
            Mark.objects.create(
                student=person["user"], pair=pair,
                lesson_date=self.retake_past.date, pair_number=1,
                kind=MARK_SCORE, score=(62 if index % 2 == 0 else 44),
                grade_type=types["retake"], teacher=self.teachers["db"],
            )

        self.retake_students = [person for person, _ in weak]
        self._note_exam = NOTE_EXAM

    def previous_semester(self):
        """Прошлый семестр ПО: законченные предметы, один закрыт."""
        from diary.models import MARK_SCORE, Mark, SubjectClosure

        if not self.previous:
            self.closed = []

            return

        types = self._types()
        rng = self.rng
        group = self.groups["g2"]
        start = self.previous.start_date
        end = self.previous.end_date
        monday = end - timedelta(days=end.weekday())
        current = start - timedelta(days=start.weekday())
        batch = []
        lesson_no = defaultdict(int)

        while current <= monday:
            for day, lessons in self._held_all(group, current):
                if not start <= day <= end:
                    continue

                for lesson in lessons:
                    pair_id = lesson["pair_id"]
                    lesson_no[pair_id] += 1

                    if lesson_no[pair_id] % 2:
                        continue

                    for position, person in enumerate(self.students["g2"]):
                        # у последнего студента по «ИТ» нет ни одной оценки
                        if (
                            pair_id == self.pairs["g2"]["it"].pk
                            and position == len(self.students["g2"]) - 1
                        ):
                            continue

                        _absent, mean, spread = person["profile"]
                        batch.append(Mark(
                            student=person["user"], pair_id=pair_id,
                            lesson_date=day, pair_number=lesson["number"],
                            kind=MARK_SCORE,
                            score=max(0, min(100, int(rng.gauss(mean, spread)))),
                            grade_type=types["regular"],
                            teacher_id=lesson["teacher_id"],
                        ))

            current += timedelta(weeks=1)

        # Итог: экзамен у каждого студента. По «Информационным технологиям»
        # у последнего студента итога нет — предмет закончен, но не закрыт
        exam_day = school_day_on_or_before(
            end - timedelta(days=3), self.holidays
        )

        for key, pair in (("algo", self.pairs["g2"]["algo"]),
                          ("it", self.pairs["g2"]["it"])):
            for position, person in enumerate(self.students["g2"]):
                if key == "it" and position == len(self.students["g2"]) - 1:
                    continue

                _absent, mean, spread = person["profile"]
                batch.append(Mark(
                    student=person["user"], pair=pair, lesson_date=exam_day,
                    pair_number=NO_NUMBER, kind=MARK_SCORE,
                    score=max(40, min(100, int(rng.gauss(mean, spread)))),
                    grade_type=types["exam"], teacher=pair.teacher,
                ))

        Mark.objects.bulk_create(batch, batch_size=2000, ignore_conflicts=True)

        closure = SubjectClosure.objects.create(
            pair=self.pairs["g2"]["algo"], group=group, semester=self.previous,
            closed_by=self.admin,
        )
        self.closed = [closure]

    # --- правила, часы, записки -------------------------------------------

    def rules_and_hours(self):
        from diary.models import AdmissionRule, LoadRule, SubjectHours
        from schedule.models import Day

        load = LoadRule.current()

        if load.is_empty:
            load.max_week_hours = 36
            load.max_day_pairs = 4
            load.save()

        admission = AdmissionRule.current()

        if admission.min_average is None and admission.max_absences is None:
            admission.pass_score = 50
            admission.min_average = 40
            admission.max_absences = 8
            admission.save()

        weekly = defaultdict(int)

        for record in Day.objects.filter(
            group__in=self.groups.values(), valid_to__isnull=True
        ):
            weekly[(record.pair_id, record.group_id)] += 1 if record.week == 0 else 0.5

        if self.semester:
            for key in ("g1", "g2"):
                for subject_key, pair in self.pairs[key].items():
                    count = weekly.get((pair.pk, self.groups[key].pk))

                    if not count:
                        continue

                    total = int(count * 2 * 17)
                    lab = int(total * 0.15) if subject_key in (
                        "prog", "db", "web", "qa", "phys", "inf") else 0
                    course = 10 if subject_key == "prog" else 0
                    consult = 2
                    practice = int(total * 0.3)
                    theory = max(0, min(
                        int(total * 0.4),
                        total - practice - lab - course - consult,
                    ))
                    SubjectHours.objects.create(
                        pair=pair, group=self.groups[key], semester=self.semester,
                        total=total, theory=theory, practice=practice, lab=lab,
                        consult=consult, course=course,
                    )

        if self.previous:
            for subject_key in ("algo", "it"):
                pair = self.pairs["g2"][subject_key]
                SubjectHours.objects.create(
                    pair=pair, group=self.groups["g2"], semester=self.previous,
                    total=68, theory=34, practice=26, consult=2,
                )

    def memos(self):
        from schedule.models import MEMO_ALL, MEMO_GROUPS, MEMO_STUDENTS, Memo

        monday = self.today - timedelta(days=self.today.weekday())
        g1, g2 = self.groups["g1"], self.groups["g2"]

        def memo(week, author, text, scope, **fields):
            groups = fields.pop("groups", [])
            students = fields.pop("students", [])
            row = Memo.objects.create(
                author=author, week_start=monday + timedelta(weeks=week),
                text=text, scope=scope, **fields,
            )
            row.groups.set(groups)
            row.students.set(students)

            return row

        memo(0, self.admin, "В пятницу сокращённый день: пары по 60 минут.",
             MEMO_ALL, bold=True, important=True)
        memo(0, self.users["pe"], "Принести спортивную форму на физкультуру.",
             MEMO_GROUPS, italic=True, color="#0b7285", groups=[g1])
        memo(0, self.users["prog"], "Сдать курсовые проекты до пятницы.",
             MEMO_GROUPS, important=True, groups=[g2])
        memo(0, self.admin, "Подойти в учебную часть за справкой.",
             MEMO_STUDENTS,
             students=[self.students["g2"][2]["user"], self.students["g2"][5]["user"]])
        memo(1, self.admin, "Началась запись на пересдачи: до среды.",
             MEMO_ALL, bold=True)
        memo(1, self.users["math"], "Консультация по математике в 13:00.",
             MEMO_GROUPS, groups=[g1], color="#c2255c")

    # --- практика -----------------------------------------------------------

    def practices(self):
        from schedule.models import (
            Practice,
            PracticeAssignment,
            PracticeCompany,
            PracticeDiaryEntry,
            PracticeImage,
            PracticeReport,
        )

        for name, address, boss, post in COMPANIES:
            PracticeCompany.objects.get_or_create(
                name=name,
                defaults={"address": address, "boss": boss, "boss_post": post},
            )

        group = self.groups["g2"]
        people = self.students["g2"]
        first, last = self.practice_window
        past = Practice.objects.create(
            group=group, name="УП.01 Учебная практика", start_date=first,
            end_date=last, supervisor=self.teachers["prog"],
            note="Практика на предприятиях города, дневник ведётся ежедневно.",
        )
        future = Practice.objects.create(
            group=group, name="ПП.01 Производственная практика",
            start_date=self.today + timedelta(days=40),
            end_date=self.today + timedelta(days=61),
            supervisor=self.teachers["qa"], note="Предприятия подбираются.",
        )
        self.practice = past

        for index, person in enumerate(people):
            name, address, boss, post = COMPANIES[index % len(COMPANIES)]
            assignment = PracticeAssignment.objects.create(
                practice=past, student=person["user"], company=name,
                address=address, boss=boss, boss_post=post,
                supervisor=self.teachers["web"] if index % 5 == 4 else None,
                start_date=first + timedelta(days=2) if index == 7 else None,
                note="Выходит позже остальных." if index == 7 else "",
            )

            if index == 11:
                continue                      # у этого студента записей нет

            for step in range(5 if index % 3 else 2):
                PracticeDiaryEntry.objects.create(
                    assignment=assignment,
                    title=f"День {step + 1}",
                    entry_date=first + timedelta(days=step + 1),
                    body=("Знакомство с отделом, инструктаж по технике "
                          "безопасности, настройка рабочего места."
                          if step == 0 else
                          "Работа над учебной задачей: разбор требований, "
                          "написание и проверка кода."),
                    author=person["user"],
                )

            if index % 4 == 3:
                report = PracticeReport.objects.create(
                    assignment=assignment,
                    body="Черновик отчёта: цель практики, задачи, ход работы.",
                    edited_at=aware(last, 10),
                )
                continue

            if index == 11:
                continue

            report = PracticeReport.objects.create(
                assignment=assignment,
                body=("Отчёт по учебной практике.\n\nЦель: закрепить навыки "
                      "программирования.\nХод работы: разработан модуль "
                      "отчётности, написаны тесты.\nВывод: цели достигнуты."),
                edited_at=aware(last, 11),
                submitted_at=aware(last + timedelta(days=1), 12),
            )

            if index % 2 == 0:
                report.score = 70 + (index * 3) % 28
                report.grade_comment = "Отчёт оформлен аккуратно."
                report.graded_at = aware(last + timedelta(days=3), 14)
                report.graded_by = self.users["prog"]
                report.save()

            if index == 0:
                PracticeImage.objects.create(
                    assignment=assignment, content=PNG_1X1,
                    content_type="image/png", size=len(PNG_1X1),
                )

        for index, person in enumerate(people[:6]):
            name, address, boss, post = COMPANIES[(index + 1) % len(COMPANIES)]
            PracticeAssignment.objects.create(
                practice=future, student=person["user"], company=name,
                address=address, boss=boss, boss_post=post,
            )

    # --- уведомления и журнал ------------------------------------------------

    def notifications(self):
        from schedule.models import (
            NOTE_EXAM,
            NOTE_MARK,
            NOTE_NOTE,
            NOTE_PRACTICE,
            NOTE_SCHEDULE,
            NOTE_SYSTEM,
            Notification,
        )

        today = self.today
        rows = []

        def add(user, kind, title, text, url, offset, read):
            stamp = aware(today + timedelta(days=offset), 9)
            rows.append(Notification(
                user=user, kind=kind, title=title, text=text, url=url,
                on_date=today + timedelta(days=offset), created_at=stamp,
                read_at=stamp + timedelta(hours=3) if read else None,
            ))

        for key in ("g1", "g2"):
            for number, person in enumerate(self.students[key]):
                user = person["user"]
                add(user, NOTE_SCHEDULE, "Изменение в расписании",
                    "На этой неделе пара отменена. Смотрите расписание.",
                    "/", -1, number % 3 == 0)
                add(user, NOTE_MARK, "Новая оценка", "Преподаватель поставил оценку.",
                    "/diary/", -2, number % 2 == 0)

                if number % 4 == 0:
                    add(user, NOTE_EXAM, "Экзамен назначен",
                        "Проверьте дату и время в расписании.", "/", -1, False)

                if key == "g2" and number % 3 == 0:
                    add(user, NOTE_PRACTICE, "Практика: отчёт проверен",
                        "Руководитель оценил ваш отчёт.", "/practice/", -3, True)

                if number == 0:
                    add(user, NOTE_NOTE, "Записка на неделю",
                        "В субботней карточке появилась записка.", "/", 0, False)

        for key, user in self.users.items():
            add(user, NOTE_SCHEDULE, "Замена в расписании",
                "Вас назначили на замену.", "/", -1, False)
            add(user, NOTE_EXAM, "Назначено экзаменационное событие",
                "Вы указаны в комиссии.", "/", -2, True)

        add(self.admin, NOTE_SYSTEM, "Витрина создана",
            "Две группы с демонстрационными данными готовы.", "/", 0, False)
        add(self.admin, NOTE_SYSTEM, "Резервная копия",
            "Не забудьте сделать копию базы перед переводом на новый курс.",
            "/", -4, True)

        Notification.objects.bulk_create(rows, batch_size=500)

    def action_log(self):
        from schedule.models import (
            LOG_AREA_ACCOUNTS,
            LOG_AREA_CALENDAR,
            LOG_AREA_CHANGES,
            LOG_AREA_DIARY,
            LOG_AREA_PEOPLE,
            LOG_AREA_REFERENCE,
            LOG_AREA_SCHEDULE,
            LOG_AREA_SYSTEM,
            LOG_CREATE,
            LOG_OTHER,
            LOG_UPDATE,
            ActionLog,
        )

        g1, g2 = self.groups["g1"], self.groups["g2"]
        today = self.today
        entries = [
            (LOG_AREA_REFERENCE, LOG_CREATE, "Добавлен факультет ПО", None, -30),
            (LOG_AREA_PEOPLE, LOG_CREATE, f"Добавлена группа {g1.group_name}", g1, -29),
            (LOG_AREA_PEOPLE, LOG_CREATE, f"Добавлена группа {g2.group_name}", g2, -29),
            (LOG_AREA_ACCOUNTS, LOG_CREATE, "Созданы учётные записи студентов", None, -28),
            (LOG_AREA_SCHEDULE, LOG_CREATE, f"Составлено расписание {g1.group_name}", g1, -27),
            (LOG_AREA_SCHEDULE, LOG_UPDATE, f"Изменено расписание {g2.group_name}", g2, -20),
            (LOG_AREA_CHANGES, LOG_CREATE, f"Отмена пары у {g1.group_name}", g1, -5),
            (LOG_AREA_CHANGES, LOG_CREATE, f"Замена преподавателя у {g2.group_name}", g2, -4),
            (LOG_AREA_CALENDAR, LOG_UPDATE, "Добавлен период «Экзаменационная сессия»", None, -3),
            (LOG_AREA_DIARY, LOG_UPDATE, f"Закрыт предмет «Основы алгоритмизации», {g2.group_name}", g2, -2),
            (LOG_AREA_SYSTEM, LOG_OTHER, "Вход в систему", None, -1),
        ]

        ActionLog.objects.bulk_create([
            ActionLog(
                created_at=aware(today + timedelta(days=offset), 10),
                actor=self.admin, actor_name=self.admin.get_username(),
                area=area, action=action, summary=summary,
                group=group, group_name=group.group_name if group else "",
                on_date=today + timedelta(days=offset),
            )
            for area, action, summary, group, offset in entries
        ])

    # --- список логинов ------------------------------------------------------

    def write_accounts(self, path):
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            out = csv.writer(handle, delimiter=";")
            out.writerow(["Почта (логин)", "Пароль", "Роль", "ФИО", "Группа"])
            out.writerow([ADMIN_LOGIN, SHOWCASE_PASSWORD, "администратор",
                          "Администратор Витрина", ""])

            for (key, (last, first, patronymic), _tag), number in zip(
                TEACHERS, range(1, len(TEACHERS) + 1)
            ):
                out.writerow([login_of("teacher", number), SHOWCASE_PASSWORD,
                              "преподаватель", f"{last} {first} {patronymic}", ""])

            for key in ("g1", "g2"):
                for person in self.students[key]:
                    out.writerow([person["login"], SHOWCASE_PASSWORD, "студент",
                                  person["name"], self.groups[key].group_name])


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Две демонстрационные группы с данными почти для всего "
                    "функционала сайта."
    )
    parser.add_argument("--weeks", type=int, default=8,
                        help="за сколько недель ставить оценки (по умолчанию 8)")
    parser.add_argument("--seed", type=int, default=2026,
                        help="число для генератора случайных чисел")
    parser.add_argument("--today", type=date.fromisoformat,
                        help="считать «сегодня» этой датой (ГГГГ-ММ-ДД)")
    parser.add_argument("--accounts", help="записать список логинов в CSV")
    parser.add_argument("--clear", action="store_true",
                        help="удалить созданное этим скриптом")
    parser.add_argument("--yes", action="store_true",
                        help="не спрашивать подтверждение при --clear")
    args = parser.parse_args(argv)

    if not 1 <= args.weeks <= 30:
        parser.error("--weeks: число от 1 до 30")

    return args


def main(argv=None):
    args = parse_args(argv)
    demo.setup_django()

    if not demo.check_tables():
        return 1

    if args.clear:
        clear_showcase(args.yes)

        return 0

    if showcase_exists():
        say("Витрина уже создана. Сначала уберите её: "
            "python database/seed_showcase.py --clear")

        return 1

    try:
        build(args)
    except RuntimeError as error:
        say(f"Остановлено: {error}")

        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
