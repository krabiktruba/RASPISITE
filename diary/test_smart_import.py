"""Умная загрузка: предпросмотр, применение, журнал, откат (раунд 78)."""

from datetime import date, timedelta
from unittest import mock

from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from schedule import import_journal, smart_import
from schedule.context import BACK_PARENTS, zone_of
from schedule.models import (
    IMPORT_APPLIED,
    IMPORT_PREVIEW,
    IMPORT_ROLLED_BACK,
    ActionLog,
    Day,
    Group,
    GroupTag,
    ImportBatch,
    ImportRecord,
    Pair,
    PairGroup,
    Shift,
    Teacher,
    TeacherTag,
)
from schedule.test_table_import import make_xlsx, sheet

from .models import MARK_SCORE, Mark
from .tests import LessonBase

TEACHERS = "ФИО;Кафедра\nСидоров С. С.;Математики\n"
GROUPS = "Группа;Куратор\nПО-107;Сидоров С. С.\n"
PAIRS = "Группа;Предмет;Преподаватель\nПО-107;Алгебра;Сидоров С. С.\n"
SCHEDULE = (
    "Группа;День;№ пары;Предмет;Преподаватель;Ауд.\n"
    "ПО-107;пн;1 пара;Алгебра;Сидоров С. С.;12\n"
)


def csv_file(name, text):
    return SimpleUploadedFile(name, ("﻿" + text).encode("utf-8"))


class SmartBase(LessonBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        # Новые группы «ПО-107» берут факультет по коду из названия
        cls.po_faculty = GroupTag.objects.create(
            code="ПО", tag_name="Программное обеспечение"
        )

    def login(self, user=None):
        self.client.force_login(user or self.admin)

    def upload(self, *files, user=None):
        self.login(user)

        return self.client.post(
            reverse("import_home"), {"files": list(files)}
        )

    def start(self, *files):
        response = self.upload(*files)
        batch = ImportBatch.objects.order_by("-batch_id").first()

        self.assertRedirects(
            response, reverse("import_preview", kwargs={"batch_id": batch.pk}),
            fetch_redirect_response=False,
        )

        return batch

    def form_for(self, batch, action="apply"):
        """Данные формы предпросмотра, как их отправил бы браузер."""
        batch.refresh_from_db()
        tables, plans = smart_import.load_batch(batch)
        data = {"action": action}

        for index, plan in enumerate(plans):
            if plan.get("skip"):
                data[f"kind_{index}"] = "skip"
            else:
                data[f"kind_{index}"] = plan.get("kind") or ""

            data[f"head_{index}"] = plan.get("header_row") or 0

            if plan.get("kind"):
                from schedule import import_map

                for number, target in enumerate(import_map.targets_of(plan["kind"])):
                    column = plan["map"].get(target)
                    data[f"map_{index}_{number}"] = "" if column is None else column

        return data

    def preview_url(self, batch):
        return reverse("import_preview", kwargs={"batch_id": batch.pk})

    def apply(self, batch, **changes):
        data = self.form_for(batch)
        data.update(changes)
        self.login()

        return self.client.post(self.preview_url(batch), data)

    def texts(self, response):
        return [str(message) for message in get_messages(response.wsgi_request)]

    def full_chain(self):
        return self.start(
            csv_file("t.csv", TEACHERS), csv_file("g.csv", GROUPS),
            csv_file("p.csv", PAIRS), csv_file("s.csv", SCHEDULE),
        )


class AccessTests(SmartBase):
    def test_only_staff(self):
        for name in ("import_home",):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 302)

                self.client.force_login(self.teacher_user)
                self.assertEqual(self.client.get(reverse(name)).status_code, 403)

                self.client.force_login(self.anna)
                self.assertEqual(self.client.get(reverse(name)).status_code, 403)
                self.client.logout()

    def test_post_is_refused_for_a_teacher(self):
        response = self.upload(csv_file("t.csv", TEACHERS), user=self.teacher_user)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(ImportBatch.objects.count(), 0)

    def test_admin_sees_the_page(self):
        self.login()
        response = self.client.get(reverse("import_home"))

        self.assertContains(response, "УМНАЯ ЗАГРУЗКА")
        self.assertContains(response, "Загрузок пока не было")

    def test_workshop_links_to_it(self):
        self.login()
        response = self.client.get(reverse("workshop"))

        self.assertContains(response, reverse("import_home"))

    def test_back_and_zone(self):
        for name in ("import_home", "import_preview", "import_rollback"):
            self.assertIn(name, BACK_PARENTS)

        self.assertEqual(zone_of("import_home")[0], "admin")


class UploadTests(SmartBase):
    def test_upload_makes_a_preview_and_changes_nothing(self):
        before = Teacher.objects.count()
        batch = self.start(csv_file("t.csv", TEACHERS))

        self.assertEqual(batch.status, IMPORT_PREVIEW)
        self.assertEqual(Teacher.objects.count(), before)
        self.assertEqual(batch.user_name, "boss")
        self.assertEqual(batch.filenames, "t.csv")
        self.assertEqual(len(batch.payload), 1)

    def test_preview_shows_kind_columns_and_sample(self):
        batch = self.start(csv_file("t.csv", TEACHERS))
        self.login()
        response = self.client.get(self.preview_url(batch))

        self.assertContains(response, "ПРЕДПРОСМОТР")
        self.assertContains(response, "Сидоров С. С.")
        self.assertContains(response, "A: ФИО")
        self.assertContains(response, "Добавится: 1")
        self.assertContains(response, "Применить загрузку")

    def test_no_file_is_an_error(self):
        self.login()
        response = self.client.post(reverse("import_home"), {})

        self.assertRedirects(response, reverse("import_home"), fetch_redirect_response=False)
        self.assertIn("Выберите хотя бы один файл.", self.texts(response))

    def test_unreadable_file_is_explained(self):
        response = self.upload(SimpleUploadedFile("scan.pdf", b"%PDF-1.4"))

        self.assertRedirects(response, reverse("import_home"), fetch_redirect_response=False)
        joined = " ".join(self.texts(response))
        self.assertIn("PDF", joined)
        self.assertEqual(ImportBatch.objects.count(), 0)

    def test_too_big_total_is_refused(self):
        with mock.patch.object(smart_import, "MAX_UPLOAD_BYTES", 10):
            response = self.upload(csv_file("t.csv", TEACHERS))

        self.assertIn("больше", " ".join(self.texts(response)))
        self.assertEqual(ImportBatch.objects.count(), 0)

    def test_old_previews_are_purged_on_the_next_upload(self):
        old = self.start(csv_file("t.csv", TEACHERS))
        ImportBatch.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=3)
        )
        self.start(csv_file("t.csv", TEACHERS))

        self.assertFalse(ImportBatch.objects.filter(pk=old.pk).exists())

    def test_xlsx_with_merged_group_cell(self):
        xml = sheet(
            [
                '<c r="A1" t="inlineStr"><is><t>Группа</t></is></c>'
                '<c r="B1" t="inlineStr"><is><t>Предмет</t></is></c>'
                '<c r="C1" t="inlineStr"><is><t>Преподаватель</t></is></c>',
                '<c r="A2" t="inlineStr"><is><t>ПО-107</t></is></c>'
                '<c r="B2" t="inlineStr"><is><t>Алгебра</t></is></c>'
                '<c r="C2" t="inlineStr"><is><t>Иванов И. И.</t></is></c>',
                '<c r="B3" t="inlineStr"><is><t>Физика</t></is></c>'
                '<c r="C3" t="inlineStr"><is><t>Иванов И. И.</t></is></c>',
            ],
            merges='<mergeCells><mergeCell ref="A2:A3"/></mergeCells>',
        )
        Group.objects.create(
            group_tag=self.faculty,
            group_name="ПО-107", group_course_id=1, shift_id=1
        )
        batch = self.start(SimpleUploadedFile("book.xlsx", make_xlsx(xml)))
        self.assertEqual(self.apply(batch).status_code, 302)

        names = set(
            PairGroup.objects.filter(group__group_name="ПО-107")
            .values_list("pair__pair_name", flat=True)
        )
        self.assertEqual(names, {"Алгебра", "Физика"})


class ApplyTests(SmartBase):
    def test_all_four_files_load_in_one_go(self):
        batch = self.full_chain()

        # Предпросмотр видит группу и преподавателя, которых ещё нет в базе
        self.login()
        page = self.client.get(self.preview_url(batch))
        self.assertContains(page, "Ошибок нет")

        response = self.apply(batch)

        self.assertRedirects(response, reverse("import_home"), fetch_redirect_response=False)
        teacher = Teacher.objects.get(teacher_name="Сидоров С. С.")
        group = Group.objects.get(group_name="ПО-107")
        pair = Pair.objects.get(pair_name="Алгебра")
        day = Day.objects.get(group=group)

        self.assertEqual(teacher.teacher_tag.tag_name, "Математики")
        self.assertEqual(group.group_course_id, 1)
        self.assertEqual(group.group_curator_id, teacher.pk)
        self.assertEqual(pair.teacher_id, teacher.pk)
        self.assertTrue(PairGroup.objects.filter(pair=pair, group=group).exists())
        self.assertEqual((day.weekday_id, day.pair_number, day.room), (1, 1, "12"))

    def test_batch_becomes_applied_and_keeps_a_journal(self):
        batch = self.full_chain()
        response = self.apply(batch)
        batch.refresh_from_db()

        self.assertEqual(batch.status, IMPORT_APPLIED)
        self.assertEqual(batch.payload, [])
        self.assertIsNotNone(batch.applied_at)
        self.assertGreater(batch.summary["created"], 0)
        self.assertGreater(ImportRecord.objects.filter(batch=batch).count(), 5)
        self.assertTrue(any("выполнена" in text for text in self.texts(response)))
        self.assertTrue(
            ActionLog.objects.filter(summary__contains=f"Загрузка данных №{batch.pk}")
            .exists()
        )

    def test_nothing_is_saved_when_one_table_has_an_error(self):
        bad = SCHEDULE.replace("Сидоров С. С.", "Неизвестный Н. Н.")
        batch = self.start(
            csv_file("t.csv", TEACHERS), csv_file("g.csv", GROUPS),
            csv_file("p.csv", PAIRS), csv_file("s.csv", bad),
        )
        response = self.apply(batch)

        self.assertEqual(response.status_code, 200)
        # Неизвестный преподаватель — не ошибка, а вопрос (раунд 79)
        self.assertContains(response, "Нужны ваши ответы")
        self.assertFalse(Teacher.objects.filter(teacher_name="Сидоров С. С.").exists())
        self.assertFalse(Group.objects.filter(group_name="ПО-107").exists())
        batch.refresh_from_db()
        self.assertEqual(batch.status, IMPORT_PREVIEW)

    def test_preview_shows_errors_and_blocks_apply(self):
        bad = "ФИО;Кафедра\n;Математики\n"
        batch = self.start(csv_file("t.csv", bad))
        self.login()
        page = self.client.get(self.preview_url(batch))

        self.assertContains(page, "ничего не будет сохранено")
        self.assertContains(page, "disabled")

    def test_changed_settings_need_a_new_preview(self):
        batch = self.start(csv_file("t.csv", TEACHERS))
        data = self.form_for(batch)
        data["kind_0"] = "groups"
        self.login()
        response = self.client.post(self.preview_url(batch), data)

        self.assertEqual(response.status_code, 200)
        self.assertIn("Вы поменяли настройки", " ".join(self.texts(response)))
        self.assertFalse(Teacher.objects.filter(teacher_name="Сидоров С. С.").exists())
        batch.refresh_from_db()
        self.assertEqual(batch.status, IMPORT_PREVIEW)
        self.assertEqual(batch.plan[0]["kind"], "groups")

    def test_a_table_without_a_kind_blocks_apply(self):
        batch = self.start(
            csv_file("t.csv", TEACHERS), csv_file("x.csv", "Цвет;Размер\nкрасный;1\n")
        )
        response = self.apply(batch)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Teacher.objects.filter(teacher_name="Сидоров С. С.").exists())

    def test_a_table_can_be_skipped(self):
        batch = self.start(
            csv_file("t.csv", TEACHERS), csv_file("x.csv", "Цвет;Размер\nкрасный;1\n")
        )
        data = self.form_for(batch)
        data["kind_1"] = "skip"
        self.login()
        self.client.post(self.preview_url(batch), data)
        # Первая отправка пересчитала план, вторая применяет его
        response = self.apply(batch)

        self.assertRedirects(response, reverse("import_home"), fetch_redirect_response=False)
        self.assertTrue(Teacher.objects.filter(teacher_name="Сидоров С. С.").exists())

    def test_apply_twice_is_refused(self):
        batch = self.start(csv_file("t.csv", TEACHERS))
        self.apply(batch)
        count = Teacher.objects.count()

        self.login()
        response = self.client.post(self.preview_url(batch), self.form_for(batch))

        self.assertEqual(response.status_code, 404)
        self.assertEqual(Teacher.objects.count(), count)

    def test_cancel_removes_the_preview(self):
        batch = self.start(csv_file("t.csv", TEACHERS))
        self.login()
        response = self.client.post(self.preview_url(batch), {"action": "cancel"})

        self.assertRedirects(response, reverse("import_home"), fetch_redirect_response=False)
        self.assertFalse(ImportBatch.objects.filter(pk=batch.pk).exists())

    def test_reloading_the_same_data_changes_nothing(self):
        self.apply(self.full_chain())
        records = ImportRecord.objects.count()
        second = self.full_chain()
        self.apply(second)
        second.refresh_from_db()

        self.assertEqual(second.summary["created"], 0)
        self.assertEqual(second.summary["updated"], 0)
        self.assertEqual(ImportRecord.objects.count(), records)

    def test_personal_columns_are_reported_and_never_stored(self):
        text = "ФИО;ИИН;Телефон\nСидоров С. С.;123456789012;+7 701 000\n"
        batch = self.start(csv_file("t.csv", text))
        self.login()
        page = self.client.get(self.preview_url(batch))

        self.assertContains(page, "Не загружаются как личные данные: ИИН, Телефон")
        self.apply(batch)

        self.assertTrue(Teacher.objects.filter(teacher_name="Сидоров С. С.").exists())
        self.assertFalse(
            Teacher.objects.filter(teacher_name__contains="123456789012").exists()
        )

    def test_only_up_to_the_row_limit(self):
        from schedule import csv_io

        rows = "\n".join(f"Учитель{n} Х. Х." for n in range(6))

        with mock.patch.object(csv_io, "MAX_ROWS", 3):
            batch = self.start(csv_file("t.csv", "ФИО\n" + rows + "\n"))
            self.login()
            page = self.client.get(self.preview_url(batch))

        self.assertContains(page, "больше 3 строк")


class NameTests(SmartBase):
    def pairs_file(self, teacher, group="А-01"):
        return csv_file("p.csv", f"Группа;Предмет;Преподаватель\n{group};Алгебра;{teacher}\n")

    def test_short_spelling_is_matched_to_the_existing_teacher(self):
        batch = self.start(self.pairs_file("иванов и.и."))
        self.apply(batch)

        pair = Pair.objects.get(pair_name="Алгебра")
        self.assertEqual(pair.teacher_id, self.teacher.pk)
        self.assertEqual(Teacher.objects.filter(teacher_name__icontains="иванов").count(), 1)

    def test_full_name_is_matched_to_a_short_one_in_the_base(self):
        batch = self.start(self.pairs_file("Иванов Иван Иванович"))
        self.apply(batch)

        self.assertEqual(Pair.objects.get(pair_name="Алгебра").teacher_id, self.teacher.pk)

    def test_two_different_full_names_are_not_merged(self):
        Teacher.objects.create(teacher_name="Орлов Иван Иванович")
        batch = self.start(csv_file("t.csv", "ФИО\nОрлов Игорь Иванович\n"))
        self.apply(batch)

        self.assertEqual(Teacher.objects.filter(teacher_name__startswith="Орлов").count(), 2)

    def test_group_spelling_is_matched_and_formatted(self):
        batch = self.start(self.pairs_file("Иванов И. И.", group="а 01"))
        self.apply(batch)

        self.assertTrue(
            PairGroup.objects.filter(
                pair__pair_name="Алгебра", group=self.group
            ).exists()
        )

        text = "Группа;Курс\nпо 107;1\n"
        self.apply(self.start(csv_file("g.csv", text)))
        self.assertTrue(Group.objects.filter(group_name="ПО-107").exists())

    def test_notes_tell_what_was_replaced(self):
        batch = self.start(self.pairs_file("иванов и.и."))
        self.login()
        page = self.client.get(self.preview_url(batch))

        self.assertContains(page, "записано как «Иванов И. И.»")


class MissingColumnsTests(SmartBase):
    def test_missing_optional_columns_keep_what_is_in_the_base(self):
        shift = Shift.objects.create(shift_id=2)
        tag = self.po_faculty
        group = Group.objects.create(
            group_name="ПО-107", group_course_id=1, shift=shift,
            group_curator=self.teacher, group_tag=tag,
        )
        teacher_tag = TeacherTag.objects.create(tag_name="Физики")
        self.teacher.teacher_tag = teacher_tag
        self.teacher.save()

        self.apply(self.start(
            csv_file("g.csv", "Группа;Курс\nПО-107;1\n"),
            csv_file("t.csv", "ФИО\nИванов И. И.\n"),
        ))

        group.refresh_from_db()
        self.teacher.refresh_from_db()
        self.assertEqual(group.shift_id, 2)
        self.assertEqual(group.group_curator_id, self.teacher.pk)
        self.assertEqual(group.group_tag_id, tag.pk)
        self.assertEqual(self.teacher.teacher_tag_id, teacher_tag.pk)

    def test_a_blank_cell_in_a_present_column_clears_the_value(self):
        tag = TeacherTag.objects.create(tag_name="Физики")
        self.teacher.teacher_tag = tag
        self.teacher.save()
        self.apply(self.start(csv_file("t.csv", "ФИО;Кафедра\nИванов И. И.;\n")))
        self.teacher.refresh_from_db()

        self.assertIsNone(self.teacher.teacher_tag_id)

    def test_strict_csv_import_is_unchanged(self):
        from schedule import csv_io

        report = csv_io.import_csv("teachers", "ФИО;Тег\nНовый Н. Н.;Кафедра\n".encode())

        self.assertTrue(report["saved"])
        self.assertEqual(Teacher.objects.get(teacher_name="Новый Н. Н.").teacher_tag.tag_name, "Кафедра")


class RecorderTests(SmartBase):
    def test_created_then_updated_stays_created(self):
        recorder = import_journal.Recorder()
        recorder.created("schedule.Group", 5)
        recorder.updated("schedule.Group", 5, {"a": 1}, {"a": 2})

        self.assertEqual(recorder.counts(), {"created": 1, "updated": 0})

    def test_updates_merge_keeping_the_first_before_and_the_last_after(self):
        recorder = import_journal.Recorder()
        recorder.updated("schedule.Group", 5, {"a": 1}, {"a": 2})
        recorder.updated("schedule.Group", 5, {"a": 2, "b": 7}, {"a": 3, "b": 8})
        [item] = recorder.items.values()

        self.assertEqual(item["before"], {"a": 1, "b": 7})
        self.assertEqual(item["after"], {"a": 3, "b": 8})

    def test_recording_is_off_outside_the_block(self):
        Teacher.objects.create(teacher_name="Вне Блока")

        with import_journal.recording() as recorder:
            teacher = Teacher.objects.create(teacher_name="В Блоке")
            teacher.teacher_name = "В Блоке 2"
            teacher.save()

        self.assertEqual(recorder.counts(), {"created": 1, "updated": 0})

    def test_update_of_an_old_row_is_recorded_with_old_values(self):
        with import_journal.recording() as recorder:
            self.teacher.teacher_name = "Иванов Иван Иванович"
            self.teacher.save()

        [item] = recorder.items.values()
        self.assertEqual(item["action"], "updated")
        self.assertEqual(item["before"], {"teacher_name": "Иванов И. И."})
        self.assertEqual(item["after"], {"teacher_name": "Иванов Иван Иванович"})

    def test_service_models_are_not_recorded(self):
        with import_journal.recording() as recorder:
            ActionLog.objects.create(actor_name="x", area="system", action="other", summary="s")

        self.assertEqual(recorder.items, {})


class RollbackTests(SmartBase):
    def applied(self):
        batch = self.full_chain()
        self.apply(batch)
        batch.refresh_from_db()

        return batch

    def url(self, batch):
        return reverse("import_rollback", kwargs={"batch_id": batch.pk})

    def test_page_shows_what_will_go(self):
        batch = self.applied()
        self.login()
        page = self.client.get(self.url(batch))

        self.assertContains(page, "Будет удалено")
        self.assertContains(page, "групп")
        self.assertContains(page, "ячеек расписания")

    def test_the_preview_of_a_rollback_changes_nothing(self):
        batch = self.applied()
        self.login()
        self.client.get(self.url(batch))

        self.assertTrue(Group.objects.filter(group_name="ПО-107").exists())
        batch.refresh_from_db()
        self.assertEqual(batch.status, IMPORT_APPLIED)

    def test_rollback_removes_what_the_load_added_and_the_marks_on_it(self):
        batch = self.applied()
        pair = Pair.objects.get(pair_name="Алгебра")
        Mark.objects.create(
            student=self.anna, pair=pair, lesson_date=date(2026, 11, 2),
            pair_number=1, kind=MARK_SCORE, score=90,
        )
        self.login()
        response = self.client.post(self.url(batch), {"confirm": "1"})

        self.assertRedirects(response, reverse("import_home"), fetch_redirect_response=False)
        self.assertFalse(Group.objects.filter(group_name="ПО-107").exists())
        self.assertFalse(Teacher.objects.filter(teacher_name="Сидоров С. С.").exists())
        self.assertFalse(TeacherTag.objects.filter(tag_name="Математики").exists())
        self.assertFalse(Pair.objects.filter(pair_name="Алгебра").exists())
        self.assertEqual(Mark.objects.filter(pair_id=pair.pk).count(), 0)
        # то, что было до загрузки, на месте
        self.assertTrue(Pair.objects.filter(pk=self.pair.pk).exists())
        self.assertEqual(Day.objects.filter(group=self.group).count(), 1)
        batch.refresh_from_db()
        self.assertEqual(batch.status, IMPORT_ROLLED_BACK)
        self.assertEqual(batch.rolled_back_by, "boss")
        self.assertIn("оценок дневника", batch.rollback_note)

    def test_it_needs_the_confirmation_box(self):
        batch = self.applied()
        self.login()
        self.client.post(self.url(batch), {})

        self.assertTrue(Group.objects.filter(group_name="ПО-107").exists())

    def test_updated_fields_are_restored(self):
        self.apply(self.start(csv_file("t.csv", "ФИО;Кафедра\nИванов И. И.;Физики\n")))
        batch = ImportBatch.objects.get()
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.teacher_tag.tag_name, "Физики")

        self.login()
        self.client.post(self.url(batch), {"confirm": "1"})
        self.teacher.refresh_from_db()

        self.assertIsNone(self.teacher.teacher_tag_id)
        self.assertFalse(TeacherTag.objects.filter(tag_name="Физики").exists())

    def test_a_field_changed_by_hand_afterwards_is_kept(self):
        self.apply(self.start(csv_file("t.csv", "ФИО;Кафедра\nИванов И. И.;Физики\n")))
        batch = ImportBatch.objects.get()
        mine = TeacherTag.objects.create(tag_name="Моя")
        Teacher.objects.filter(pk=self.teacher.pk).update(teacher_tag=mine)

        result = smart_import.rollback_batch(batch, self.admin)

        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.teacher_tag_id, mine.pk)
        self.assertEqual(result["kept"], 1)

    def test_only_the_last_load_can_be_rolled_back(self):
        first = self.applied()
        self.apply(self.start(csv_file("t.csv", "ФИО\nВторой В. В.\n")))
        self.login()
        page = self.client.get(self.url(first))

        self.assertContains(page, "сначала откатите более позднюю")
        self.client.post(self.url(first), {"confirm": "1"})
        self.assertTrue(Group.objects.filter(group_name="ПО-107").exists())

    def test_journal_offers_rollback_only_for_the_last_one(self):
        first = self.applied()
        second = ImportBatch.objects.get(pk=self.start(csv_file("t.csv", "ФИО\nВторой В. В.\n")).pk)
        self.apply(second)
        rows = {row["batch"].pk: row for row in smart_import.journal_rows()}

        self.assertFalse(rows[first.pk]["can_rollback"])
        self.assertTrue(rows[second.pk]["can_rollback"])

    def test_things_that_others_use_stop_the_rollback_and_nothing_is_lost(self):
        batch = self.applied()
        teacher = Teacher.objects.get(teacher_name="Сидоров С. С.")
        Pair.objects.create(
            faculty=self.faculty, course=self.group.group_course,
            teacher=teacher, pair_name="Своя пара",
        )

        with self.assertRaises(import_journal.RollbackError):
            smart_import.rollback_batch(batch, self.admin)

        self.assertTrue(Group.objects.filter(group_name="ПО-107").exists())
        self.assertTrue(Pair.objects.filter(pair_name="Алгебра").exists())
        batch.refresh_from_db()
        self.assertEqual(batch.status, IMPORT_APPLIED)

        self.login()
        page = self.client.get(self.url(batch))
        self.assertContains(page, "Откатить нельзя")

    def test_a_second_rollback_is_refused(self):
        batch = self.applied()
        smart_import.rollback_batch(batch, self.admin)

        with self.assertRaises(import_journal.RollbackError):
            smart_import.rollback_batch(batch, self.admin)

    def test_rollback_is_logged(self):
        batch = self.applied()
        self.login()
        self.client.post(self.url(batch), {"confirm": "1"})

        self.assertTrue(
            ActionLog.objects.filter(summary__contains=f"Откат загрузки данных №{batch.pk}")
            .exists()
        )

    def test_journal_page_lists_the_load_with_a_rollback_link(self):
        batch = self.applied()
        self.login()
        page = self.client.get(reverse("import_home"))

        self.assertContains(page, "Загружено")
        self.assertContains(page, self.url(batch))
