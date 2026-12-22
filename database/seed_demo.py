"""Демо-данные для RASPISITE: группы, студенты, преподаватели, пары,
расписание с верхней и нижней неделей, дежурные, замены и оценки дневника.

Запуск из корня проекта (рядом с manage.py), с включённым venv:

    python database/seed_demo.py                       # средний набор
    python database/seed_demo.py --size small          # быстро и компактно
    python database/seed_demo.py --size large          # много
    python database/seed_demo.py --weeks 8 --seed 7    # 8 недель оценок
    python database/seed_demo.py --accounts demo.csv   # список логинов в файл
    python database/seed_demo.py --clear               # убрать демо-данные

Как это работает
  * Скрипт пользуется самим сайтом (модели Django), поэтому все связи,
    ограничения и пароли настоящие. Перед запуском должны быть созданы все
    таблицы (python manage.py migrate и init_reference), см. README.
  * Всё создаётся одной транзакцией: при любой ошибке база остаётся как была.
  * Ваши данные не трогаются. Демо-группы помечены тегом «… (демо)», у
    демо-пользователей логины вида demoteacher01@gmail.com,
    demostudent0001@gmail.com, demoadmin@gmail.com, поэтому `--clear`
    удаляет только их. Названия групп и кабинеты подбираются так, чтобы
    не совпасть с уже существующими.
  * Если демо-данные уже есть, повторный запуск остановится: сначала
    `--clear`, потом снова запуск (с другим --seed получится другой набор).
  * Семестры, звонки и календарь (праздничные дни) добавляются, только
    если их ещё нет, и при `--clear` остаются.

Пароль у всех демо-пользователей один (DEMO_PASSWORD ниже). Это только для
разработки: на рабочем сервере запускать скрипт не нужно.
"""

import argparse
import csv
import math
import os
import random
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

DEMO_SUFFIX = " (демо)"
DEMO_PASSWORD = "Demo12345"
ADMIN_LOGIN = "demoadmin@gmail.com"
DEMO_LOGIN_REGEX = r"^demo(admin|teacher[0-9]+|student[0-9]+)@gmail\.com$"

# ---------------------------------------------------------------------------
# Размеры набора
# ---------------------------------------------------------------------------

SIZES = {
    # specs — число специальностей, per_course — групп на специальность
    # и курс, students — студентов в группе (от, до)
    "small": {"specs": 3, "per_course": 1, "students": (12, 16)},
    "medium": {"specs": 6, "per_course": 2, "students": (18, 26)},
    "large": {"specs": 6, "per_course": 3, "students": (22, 30)},
}

# Сколько занятий в неделю в среднем должен вести один преподаватель
TEACHER_LOAD = 13
TEACHER_LOAD_CAP = 18
SPLIT_PROBABILITY = 0.12      # доля ячеек с верхней и нижней неделей
GRADED_LESSON_SHARE = 0.55    # на скольких занятиях ставят оценки
ATTENDANCE_SHARE = 0.92       # на скольких отмечают присутствие

# ---------------------------------------------------------------------------
# Справочные данные
# ---------------------------------------------------------------------------

# Две заглавные русские буквы (так принято в названиях групп), название, цвет
SPECIALTIES = [
    ("ПО", "Программное обеспечение", "#2563eb"),
    ("ИС", "Информационные системы", "#0891b2"),
    ("ВТ", "Вычислительная техника", "#7c3aed"),
    ("ЭК", "Экономика", "#16a34a"),
    ("БУ", "Учёт и аудит", "#ea580c"),
    ("ЮР", "Правоведение", "#be123c"),
]

TEACHER_TAGS = [
    ("Высшая категория", "#16a34a"),
    ("Первая категория", "#2563eb"),
    ("Вторая категория", "#9333ea"),
    ("Совместитель", "#ea580c"),
    ("Мастер производственного обучения", "#0891b2"),
]
TEACHER_TAG_WEIGHTS = [3, 4, 3, 2, 1]

WEEKDAY_NAMES = [
    "Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота",
]

COMMON_SUBJECTS = {
    1: [
        "Математика", "Русский язык и литература", "Казахский язык",
        "Английский язык", "Физическая культура", "История Казахстана",
    ],
    2: [
        "Английский язык", "Казахский язык", "Физическая культура",
        "Философия",
    ],
    3: ["Английский язык", "Физическая культура", "Основы предпринимательства"],
    4: ["Профессиональный английский", "Физическая культура", "Охрана труда"],
}

SPECIALTY_SUBJECTS = {
    "ПО": {
        1: ["Основы программирования", "Архитектура компьютера",
            "Дискретная математика"],
        2: ["Алгоритмы и структуры данных", "Базы данных",
            "Объектно-ориентированное программирование",
            "Операционные системы", "Web-программирование"],
        3: ["Разработка мобильных приложений",
            "Тестирование программного обеспечения",
            "Проектирование информационных систем", "Компьютерные сети",
            "Паттерны проектирования", "Управление проектами в IT"],
        4: ["Командная разработка", "Облачные технологии",
            "Безопасность приложений", "Машинное обучение",
            "Разработка игр", "Дипломное проектирование"],
    },
    "ИС": {
        1: ["Информационные технологии", "Основы алгоритмизации",
            "Электротехника"],
        2: ["Базы данных", "Сетевые технологии", "Операционные системы",
            "Моделирование бизнес-процессов", "Веб-дизайн"],
        3: ["Администрирование серверов", "Информационная безопасность",
            "Проектирование ИС", "Разработка пользовательских интерфейсов",
            "Облачные сервисы", "Анализ данных"],
        4: ["Управление ИТ-проектами", "Защита информации",
            "Искусственный интеллект", "Большие данные",
            "Корпоративные системы", "Экономика ИТ"],
    },
    "ВТ": {
        1: ["Электронная техника", "Основы схемотехники", "Материаловедение"],
        2: ["Микропроцессорные системы", "Цифровые устройства",
            "Метрология и стандартизация", "Языки программирования",
            "Монтаж сетей"],
        3: ["Периферийные устройства", "Компьютерная графика",
            "Ремонт и обслуживание ПК", "Сетевое оборудование",
            "Системное администрирование", "Встроенные системы"],
        4: ["Автоматизация процессов", "Робототехника", "Интернет вещей",
            "Диагностика компьютерных систем", "Технологии 3D-печати",
            "Экономика производства"],
    },
    "ЭК": {
        1: ["Основы экономики", "Статистика", "Бухгалтерский учёт"],
        2: ["Микроэкономика", "Макроэкономика", "Финансы и кредит",
            "Менеджмент", "Маркетинг"],
        3: ["Налогообложение", "Банковское дело", "Экономика организации",
            "Финансовый анализ", "Бизнес-планирование",
            "Рынок ценных бумаг"],
        4: ["Мировая экономика", "Инвестиции", "Страхование",
            "Экономический аудит", "Антикризисное управление",
            "Эконометрика"],
    },
    "БУ": {
        1: ["Основы бухгалтерского учёта", "Экономическая теория",
            "Документоведение"],
        2: ["Финансовый учёт", "Налоги и налогообложение",
            "1С: Бухгалтерия", "Основы аудита", "Статистика учёта"],
        3: ["Управленческий учёт", "Учёт в банках",
            "Анализ хозяйственной деятельности", "Учёт труда и зарплаты",
            "Налоговый учёт", "Международные стандарты отчётности"],
        4: ["Аудит", "Бюджетный учёт", "Контроллинг",
            "Финансовый менеджмент", "Учёт внешнеэкономической деятельности",
            "Бухгалтерская практика"],
    },
    "ЮР": {
        1: ["Теория государства и права", "Конституционное право",
            "Римское право"],
        2: ["Гражданское право", "Уголовное право", "Административное право",
            "Трудовое право", "Судебная риторика"],
        3: ["Гражданский процесс", "Уголовный процесс", "Семейное право",
            "Земельное право", "Налоговое право", "Криминалистика"],
        4: ["Нотариат", "Адвокатура", "Международное право",
            "Экологическое право", "Юридическая психология",
            "Правоохранительные органы"],
    },
}

# Предметы, которые идут в особом кабинете (поле «особый кабинет» у пары)
SPORT_SUBJECT = "Физическая культура"
SPORT_ROOM = "Спортзал"
LAB_WORDS = ("программирован", "Базы данных", "1С", "Компьютерная графика",
             "Web", "Ремонт", "Цифровые", "Микропроцессор", "3D")
LAB_COUNT = 4

DESCRIPTIONS = {
    "Математика": (
        "Алгебра, функции, начала анализа и вероятность. Каждая тема "
        "заканчивается самостоятельной работой, в конце семестра зачёт."
    ),
    "Физическая культура": (
        "Занятия в спортзале: общая физическая подготовка, волейбол, "
        "баскетбол. Нужна сменная спортивная форма."
    ),
    "Информатика": (
        "Работа с документами, таблицами и презентациями, основы сетей "
        "и безопасности в интернете."
    ),
    "Основы программирования": (
        "Первый язык программирования: переменные, условия, циклы, "
        "функции. Еженедельные практические задания в лаборатории."
    ),
    "Базы данных": (
        "Проектирование таблиц, язык SQL, связи и индексы. Итог семестра — "
        "небольшая база данных по выбранной теме."
    ),
    "1С: Бухгалтерия": (
        "Ведение учёта в программе 1С на учебной базе: документы, "
        "проводки, отчётность."
    ),
    "Английский язык": (
        "Разговорная практика, грамматика и профессиональная лексика. "
        "Раз в месяц — аудирование и письменный тест."
    ),
    "Казахский язык": (
        "Развитие речи, чтение и письмо, деловая лексика. Устный зачёт "
        "в конце семестра."
    ),
    "Гражданское право": (
        "Субъекты и объекты гражданских правоотношений, договоры, "
        "ответственность. Практика — разбор судебных дел."
    ),
    "Финансовый учёт": (
        "Учёт активов, обязательств и капитала, составление финансовой "
        "отчётности по учебным примерам."
    ),
}

MALE_FIRST = [
    "Александр", "Алексей", "Андрей", "Антон", "Артём", "Виктор",
    "Владимир", "Дмитрий", "Евгений", "Иван", "Игорь", "Максим", "Михаил",
    "Николай", "Олег", "Павел", "Сергей", "Юрий", "Роман", "Денис",
    "Айдар", "Алмас", "Арман", "Асхат", "Бауыржан", "Берик", "Дастан",
    "Ербол", "Ермек", "Жандос", "Данияр", "Мейрам", "Нурлан", "Нуржан",
    "Серик", "Талгат", "Тимур", "Руслан", "Азамат", "Даулет", "Марат",
    "Болат", "Ержан", "Камшат",
]
FEMALE_FIRST = [
    "Айгерим", "Айнур", "Алина", "Анастасия", "Анна", "Асель", "Аружан",
    "Динара", "Дарья", "Екатерина", "Жансая", "Зарина", "Ирина", "Камила",
    "Карина", "Лаура", "Мадина", "Мария", "Милана", "Назерке", "Наталья",
    "Ольга", "Салтанат", "Светлана", "София", "Татьяна", "Улжан", "Фатима",
    "Эльмира", "Юлия", "Гульмира", "Гульнара", "Инкар", "Томирис",
    "Ляззат", "Венера",
]
MALE_SURNAMES = [
    "Ахметов", "Абдуллин", "Алиев", "Байжанов", "Бекенов", "Джумабаев",
    "Касымов", "Мустафин", "Оспанов", "Рахимов", "Серикбаев", "Тулегенов",
    "Утебаев", "Сейтказин", "Нурмагамбетов", "Искаков", "Жунусов",
    "Каримов", "Сатыбалдин", "Омаров",
    "Иванов", "Петров", "Смирнов", "Кузнецов", "Попов", "Васильев",
    "Соколов", "Михайлов", "Новиков", "Фёдоров", "Морозов", "Волков",
    "Алексеев", "Лебедев", "Семёнов", "Егоров", "Павлов", "Козлов",
    "Степанов", "Николаев", "Орлов", "Андреев", "Макаров", "Захаров",
    "Зайцев", "Соловьёв", "Борисов", "Яковлев", "Григорьев", "Романов",
    "Кравченко", "Бондаренко", "Ткаченко", "Шевченко", "Ковальчук",
    "Мельник", "Ким", "Пак", "Ли", "Цой",
]
MALE_PATRONYMICS = [
    "Александрович", "Алексеевич", "Андреевич", "Викторович", "Владимирович",
    "Дмитриевич", "Евгеньевич", "Иванович", "Игоревич", "Михайлович",
    "Николаевич", "Олегович", "Павлович", "Сергеевич", "Юрьевич",
    "Айдарович", "Арманович", "Асхатович", "Бауыржанович", "Берикович",
    "Ерболович", "Ермекович", "Жандосович", "Нурланович", "Серикович",
    "Талгатович", "Тимурович", "Русланович", "Маратович", "Болатович",
]

CHANGE_NOTES = ["Консультация", "Контрольная работа", "Практикум", "Зачёт"]

# Праздники, которые повторяются каждый год (перенос выходных не учтён)
HOLIDAYS = [
    (1, 1, "Новый год"), (1, 2, "Новый год"),
    (1, 7, "Рождество"), (3, 8, "Международный женский день"),
    (3, 21, "Наурыз мейрамы"), (3, 22, "Наурыз мейрамы"),
    (3, 23, "Наурыз мейрамы"),
    (5, 1, "Праздник единства народа Казахстана"),
    (5, 7, "День защитника Отечества"), (5, 9, "День Победы"),
    (7, 6, "День столицы"), (8, 30, "День Конституции"),
    (10, 25, "День Республики"),
    (12, 16, "День Независимости"), (12, 17, "День Независимости"),
]


# ---------------------------------------------------------------------------
# Чистая логика (без Django, её можно проверить отдельно)
# ---------------------------------------------------------------------------

@dataclass
class Person:
    last: str
    first: str
    patronymic: str
    female: bool

    @property
    def full(self):
        return f"{self.last} {self.first} {self.patronymic}"


@dataclass
class TeacherPlan:
    idx: int
    person: Person
    tag: str
    subjects: set = field(default_factory=set)
    load: int = 0
    teacher_id: int = 0

    @property
    def login(self):
        return f"demoteacher{self.idx + 1:02d}@gmail.com"


@dataclass
class PairPlan:
    key: tuple
    subject: str
    teacher: int
    groups: list
    room: str
    description: str
    spec: int = 0
    course: int = 1
    pair_id: int = 0


@dataclass
class GroupPlan:
    idx: int
    spec: int
    course: int
    number: int
    shift: int
    name: str
    room: str
    curator: int
    students: int
    counts: list
    subjects: list
    quotas: dict
    group_id: int = 0


@dataclass
class SlotPlan:
    group: int
    weekday: int
    number: int
    week: int
    key: tuple
    room: str


@dataclass
class StudentPlan:
    idx: int
    group: int
    person: Person
    ability: float
    skip: float
    ill_days: set = field(default_factory=set)
    user_id: int = 0

    @property
    def login(self):
        return f"demostudent{self.idx + 1:04d}@gmail.com"


@dataclass
class Plan:
    teachers: list
    groups: list
    pairs: dict
    slots: list
    busy: dict
    duties: list
    students: list


def room_key(room):
    return " ".join((room or "").split()).casefold()


def female_surname(surname):
    for ending, replacement in (
        ("ский", "ская"), ("цкий", "цкая"), ("ов", "ова"), ("ев", "ева"),
        ("ёв", "ёва"), ("ин", "ина"), ("ын", "ына"),
    ):
        if surname.endswith(ending):
            return surname[:-len(ending)] + replacement

    return surname


def make_person(rng, taken):
    """Случайное ФИО; повторы допускаются, только если свободных не нашлось."""
    person = None

    for _ in range(60):
        female = rng.random() < 0.5
        surname = rng.choice(MALE_SURNAMES)
        patronymic = rng.choice(MALE_PATRONYMICS)

        if female:
            person = Person(
                female_surname(surname),
                rng.choice(FEMALE_FIRST),
                patronymic[:-3] + "вна",
                True,
            )
        else:
            person = Person(
                surname, rng.choice(MALE_FIRST), patronymic, False
            )

        if person.full not in taken:
            break

    taken.add(person.full)

    return person


def curriculum(spec_code, course):
    return COMMON_SUBJECTS[course] + SPECIALTY_SUBJECTS[spec_code][course]


def pair_room(subject):
    """Особый кабинет предмета или пустая строка (кабинет группы)."""
    if subject == SPORT_SUBJECT:
        return SPORT_ROOM

    if any(word in subject for word in LAB_WORDS):
        return f"Лаб-{sum(map(ord, subject)) % LAB_COUNT + 1}"

    return ""


def pair_description(subject, rng):
    if subject in DESCRIPTIONS:
        return DESCRIPTIONS[subject]

    if rng.random() < 0.35:
        return ""

    return (
        f"Дисциплина «{subject}»: лекции и практические занятия, "
        "контрольные работы по темам, итоговая оценка выставляется "
        "по сумме баллов за семестр."
    )


def split_quota(total, subjects, rng):
    """Делит число занятий в неделю между предметами почти поровну."""
    base, extra = divmod(total, len(subjects))
    order = list(range(len(subjects)))
    rng.shuffle(order)
    quotas = {subject: base for subject in subjects}

    for index in order[:extra]:
        quotas[subjects[index]] += 1

    return quotas


def day_counts(rng, max_pair):
    """Сколько пар в каждый день пн–сб: в основном по максимуму."""
    counts = [max_pair] * 5 + [0]

    for day in rng.sample(range(5), rng.choice([0, 1, 1, 2])):
        counts[day] = max(1, max_pair - 1)

    if rng.random() < 0.4:
        counts[5] = min(max_pair, rng.choice([2, 3]))

    return counts


def weeks_compatible(first, second):
    return first == 0 or second == 0 or first == second


def teacher_free(busy, teacher, weekday, number, week, key):
    """Свободен ли преподаватель в ячейке (та же пара у другой группы —
    это общая лекция, она не мешает)."""
    for other_week, other_key in busy.get((teacher, weekday, number), ()):
        if other_key != key and weeks_compatible(other_week, week):
            return False

    return True


def teacher_free_on(busy, teacher, weekday, number, kind):
    """Свободен ли преподаватель в конкретную неделю (kind: 1 или 2)."""
    for other_week, _ in busy.get((teacher, weekday, number), ()):
        if other_week in (0, kind):
            return False

    return True


def assign_teachers(demands, teachers, rng):
    """Подбирает преподавателя каждой паре так, чтобы нагрузка была ровной,
    а один преподаватель вёл небольшой набор предметов."""
    order = sorted(
        demands.items(), key=lambda item: (-item[1]["load"], rng.random())
    )

    for key, demand in order:
        subject, load = demand["subject"], demand["load"]

        candidates = [
            t for t in teachers
            if subject in t.subjects and t.load + load <= TEACHER_LOAD_CAP
        ]

        if not candidates:
            candidates = [
                t for t in teachers
                if len(t.subjects) < 3 and t.load + load <= TEACHER_LOAD_CAP
            ]

        if not candidates:
            candidates = list(teachers)

        chosen = min(candidates, key=lambda t: (t.load, rng.random()))
        chosen.subjects.add(subject)
        chosen.load += load
        demand["teacher"] = chosen.idx


def fill_group(group, pairs, busy, rng, slots):
    """Расставляет пары группы по ячейкам, не ставя преподавателя в два места."""
    remaining = dict(group.quotas)
    keys = {
        subject: (group.spec, group.course, subject)
        for subject in group.subjects
    }

    for weekday in range(1, 7):
        used_today = Counter()
        split_today = False   # в день у группы не больше одной разделённой ячейки

        for number in range(1, group.counts[weekday - 1] + 1):
            def free(subject, week):
                key = keys[subject]

                return (
                    remaining[subject] > 0
                    and teacher_free(
                        busy, pairs[key].teacher, weekday, number, week, key
                    )
                )

            def order(subject):
                return (used_today[subject], -remaining[subject], rng.random())

            whole = sorted(
                (s for s in remaining if free(s, 0)), key=order
            )

            if not whole:
                break

            chosen = []

            if not split_today and rng.random() < SPLIT_PROBABILITY:
                upper = sorted(
                    (s for s in remaining if free(s, 1)), key=order
                )
                lower = sorted(
                    (s for s in remaining if free(s, 2)), key=order
                )

                if upper and lower:
                    first = upper[0]
                    second = next((s for s in lower if s != first), None)

                    if second is not None:
                        chosen = [(first, 1), (second, 2)]
                        split_today = True

            if not chosen:
                chosen = [(whole[0], 0)]

            for subject, week in chosen:
                key = keys[subject]
                remaining[subject] -= 1
                used_today[subject] += 1
                busy[(pairs[key].teacher, weekday, number)].append(
                    (week, key)
                )
                slots.append(SlotPlan(
                    group.idx, weekday, number, week, key,
                    pairs[key].room,
                ))


def plan_college(rng, cfg, max_pair, reserved_names=(), reserved_rooms=(),
                 taken_people=()):
    """Придумывает весь колледж: группы, преподавателей, пары, расписание,
    дежурных и студентов. Ничего не пишет в базу."""
    names = set(reserved_names)
    rooms = {room_key(room) for room in reserved_rooms}
    people = set(taken_people)

    # Три цифры названия (курс и номер) не повторяются у разных факультетов
    digits = {name[-3:] for name in names}

    groups = []

    for spec_idx, (code, _, _) in enumerate(SPECIALTIES[:cfg["specs"]]):
        for course in range(1, 5):
            number_in_course = 1

            for number in range(cfg["per_course"]):
                while f"{course}{number_in_course:02d}" in digits:
                    number_in_course += 1

                if number_in_course > 99:
                    raise RuntimeError(
                        f"Не нашлось свободного номера группы {code}-{course}xx."
                    )

                name = f"{code}-{course}{number_in_course:02d}"
                names.add(name)
                digits.add(name[-3:])
                number_in_course += 1

                room_number = course * 100 + 1

                while str(room_number) in rooms:
                    room_number += 1

                rooms.add(str(room_number))
                subjects = curriculum(code, course)
                counts = day_counts(rng, max_pair)

                groups.append(GroupPlan(
                    idx=len(groups), spec=spec_idx, course=course,
                    number=number, shift=1 + (number + course) % 2, name=name,
                    room=str(room_number), curator=-1,
                    students=rng.randint(*cfg["students"]),
                    counts=counts, subjects=subjects,
                    quotas=split_quota(sum(counts), subjects, rng),
                ))

    # Нужные пары: одна пара на специальность, курс и предмет — её ведут у
    # всех групп этого курса (так задумана связь «пара — несколько групп»)
    demands = {}

    for group in groups:
        code = SPECIALTIES[group.spec][0]

        for subject in group.subjects:
            key = (group.spec, group.course, subject)
            demand = demands.setdefault(
                key, {"subject": subject, "load": 0, "groups": [],
                      "code": code}
            )
            demand["load"] += group.quotas[subject]
            demand["groups"].append(group.idx)

    total_load = sum(d["load"] for d in demands.values())
    teacher_count = max(8, math.ceil(total_load / TEACHER_LOAD))
    tags = [name for name, _ in TEACHER_TAGS]
    teachers = [
        TeacherPlan(
            idx=i,
            person=make_person(rng, people),
            tag=rng.choices(tags, TEACHER_TAG_WEIGHTS)[0],
        )
        for i in range(teacher_count)
    ]

    assign_teachers(demands, teachers, rng)

    pairs = {}

    for key, demand in demands.items():
        subject = demand["subject"]
        pairs[key] = PairPlan(
            key=key, subject=subject, teacher=demand["teacher"],
            groups=demand["groups"], room=pair_room(subject),
            description=pair_description(subject, rng),
            spec=key[0], course=key[1],
        )

    # Куратор: преподаватель из тех, кто ведёт пары в группе; стараемся,
    # чтобы один не курировал много групп
    curated = Counter()

    for group in groups:
        candidates = sorted({
            pairs[(group.spec, group.course, s)].teacher
            for s in group.subjects
        })
        group.curator = min(
            candidates, key=lambda t: (curated[t], rng.random())
        )
        curated[group.curator] += 1

    # Расписание: самые «тесные» группы первыми
    busy = defaultdict(list)
    slots = []

    for group in sorted(groups, key=lambda g: rng.random()):
        fill_group(group, pairs, busy, rng, slots)

    # Дежурные: на каждый день и смену один-два преподавателя
    duties = []

    for shift in (1, 2):
        for weekday in range(1, 7):
            for teacher in rng.sample(range(len(teachers)), rng.choice([1, 2])):
                duties.append((shift, weekday, teacher))

    # Студенты
    students = []

    for group in groups:
        for _ in range(group.students):
            ability = min(92.0, max(48.0, rng.gauss(74, 11)))
            skip = rng.choice([0.02, 0.03, 0.04, 0.06, 0.12, 0.25])
            students.append(StudentPlan(
                idx=len(students), group=group.idx,
                person=make_person(rng, people), ability=ability, skip=skip,
            ))

    return Plan(teachers, groups, pairs, slots, busy, duties, students)


def schedule_stats(plan):
    """Сколько ячеек недели заполнено и сколько осталось пустых."""
    per_group = Counter()

    for slot in plan.slots:
        per_group[slot.group] += 1

    wanted = sum(sum(g.counts) for g in plan.groups)
    placed = len({
        (s.group, s.weekday, s.number) for s in plan.slots
    })

    return {
        "wanted": wanted,
        "placed": placed,
        "lowest": min(per_group.values()) if per_group else 0,
        "split": sum(1 for s in plan.slots if s.week == 1),
    }


def plan_changes(plan, rng, today, kind_of, school_day,
                 span=(-14, 14), rate=0.04):
    """Разовые правки: отмены, замены и переносы вокруг сегодняшнего дня."""
    by_cell = defaultdict(list)

    for slot in plan.slots:
        by_cell[(slot.group, slot.weekday)].append(slot)

    def active(group, day):
        kind = kind_of(day)

        return {
            slot.number: slot
            for slot in by_cell.get((group, day.isoweekday()), ())
            if slot.week in (0, kind)
        }

    days = [
        today + timedelta(days=offset)
        for offset in range(span[0], span[1] + 1)
        if school_day(today + timedelta(days=offset))
    ]
    max_number = max((s.number for s in plan.slots), default=1)
    changes = []
    used = set()
    replaced = defaultdict(set)       # (дата, номер) -> преподаватели
    targets = set()                   # (группа, дата, номер) — куда перенесли

    for group in plan.groups:
        for day in days:
            for number, slot in sorted(active(group.idx, day).items()):
                if rng.random() >= rate:
                    continue

                cell = (group.idx, day, number)

                if cell in used or cell in targets:
                    continue

                roll = rng.random()
                pair = plan.pairs[slot.key]

                if roll < 0.35:
                    used.add(cell)
                    changes.append({
                        "type": "CANCEL", "group": group.idx, "date": day,
                        "key": slot.key, "number": number,
                    })

                elif roll < 0.75:
                    kind = kind_of(day)
                    options = [
                        t.idx for t in plan.teachers
                        if t.idx != pair.teacher
                        and t.idx not in replaced[(day, number)]
                        and teacher_free_on(
                            plan.busy, t.idx, day.isoweekday(), number, kind
                        )
                    ]

                    if not options:
                        continue

                    teacher = rng.choice(options)
                    replaced[(day, number)].add(teacher)
                    used.add(cell)
                    changes.append({
                        "type": "REPLACE", "group": group.idx, "date": day,
                        "key": slot.key, "number": number,
                        "teacher": teacher,
                        "name": (
                            rng.choice(CHANGE_NOTES)
                            if rng.random() < 0.25 else None
                        ),
                    })

                else:
                    later = [
                        d for d in days
                        if day < d <= day + timedelta(days=6)
                    ]

                    if not later:
                        continue

                    new_day = rng.choice(later)
                    free_numbers = [
                        n for n in range(1, max_number + 1)
                        if n not in active(group.idx, new_day)
                        and (group.idx, new_day, n) not in targets
                        and (group.idx, new_day, n) not in used
                        and pair.teacher not in replaced[(new_day, n)]
                        and teacher_free_on(
                            plan.busy, pair.teacher, new_day.isoweekday(),
                            n, kind_of(new_day),
                        )
                    ]

                    if not free_numbers:
                        continue

                    new_number = rng.choice(free_numbers)
                    replaced[(new_day, new_number)].add(pair.teacher)
                    targets.add((group.idx, new_day, new_number))
                    used.add(cell)
                    changes.append({
                        "type": "MOVE", "group": group.idx, "date": day,
                        "key": slot.key, "number": number,
                        "new_date": new_day, "new_number": new_number,
                    })

    return changes


def prepare_students(rng, students, window_days):
    """Болезни: небольшая часть студентов на несколько дней «Б»."""
    for student in students:
        if window_days and rng.random() < 0.08:
            start = rng.choice(window_days)

            for offset in range(rng.randint(3, 6)):
                student.ill_days.add(start + timedelta(days=offset))


def lesson_marks(rng, students, day, attendance_marked, graded):
    """Записи дневника за одно занятие: [(студент, вид, баллы)]."""
    if not (attendance_marked or graded):
        return []

    result = []

    for student in students:
        if day in student.ill_days:
            result.append((student, "ill", None))
        elif rng.random() < student.skip:
            result.append((student, "absent", None))
        elif graded:
            score = int(round(rng.gauss(student.ability, 9)))
            result.append((student, "score", min(100, max(20, score))))

    return result


def semester_dates(number, academic_year):
    """Даты семестра 1–8 подряд, так что 7-й идёт осенью этого учебного года."""
    if number % 2:
        year = academic_year - (7 - number) // 2

        return date(year, 9, 1), date(year, 12, 25)

    year = academic_year + 1 - (8 - number) // 2

    return date(year, 1, 11), date(year, 5, 28)


def pair_times(first_start, number_of_pairs):
    """Время пар смены: пары по 80 минут, перемены 10, 20, 10 минут."""
    breaks = [10, 20, 10, 10, 10, 10]
    start = datetime.combine(date(2000, 1, 1), first_start)
    pairs, gaps = [], []

    for index in range(number_of_pairs):
        end = start + timedelta(minutes=80)
        pairs.append((start.time(), end.time()))

        if index < number_of_pairs - 1:
            nxt = end + timedelta(minutes=breaks[index % len(breaks)])
            gaps.append((end.time(), nxt.time()))
            start = nxt

    return pairs, gaps


# ---------------------------------------------------------------------------
# Работа с базой
# ---------------------------------------------------------------------------

def say(text=""):
    print(text, flush=True)


def setup_django():
    root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

    import django

    django.setup()


def check_tables():
    """Проверяет, что таблицы и нужные столбцы на месте; иначе подсказывает
    скрипт, который их создаёт. Возвращает True, если всё в порядке."""
    from django.db import DatabaseError, OperationalError, connection

    try:
        connection.ensure_connection()
    except OperationalError as error:
        say("Не удалось подключиться к базе данных:")
        say(f"  {error}")
        say("Проверьте, что PostgreSQL запущен, а DB_NAME, DB_USER, "
            "DB_PASSWORD, DB_HOST в окружении (или в settings.py) верны.")

        return False

    from diary.models import Mark
    from schedule.models import (
        BreakHours, Calendar, Course, Day, Duty, Group, GroupTag, Pair,
        PairGroup, Profile, ScheduleChange, Semester, Shift, StudyHours,
        Teacher, TeacherTag, Weekday,
    )

    models = (
        GroupTag, TeacherTag, Teacher, Course, Shift, Group, Pair, PairGroup,
        Weekday, Calendar, StudyHours, BreakHours, Day, Duty, Semester,
        ScheduleChange, Profile, Mark,
    )
    missing = []

    for model in models:
        try:
            model.objects.exists()
        except DatabaseError:
            missing.append(model._meta.db_table)

    if not missing:
        return True

    say("В базе не хватает таблиц: " + ", ".join(missing) + ".")
    say("Создайте их командами:")
    say("  python manage.py migrate")
    say("  python manage.py init_reference")
    say("Потом запустите этот скрипт ещё раз.")

    return False


def demo_exists():
    from django.contrib.auth import get_user_model

    from schedule.models import GroupTag

    return (
        GroupTag.objects.filter(tag_name__endswith=DEMO_SUFFIX).exists()
        or get_user_model().objects.filter(
            username__regex=DEMO_LOGIN_REGEX
        ).exists()
    )


def clear_demo(assume_yes):
    from django.contrib.auth import get_user_model
    from django.db import transaction

    from schedule.models import (
        Group, GroupTag, Pair, Profile, Teacher, TeacherTag,
    )

    User = get_user_model()
    users = User.objects.filter(username__regex=DEMO_LOGIN_REGEX)
    groups = Group.objects.filter(group_tag__tag_name__endswith=DEMO_SUFFIX)

    say("Будет удалено:")
    say(f"  групп: {groups.count()}, пользователей: {users.count()}")

    if not assume_yes:
        if input("Введите ДА, чтобы удалить: ").strip() != "ДА":
            say("Отменено.")

            return

    with transaction.atomic():
        teacher_ids = list(
            Profile.objects.filter(
                user__in=users, teacher__isnull=False
            ).values_list("teacher_id", flat=True)
        )
        pairs_deleted = Pair.objects.filter(
            teacher_id__in=teacher_ids
        ).delete()[0]
        groups_deleted = groups.delete()[0]
        users_deleted = users.delete()[0]
        teachers_deleted = Teacher.objects.filter(
            pk__in=teacher_ids
        ).delete()[0]
        tags_deleted = GroupTag.objects.filter(
            tag_name__endswith=DEMO_SUFFIX
        ).delete()[0]

        for name, _ in TEACHER_TAGS:
            TeacherTag.objects.filter(
                tag_name=name, teacher__isnull=True
            ).delete()

    say("Готово. Удалено записей (с зависимыми):")
    say(f"  пары и их занятия: {pairs_deleted}")
    say(f"  группы и их расписание: {groups_deleted}")
    say(f"  пользователи, профили, оценки: {users_deleted}")
    say(f"  преподаватели и дежурства: {teachers_deleted}")
    say(f"  теги групп: {tags_deleted}")
    say("Семестры, звонки и календарь остались.")


def ensure_reference(max_pair, calendar_range, academic_year):
    """Курсы, смены, дни недели, звонки, семестры и календарь, если их нет."""
    from schedule.models import (
        BreakHours, Calendar, Course, Semester, Shift, StudyHours, Weekday,
    )

    for course in range(1, 5):
        Course.objects.get_or_create(course_id=course)

    for shift in (1, 2):
        Shift.objects.get_or_create(shift_id=shift)

    for number, name in enumerate(WEEKDAY_NAMES, 1):
        Weekday.objects.get_or_create(
            weekday_id=number, defaults={"weekday_name": name}
        )

    made = []

    for shift, first in ((1, time(8, 30)), (2, time(14, 40))):
        if StudyHours.objects.filter(shift_id=shift).exists():
            continue

        pairs, gaps = pair_times(first, max_pair)
        StudyHours.objects.bulk_create([
            StudyHours(shift_id=shift, pair_number=i,
                       pair_start_time=a, pair_end_time=b)
            for i, (a, b) in enumerate(pairs, 1)
        ])

        if not BreakHours.objects.filter(shift_id=shift).exists():
            BreakHours.objects.bulk_create([
                BreakHours(shift_id=shift, break_number=i,
                           break_start_time=a, break_end_time=b)
                for i, (a, b) in enumerate(gaps, 1)
            ])

        made.append(f"звонки {shift} смены")

    semesters = 0

    for number in range(1, 9):
        if Semester.objects.filter(semester_number=number).exists():
            continue

        start, end = semester_dates(number, academic_year)

        if Semester.objects.filter(
            start_date__lte=end, end_date__gte=start
        ).exists():
            continue

        Semester.objects.create(
            semester_number=number, start_date=start, end_date=end
        )
        semesters += 1

    if semesters:
        made.append(f"семестров: {semesters}")

    first, last = calendar_range
    existing = set(
        Calendar.objects.filter(date__range=(first, last))
        .values_list("date", flat=True)
    )
    holidays = {(m, d): name for m, d, name in HOLIDAYS}
    rows = []
    day = first

    while day <= last:
        if day not in existing:
            name = holidays.get((day.month, day.day))
            rows.append(Calendar(
                date=day, weekday=day.isoweekday(),
                is_holiday=name is not None, holiday_name=name,
            ))

        day += timedelta(days=1)

    Calendar.objects.bulk_create(rows, batch_size=500)

    if rows:
        made.append(f"дней календаря: {len(rows)}")

    return made


def save_people_and_groups(plan, password_hash):
    """Теги, преподаватели, группы, пары, расписание, студенты."""
    from django.contrib.auth import get_user_model

    from schedule.models import (
        Day, Duty, Group, GroupTag, Pair, PairGroup, Profile, Teacher,
        TeacherTag, ROLE_ADMIN, ROLE_STUDENT, ROLE_TEACHER,
    )

    User = get_user_model()

    group_tags = {}

    for code, title, color in SPECIALTIES:
        tag = GroupTag.objects.filter(code=code).first()

        if tag is None:
            tag = GroupTag.objects.create(
                code=code, tag_name=title + DEMO_SUFFIX, tag_color=color
            )
        elif not tag.tag_name.endswith(DEMO_SUFFIX):
            raise RuntimeError(
                f"Код {code} уже занят факультетом «{tag.tag_name}»: демо-"
                f"данные не смешиваются с настоящими. Удалите факультет "
                f"или поменяйте ему код."
            )

        group_tags[code] = tag

    teacher_tags = {}

    for name, color in TEACHER_TAGS:
        tag, _ = TeacherTag.objects.get_or_create(
            tag_name=name, defaults={"tag_color": color}
        )
        teacher_tags[name] = tag

    # Преподаватели и их учётные записи
    teacher_rows = [
        Teacher(
            teacher_name=t.person.full, teacher_tag=teacher_tags[t.tag]
        )
        for t in plan.teachers
    ]
    Teacher.objects.bulk_create(teacher_rows)

    for plan_teacher, row in zip(plan.teachers, teacher_rows):
        plan_teacher.teacher_id = row.pk

    admin = User(
        username=ADMIN_LOGIN, email=ADMIN_LOGIN, password=password_hash,
        first_name="Демо", last_name="Администратор", is_staff=True,
    )
    teacher_users = [
        User(
            username=t.login, email=t.login, password=password_hash,
            first_name=t.person.first, last_name=t.person.last,
        )
        for t in plan.teachers
    ]
    User.objects.bulk_create([admin] + teacher_users, batch_size=500)

    Profile.objects.bulk_create(
        [Profile(user_id=admin.pk, role=ROLE_ADMIN)]
        + [
            Profile(
                user_id=user.pk, role=ROLE_TEACHER,
                teacher_id=t.teacher_id, patronymic=t.person.patronymic,
            )
            for t, user in zip(plan.teachers, teacher_users)
        ],
        batch_size=500,
    )

    # Группы
    group_rows = [
        Group(
            group_tag=group_tags[SPECIALTIES[g.spec][0]],
            group_curator_id=plan.teachers[g.curator].teacher_id,
            group_course_id=g.course, shift_id=g.shift,
            group_name=g.name, room=g.room,
        )
        for g in plan.groups
    ]
    Group.objects.bulk_create(group_rows)

    for group, row in zip(plan.groups, group_rows):
        group.group_id = row.pk

    # Пары и привязка к группам
    pair_list = list(plan.pairs.values())
    pair_rows = [
        Pair(
            teacher_id=plan.teachers[p.teacher].teacher_id,
            pair_name=p.subject, description=p.description,
            faculty=group_tags[SPECIALTIES[p.spec][0]], course_id=p.course,
        )
        for p in pair_list
    ]
    Pair.objects.bulk_create(pair_rows)

    for pair, row in zip(pair_list, pair_rows):
        pair.pair_id = row.pk

    PairGroup.objects.bulk_create([
        PairGroup(pair_id=p.pair_id, group_id=plan.groups[g].group_id)
        for p in pair_list for g in p.groups
    ], batch_size=1000)

    Day.objects.bulk_create([
        Day(
            group_id=plan.groups[s.group].group_id,
            pair_id=plan.pairs[s.key].pair_id,
            pair_number=s.number, weekday_id=s.weekday,
            room=s.room, week=s.week,
        )
        for s in plan.slots
    ], batch_size=1000)

    Duty.objects.bulk_create([
        Duty(
            shift_id=shift, weekday=weekday,
            teacher_id=plan.teachers[teacher].teacher_id,
        )
        for shift, weekday, teacher in plan.duties
    ], ignore_conflicts=True)

    # Студенты
    student_users = [
        User(
            username=s.login, email=s.login, password=password_hash,
            first_name=s.person.first, last_name=s.person.last,
        )
        for s in plan.students
    ]
    User.objects.bulk_create(student_users, batch_size=500)

    for student, user in zip(plan.students, student_users):
        student.user_id = user.pk

    Profile.objects.bulk_create([
        Profile(
            user_id=s.user_id, role=ROLE_STUDENT,
            group_id=plan.groups[s.group].group_id,
            patronymic=s.person.patronymic,
        )
        for s in plan.students
    ], batch_size=500)


def save_changes(plan, changes, calendar_ids):
    from schedule.models import ScheduleChange

    rows = []

    for change in changes:
        pair = plan.pairs[change["key"]]
        row = ScheduleChange(
            calendar_id=calendar_ids[change["date"]],
            group_id=plan.groups[change["group"]].group_id,
            pair_id=pair.pair_id, old_pair_number=change["number"],
            change_type=change["type"],
        )

        if change["type"] == "REPLACE":
            row.new_teacher_id = plan.teachers[change["teacher"]].teacher_id
            row.new_pair_name = change["name"]

        if change["type"] == "MOVE":
            row.new_calendar_id = calendar_ids[change["new_date"]]
            row.new_pair_number = change["new_number"]

        rows.append(row)

    ScheduleChange.objects.bulk_create(rows, batch_size=500)

    return Counter(change["type"] for change in changes)


def save_marks(plan, rng, today, weeks):
    """Оценки и отметки Н/Б за последние недели по настоящему расписанию
    сайта: отменённых и перенесённых занятий в дневнике нет."""
    from diary.lessons import week_lessons
    from diary.models import MARK_ABSENT, MARK_ILL, MARK_SCORE, Mark

    kinds = {"score": MARK_SCORE, "absent": MARK_ABSENT, "ill": MARK_ILL}
    monday = today - timedelta(days=today.weekday())
    mondays = [monday - timedelta(weeks=i) for i in range(weeks - 1, -1, -1)]
    by_group = defaultdict(list)

    for student in plan.students:
        by_group[student.group].append(student)

    window = [
        m + timedelta(days=d) for m in mondays for d in range(6)
        if m + timedelta(days=d) < today
    ]
    prepare_students(rng, plan.students, window)

    batch = []
    total = 0
    lessons = 0

    for group in plan.groups:
        students = by_group[group.idx]

        for week_start in mondays:
            for day, held in week_lessons(group.group_id, week_start):
                if day >= today:
                    continue

                for lesson in held:
                    lessons += 1
                    entries = lesson_marks(
                        rng, students, day,
                        rng.random() < ATTENDANCE_SHARE,
                        rng.random() < GRADED_LESSON_SHARE,
                    )

                    for student, kind, score in entries:
                        batch.append(Mark(
                            student_id=student.user_id,
                            pair_id=lesson["pair_id"], lesson_date=day,
                            pair_number=lesson["number"],
                            kind=kinds[kind], score=score,
                            teacher_id=lesson["teacher_id"],
                        ))

                    if len(batch) >= 5000:
                        Mark.objects.bulk_create(batch, batch_size=2000)
                        total += len(batch)
                        batch = []

    if batch:
        Mark.objects.bulk_create(batch, batch_size=2000)
        total += len(batch)

    return lessons, total


def write_accounts(path, plan):
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        out = csv.writer(handle, delimiter=";")
        out.writerow(["Почта (логин)", "Пароль", "Роль", "ФИО", "Группа"])
        out.writerow([ADMIN_LOGIN, DEMO_PASSWORD, "администратор",
                      "Администратор Демо", ""])

        for teacher in plan.teachers:
            out.writerow([teacher.login, DEMO_PASSWORD, "преподаватель",
                          teacher.person.full, ""])

        for student in plan.students:
            out.writerow([student.login, DEMO_PASSWORD, "студент",
                          student.person.full,
                          plan.groups[student.group].name])


def build(args):
    from django.contrib.auth.hashers import make_password
    from django.db import transaction

    from diary.lessons import holiday_dates, is_school_day
    from schedule.limits import LAST_PAIR
    from schedule.models import Calendar, Group, Teacher
    from schedule.weeks import load_semesters, week_kind

    rng = random.Random(args.seed)
    today = args.today or date.today()
    cfg = SIZES[args.size]
    academic_year = today.year if today.month >= 7 else today.year - 1
    monday = today - timedelta(days=today.weekday())
    first_monday = monday - timedelta(weeks=args.weeks - 1)
    calendar_range = (
        min(date(academic_year, 9, 1), first_monday - timedelta(days=7)),
        max(date(academic_year + 1, 6, 30), today + timedelta(days=45)),
    )

    reserved_names = set(
        Group.objects.values_list("group_name", flat=True)
    )
    reserved_rooms = set(
        Group.objects.exclude(room="").values_list("room", flat=True)
    )
    taken_people = set(
        Teacher.objects.values_list("teacher_name", flat=True)
    )

    say("Придумываю колледж…")
    plan = plan_college(
        rng, cfg, LAST_PAIR, reserved_names, reserved_rooms, taken_people
    )
    stats = schedule_stats(plan)

    say(f"  групп: {len(plan.groups)}, преподавателей: {len(plan.teachers)}, "
        f"студентов: {len(plan.students)}, пар: {len(plan.pairs)}")
    say(f"  ячеек расписания в неделю: {stats['placed']} из "
        f"{stats['wanted']} задуманных; с верхней/нижней неделей: "
        f"{stats['split']}")

    say("Хэширую пароль (один раз для всех)…")
    password_hash = make_password(DEMO_PASSWORD)

    with transaction.atomic():
        say("Справочники, звонки, семестры, календарь…")
        made = ensure_reference(LAST_PAIR, calendar_range, academic_year)

        if made:
            say("  добавлено: " + ", ".join(made))

        say("Люди, группы, пары, расписание…")
        save_people_and_groups(plan, password_hash)

        semesters = load_semesters()
        holidays = holiday_dates(*calendar_range)

        def kind_of(day):
            return week_kind(day, semesters)

        def school_day(day):
            return is_school_day(day, holidays)

        say("Замены, отмены и переносы…")
        calendar_ids = dict(
            Calendar.objects.filter(date__range=calendar_range)
            .values_list("date", "pk")
        )
        changes = plan_changes(plan, rng, today, kind_of, school_day)
        counts = save_changes(plan, changes, calendar_ids)
        say(f"  отмен: {counts['CANCEL']}, замен: {counts['REPLACE']}, "
            f"переносов: {counts['MOVE']}")

        if args.weeks > 0:
            say(f"Оценки и отметки за {args.weeks} нед. (это самая долгая "
                "часть)…")
            lessons, marks = save_marks(plan, rng, today, args.weeks)
            say(f"  занятий: {lessons}, записей в дневнике: {marks}")

    if args.accounts:
        write_accounts(args.accounts, plan)
        say(f"Список логинов записан в {args.accounts}")

    first_student = plan.students[0]
    say()
    say("Готово. Пароль у всех демо-пользователей: " + DEMO_PASSWORD)
    say(f"  администратор: {ADMIN_LOGIN}")
    say(f"  преподаватель: {plan.teachers[0].login} "
        f"({plan.teachers[0].person.full})")
    say(f"  студент:       {first_student.login} "
        f"({first_student.person.full}, {plan.groups[first_student.group].name})")
    say("Убрать всё демо: python database/seed_demo.py --clear")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Демо-данные для RASPISITE (см. описание в начале файла)."
    )
    parser.add_argument("--size", choices=sorted(SIZES), default="medium",
                        help="размер набора (по умолчанию medium)")
    parser.add_argument("--weeks", type=int, default=6,
                        help="сколько последних недель заполнить оценками "
                             "(0 — без оценок)")
    parser.add_argument("--seed", type=int, default=2026,
                        help="число для повторяемости набора")
    parser.add_argument("--today", type=date.fromisoformat, default=None,
                        help="считать «сегодня» этой датой (ГГГГ-ММ-ДД)")
    parser.add_argument("--accounts", metavar="ФАЙЛ", default=None,
                        help="записать список логинов в CSV")
    parser.add_argument("--clear", action="store_true",
                        help="удалить демо-данные")
    parser.add_argument("--yes", action="store_true",
                        help="не спрашивать подтверждение при --clear")

    args = parser.parse_args(argv)

    if not 0 <= args.weeks <= 30:
        parser.error("--weeks: число от 0 до 30")

    return args


def main(argv=None):
    args = parse_args(argv)
    setup_django()

    if not check_tables():
        return 1

    if args.clear:
        clear_demo(args.yes)

        return 0

    if demo_exists():
        say("Демо-данные уже есть. Сначала уберите их:")
        say("    python database/seed_demo.py --clear")

        return 1

    build(args)

    return 0


if __name__ == "__main__":
    sys.exit(main())
