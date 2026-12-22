"""Журнал: свёрнутые группы и подгрузка порциями (раунд 61)."""

from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.urls import reverse

from .models import MARK_ILL, MARK_SCORE, Mark
from .tests import LESSON, JournalBase, today_is

STATIC = Path(__file__).parent / "static" / "diary"


class ChunkBase(JournalBase):
    expand = 2
    chunk = 2

    PLAIN = ("students", "lessons", "scores", "sum", "average")

    def plain(self, stats):
        """Итоги без корзин по типам (их проверяют отдельные тесты)."""
        return {key: stats[key] for key in self.PLAIN}

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        # Пороги занижены: четыре студента уже «много». Тесты, которым нужны
        # обычные пороги, возвращают их через self.patched(...).
        self.patched()

    def patched(self, **override):
        values = {
            "AUTO_EXPAND_STUDENTS": self.expand, "ROWS_CHUNK": self.chunk,
            **override,
        }
        stack = ExitStack()

        for name, value in values.items():
            stack.enter_context(mock.patch(f"diary.journal.{name}", value))

        self.addCleanup(stack.close)

    def folded(self, user=None, params=None):
        """Страница журнала с низкими порогами: группы свёрнуты."""
        return self.journal(
            user or self.admin,
            params or self.week_params(self.group, self.other_group),
        )

    def rows(self, group, user=None, offset=0, params=None, **extra):
        self.client.force_login(user or self.admin)
        query = {
            **(params or self.week_params(self.group, self.other_group)),
            "open": group.pk, "offset": offset, **extra,
        }

        with today_is(LESSON):
            return self.client.get(reverse("diary_journal_rows"), query)

    def marks(self):
        self.mark(student=self.anna, score=80)
        self.mark(student=self.boris, score=60)
        self.mark(student=self.vera, kind=MARK_ILL, score=None)


class FoldedPageTests(ChunkBase):
    def test_small_selection_is_open_at_once(self):
        self.patched(AUTO_EXPAND_STUDENTS=80, ROWS_CHUNK=30)

        response = self.journal(self.admin, self.week_params())

        self.assertFalse(response.context["collapsed"])
        self.assertEqual(len(response.context["rows"]), 3)
        self.assertNotContains(response, "data-journal-rows")
        self.assertNotContains(response, "journal_rows.js")
        self.assertNotContains(response, "data-journal-expand")

    def test_big_selection_is_folded(self):
        self.marks()

        response = self.folded()
        context = response.context

        self.assertTrue(context["collapsed"])
        self.assertEqual(context["rows"], [])
        self.assertEqual(context["students_count"], 4)
        self.assertIsNone(context["scores_count"])
        self.assertEqual(
            [(s["group"].group_name, s["students"], s["lessons"],
              s["scores"]) for s in context["group_stats"]],
            [("А-01", 3, 1, None), ("Б-02", 1, 0, None)],
        )
        self.assertContains(response, 'class="journal-divider is-folded"',
                            count=2)
        self.assertContains(
            response, 'aria-expanded="false">Развернуть', count=2
        )
        self.assertContains(response, "data-journal-expand-all")
        self.assertContains(response, "data-journal-totals")
        self.assertContains(response, "journal_rows.js")
        self.assertContains(response, "Студентов много")
        self.assertNotContains(response, "Борисов")

    def test_page_tells_where_to_load_rows(self):
        response = self.folded()

        self.assertContains(
            response,
            f'data-journal-rows="{reverse("diary_journal_rows")}"',
        )
        self.assertEqual(
            response.context["rows_url"], reverse("diary_journal_rows")
        )
        self.assertIn("group=", response.context["rows_query"])
        self.assertIn("f=1", response.context["rows_query"])

    def test_single_folded_group_has_head_but_no_expand_all(self):
        response = self.folded(params=self.week_params(self.group))

        self.assertTrue(response.context["collapsed"])
        self.assertContains(response, 'class="journal-divider is-folded"',
                            count=1)
        self.assertNotContains(response, "data-journal-expand-all")

    def test_averages_mode_is_never_folded(self):
        response = self.folded(params=self.week_params(
            self.group, self.other_group, avg="1"
        ))

        self.assertFalse(response.context["collapsed"])
        self.assertNotContains(response, "data-journal-expand")

    def test_size_limit_counts_one_chunk_not_all_students(self):
        # Строк на экране за раз — порция (2), столбец один: 2 <= 2.
        # Для всех четырёх студентов было бы 4 > 2 и журнал ушёл бы в средние.
        self.patched(GRID_MAX_CELLS=2)
        response = self.journal(
            self.admin, self.week_params(self.group, self.other_group)
        )

        self.assertTrue(response.context["collapsed"])
        self.assertEqual(response.context["auto_averages"], "")

    def test_size_limit_still_works_for_a_big_chunk(self):
        self.patched(GRID_MAX_CELLS=1)
        response = self.journal(
            self.admin, self.week_params(self.group, self.other_group)
        )

        self.assertFalse(response.context["collapsed"])
        self.assertEqual(response.context["auto_averages"], "size")

    def test_no_students_message_is_not_shown_for_folded_groups(self):
        response = self.folded()

        self.assertNotContains(response, "пока нет студентов")

    def test_export_still_has_every_student(self):
        self.client.force_login(self.admin)

        with today_is(LESSON):
            response = self.client.get(
                reverse("diary_journal_export"),
                self.week_params(self.group, self.other_group),
            )

        text = response.content.decode("utf-8-sig")

        for name in ("Борисов", "Ветрова", "Яблокова", "Чужой"):
            self.assertIn(name, text)


class ChunkTests(ChunkBase):
    def test_first_chunk_rows_next_and_totals(self):
        self.marks()

        response = self.rows(self.group)
        data = response.json()

        self.assertEqual(response.status_code, 200)
        self.assertIn("Борисов", data["html"])
        self.assertIn("Ветрова", data["html"])
        self.assertNotIn("Яблокова", data["html"])
        self.assertEqual(
            (data["next"], data["shown"], data["total"]), (2, 2, 3)
        )
        self.assertEqual(
            self.plain(data["stats"]),
            {"students": 3, "lessons": 1, "scores": 2, "sum": 140,
             "average": "70,0"},
        )

    def test_next_chunk_finishes_the_group(self):
        self.marks()

        data = self.rows(self.group, offset=2).json()

        self.assertIn("Яблокова", data["html"])
        self.assertIsNone(data["next"])
        self.assertEqual(data["shown"], 3)
        self.assertIsNone(data["stats"])

    def test_chunks_together_are_the_whole_group_once(self):
        first = self.rows(self.group).json()["html"]
        second = self.rows(self.group, offset=2).json()["html"]

        self.assertEqual((first + second).count("<tr"), 3)

    def test_html_is_table_rows_with_cells_of_the_header(self):
        self.marks()

        html = self.rows(self.group).json()["html"]

        self.assertTrue(html.lstrip().startswith("<tr"))
        self.assertEqual(html.count('class="journal-stripe-a"'), 2)
        # студент, группа, «оценок», «средний» и один столбец занятия
        self.assertEqual(html.count("<td"), 2 * 3)
        self.assertIn(">60<", html.replace(" ", "").replace("\n", ""))
        self.assertIn("journal-flag is-ill", html)

    def test_second_group_has_its_own_stripe_and_no_lessons(self):
        data = self.rows(self.other_group).json()

        self.assertIn("Чужой", data["html"])
        self.assertIn('class="journal-stripe-b"', data["html"])
        self.assertEqual(
            self.plain(data["stats"]),
            {"students": 1, "lessons": 0, "scores": 0, "sum": 0,
             "average": "—"},
        )

    def test_offsets_are_clamped(self):
        before = self.rows(self.group, offset=-5).json()
        after = self.rows(self.group, offset=99).json()

        self.assertEqual(before["shown"], 2)
        self.assertEqual(after["html"].strip(), "")
        self.assertIsNone(after["next"])

    def test_bad_parameters(self):
        self.client.force_login(self.admin)
        url = reverse("diary_journal_rows")
        params = self.week_params(self.group, self.other_group)

        with today_is(LESSON):
            self.assertEqual(self.client.get(url, params).status_code, 400)
            self.assertEqual(
                self.client.get(url, {**params, "open": "x"}).status_code, 400
            )
            self.assertEqual(
                self.client.get(
                    url, {**params, "open": self.group.pk, "offset": "y"}
                ).status_code,
                400,
            )

    def test_unfolded_selection_is_refused(self):
        # Пороги обычные: журнал открыт целиком, порции не нужны
        self.patched(AUTO_EXPAND_STUDENTS=80, ROWS_CHUNK=30)
        self.client.force_login(self.admin)

        with today_is(LESSON):
            response = self.client.get(reverse("diary_journal_rows"), {
                **self.week_params(), "open": self.group.pk,
            })

        self.assertEqual(response.status_code, 400)

    def test_group_not_in_the_selection_is_404(self):
        self.client.force_login(self.admin)

        with today_is(LESSON):
            response = self.client.get(reverse("diary_journal_rows"), {
                **self.week_params(self.group), "open": self.other_group.pk,
            })

        self.assertEqual(response.status_code, 404)

    def test_response_is_not_cached(self):
        self.assertIn("no-store", self.rows(self.group)["Cache-Control"])


class ChunkRightsTests(ChunkBase):
    def setUp(self):
        super().setUp()
        self.foreign = self.add_lesson(self.other_teacher, "Химия")
        # Оценка по чужому предмету (вторник 2026-10-20)
        Mark.objects.create(
            student=self.anna, pair=self.foreign, lesson_date=LESSON.replace(
                day=20
            ), pair_number=1, kind=MARK_SCORE, score=50,
        )
        self.mark(student=self.anna, score=80)

    def test_anonymous_and_student_are_refused(self):
        url = reverse("diary_journal_rows")
        query = {**self.week_params(), "open": self.group.pk}

        self.client.logout()
        self.assertEqual(self.client.get(url, query).status_code, 302)

        self.client.force_login(self.anna)
        self.assertEqual(self.client.get(url, query).status_code, 403)

    def test_teacher_cannot_open_a_foreign_group(self):
        response = self.rows(
            self.other_group, user=self.teacher_user,
            params={"f": "1", "week": "1", "date": "2026-10-19",
                    "group": "all"},
        )

        self.assertEqual(response.status_code, 403)

    def test_teacher_gets_only_his_own_lessons(self):
        params = {"f": "1", "week": "1", "date": "2026-10-19",
                  "group": "all"}

        teacher = self.rows(self.group, self.teacher_user, params=params)
        admin = self.rows(self.group, self.admin, params=params)

        # Две строки в порции; администратор видит и Химию: ячеек на
        # строку на одну больше (две «итоговые» и по столбцу занятия)
        self.assertEqual(teacher.json()["html"].count("<td"), 2 * 3)
        self.assertEqual(admin.json()["html"].count("<td"), 2 * 4)
        # Чужая оценка (50) в итоги преподавателя не попадает
        self.assertEqual(teacher.json()["stats"]["lessons"], 1)
        self.assertEqual(teacher.json()["stats"]["sum"], 80)
        self.assertEqual(admin.json()["stats"]["lessons"], 2)
        self.assertEqual(admin.json()["stats"]["sum"], 130)

    def test_curator_gets_every_lesson_of_his_group(self):
        type(self.group).objects.filter(pk=self.group.pk).update(
            group_curator=self.teacher
        )
        params = {"f": "1", "week": "1", "date": "2026-10-19",
                  "group": "all"}

        data = self.rows(self.group, self.teacher_user, params=params).json()

        self.assertEqual(data["stats"]["lessons"], 2)
        self.assertEqual(data["stats"]["sum"], 130)

    def test_totals_are_cached_per_person_for_a_short_time(self):
        params = {"f": "1", "week": "1", "date": "2026-10-19",
                  "group": "all"}

        first = self.rows(self.group, self.admin, params=params).json()
        self.mark(student=self.boris, score=100)
        cached = self.rows(self.group, self.admin, params=params).json()
        # у преподавателя свой ключ: чужие итоги ему не достаются
        mine = self.rows(self.group, self.teacher_user, params=params).json()

        self.assertEqual(cached["stats"], first["stats"])
        self.assertEqual(mine["stats"]["sum"], 180)

        cache.clear()
        fresh = self.rows(self.group, self.admin, params=params).json()

        self.assertEqual(fresh["stats"]["sum"], 230)


class StaticTests(ChunkBase):
    def test_script_and_styles_exist(self):
        script = (STATIC / "journal_rows.js").read_text(encoding="utf-8")

        for part in ("data-journal-rows", "data-journal-expand-all",
                     "IntersectionObserver", "window.confirm"):
            self.assertIn(part, script)

        css = (
            Path(__file__).parent.parent / "schedule" / "static" / "style.css"
        ).read_text(encoding="utf-8")

        for part in (".chunk-loader", ".journal-expand",
                     ".journal-grid tr[hidden]"):
            self.assertIn(part, css)
