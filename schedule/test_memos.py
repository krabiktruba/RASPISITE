"""Записки в субботней карточке (раунд 60)."""

from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from . import memos
from .models import (
    MEMO_ALL,
    MEMO_GROUPS,
    MEMO_STUDENTS,
    ROLE_STUDENT,
    ActionLog,
    Day,
    Group,
    Memo,
    Notification,
    Profile,
    Weekday,
)
from .palette import fix_color
from .tests import (
    MONDAY,
    PASSWORD,
    BaseTestCase,
    fake_today,
    make_pair,
    make_teacher,
)

User = get_user_model()

SATURDAY = date(2026, 10, 24)
NEXT_MONDAY = date(2026, 10, 26)


class MemoBase(BaseTestCase):
    def setUp(self):
        today = fake_today(MONDAY)
        today.start()
        self.addCleanup(today.stop)

        self.other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        self.teacher_user = User.objects.get(profile__teacher=self.teacher)
        self.petrov = make_teacher("Петров П. П.", "petrov@gmail.com")
        self.petrov_user = User.objects.get(profile__teacher=self.petrov)
        make_pair(self.other, self.petrov, "Химия")

        self.anna = self.student("anna", "Яблокова", "Анна", self.group)
        self.boris = self.student("boris", "Борисов", "Борис", self.group)
        self.vera = self.student("vera", "Ветрова", "Вера", self.other)

    def student(self, username, last, first, group):
        user = User.objects.create_user(
            username, password=PASSWORD, last_name=last, first_name=first
        )
        Profile.objects.create(user=user, role=ROLE_STUDENT, group=group)

        return user

    def memo(self, author=None, scope=MEMO_GROUPS, groups=(), students=(),
             week=MONDAY, text="Принести паспорт", **extra):
        item = Memo.objects.create(
            author=author or self.admin, week_start=week, text=text,
            scope=scope, **extra,
        )
        item.groups.set(groups)
        item.students.set(students)

        return item

    def texts(self, user, group=None, week=MONDAY):
        group = group or self.group
        found = memos.visible_memos(user, [group], week)[group.pk]

        return [item["memo"].text for item in found]

    def messages(self, response, level=None):
        return [
            str(message) for message in get_messages(response.wsgi_request)
            if level is None or message.level == level
        ]


class HelperTests(MemoBase):
    def test_monday_and_saturday(self):
        self.assertEqual(memos.monday_of(date(2026, 10, 22)), MONDAY)
        self.assertEqual(memos.monday_of(MONDAY), MONDAY)
        self.assertEqual(memos.monday_of(date(2026, 10, 25)), MONDAY)
        self.assertEqual(memos.saturday_of(MONDAY), SATURDAY)

    def test_who_can_write(self):
        for user in (self.admin, self.teacher_user):
            self.assertTrue(memos.can_write(user))

        self.assertFalse(memos.can_write(self.anna))

    def test_who_can_edit(self):
        mine = self.memo(author=self.teacher_user)

        self.assertTrue(memos.can_edit(self.teacher_user, mine))
        self.assertTrue(memos.can_edit(self.admin, mine))
        self.assertFalse(memos.can_edit(self.petrov_user, mine))
        self.assertFalse(memos.can_edit(self.anna, mine))

    def test_writable_groups(self):
        self.assertEqual(
            [g.group_name for g in memos.writable_groups(self.admin)],
            ["А-01", "Б-02"],
        )
        self.assertEqual(
            [g.group_name for g in memos.writable_groups(self.teacher_user)],
            ["А-01"],
        )
        self.assertEqual(list(memos.writable_groups(self.anna)), [])

    def test_writable_students_are_students_of_those_groups(self):
        names = [
            u.username for u in memos.writable_students([self.group])
        ]

        self.assertEqual(names, ["boris", "anna"])


class VisibilityTests(MemoBase):
    def test_everyone_sees_a_general_memo(self):
        self.memo(scope=MEMO_ALL)

        for user in (self.admin, self.teacher_user, self.anna, self.vera):
            self.assertEqual(self.texts(user), ["Принести паспорт"])
            self.assertEqual(
                self.texts(user, self.other), ["Принести паспорт"]
            )

    def test_group_memo_goes_to_that_group_only(self):
        self.memo(groups=[self.group])

        self.assertEqual(len(self.texts(self.anna)), 1)
        self.assertEqual(self.texts(self.vera, self.other), [])
        self.assertEqual(self.texts(self.admin, self.other), [])
        # Студент чужой группы не видит записку и на странице её группы
        self.assertEqual(self.texts(self.vera, self.group), [])

    def test_teacher_sees_group_memos_of_his_group(self):
        self.memo(groups=[self.group], author=self.petrov_user)

        self.assertEqual(len(self.texts(self.teacher_user)), 1)

    def test_personal_memo_is_for_the_student_the_author_and_admin(self):
        self.memo(
            scope=MEMO_STUDENTS, students=[self.anna],
            author=self.teacher_user,
        )

        self.assertEqual(len(self.texts(self.anna)), 1)
        self.assertEqual(self.texts(self.boris), [])
        self.assertEqual(len(self.texts(self.teacher_user)), 1)
        self.assertEqual(len(self.texts(self.admin)), 1)
        self.assertEqual(self.texts(self.petrov_user), [])

    def test_curator_does_not_see_personal_memos(self):
        Group.objects.filter(pk=self.group.pk).update(
            group_curator=self.petrov
        )
        self.memo(scope=MEMO_STUDENTS, students=[self.anna])

        self.assertEqual(self.texts(self.petrov_user), [])

    def test_personal_memo_only_in_the_students_own_group_card(self):
        self.memo(scope=MEMO_STUDENTS, students=[self.anna])

        self.assertEqual(self.texts(self.admin, self.other), [])
        self.assertEqual(self.texts(self.anna, self.other), [])

    def test_memos_belong_to_their_week(self):
        self.memo(scope=MEMO_ALL, week=NEXT_MONDAY)

        self.assertEqual(self.texts(self.admin), [])
        self.assertEqual(len(self.texts(self.admin, week=NEXT_MONDAY)), 1)

    def test_important_first_then_newest(self):
        old = self.memo(scope=MEMO_ALL, text="старая")
        self.memo(scope=MEMO_ALL, text="важная", important=True)
        new = self.memo(scope=MEMO_ALL, text="новая")
        Memo.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=2)
        )
        Memo.objects.filter(pk=new.pk).update(created_at=timezone.now())

        self.assertEqual(
            self.texts(self.admin), ["важная", "новая", "старая"]
        )

    def test_labels_and_targets(self):
        self.memo(scope=MEMO_ALL, text="a")
        self.memo(groups=[self.group, self.other], text="b")
        self.memo(scope=MEMO_STUDENTS, students=[self.anna], text="c")

        found = {
            item["memo"].text: item
            for item in memos.visible_memos(
                self.admin, [self.group], MONDAY
            )[self.group.pk]
        }

        self.assertEqual(found["a"]["label"], "общ")
        self.assertEqual(found["a"]["target"], "все группы")
        self.assertEqual(found["b"]["label"], "группа")
        self.assertEqual(found["b"]["target"], "А-01, Б-02")
        self.assertEqual(found["c"]["label"], "лс")
        self.assertEqual(found["c"]["target"], "Яблокова Анна")

    def test_long_target_list_is_shortened(self):
        groups = [
            Group.objects.create(
                group_tag=self.faculty,
                group_name=f"В-{index}", group_course=self.course,
                shift=self.shift,
            )
            for index in range(5)
        ]
        self.memo(groups=groups, text="длинная")

        found = memos.visible_memos(
            self.admin, [groups[0]], MONDAY
        )[groups[0].pk]

        self.assertEqual(found[0]["target"], "В-0, В-1, В-2 и ещё 2")

    def test_author_and_edit_flags(self):
        self.memo(scope=MEMO_ALL, author=self.teacher_user)

        for user, expected in (
            (self.admin, True), (self.teacher_user, True),
            (self.petrov_user, False), (self.anna, False),
        ):
            item = memos.visible_memos(user, [self.group], MONDAY)[
                self.group.pk
            ][0]

            self.assertEqual(item["can_edit"], expected, user.username)

        self.assertEqual(item["author"], memos.person_name(self.teacher_user))

    def test_deleted_author_is_a_dash(self):
        self.memo(scope=MEMO_ALL, author=self.teacher_user)
        self.teacher_user.delete()

        item = memos.visible_memos(self.admin, [self.group], MONDAY)[
            self.group.pk
        ][0]

        self.assertEqual(item["author"], "—")

    def test_color_and_text_flags_are_passed_on(self):
        self.memo(scope=MEMO_ALL, color="#336699", bold=True)

        item = memos.visible_memos(self.admin, [self.group], MONDAY)[
            self.group.pk
        ][0]

        self.assertEqual(item["style"], "color: #336699;")

    def test_query_count_does_not_grow_with_groups(self):
        groups = [self.group, self.other]

        for index in range(4):
            groups.append(Group.objects.create(
                group_tag=self.faculty,
                group_name=f"В-{index}", group_course=self.course,
                shift=self.shift,
            ))

        self.memo(groups=groups, text="для всех")
        self.memo(scope=MEMO_STUDENTS, students=[self.anna, self.vera])

        # Прогрев: профиль самого пользователя кэшируется на его объекте
        memos.visible_memos(self.admin, groups[:1], MONDAY)

        with CaptureQueriesContext(connection) as one:
            memos.visible_memos(self.admin, groups[:1], MONDAY)

        with CaptureQueriesContext(connection) as many:
            memos.visible_memos(self.admin, groups, MONDAY)

        self.assertEqual(len(one), len(many))


class PageTests(MemoBase):
    def week(self, user, group=None, **extra):
        self.client.force_login(user)

        return self.client.get(
            reverse("group_schedule", args=[(group or self.group).pk]),
            {"date": MONDAY.isoformat(), **extra},
        )

    def add_saturday(self):
        Day.objects.create(
            group=self.group, pair=make_pair(self.group, self.teacher, "Л"),
            pair_number=2, week=0, weekday=Weekday.objects.get(pk=6),
        )

    def test_free_saturday_shows_notes_under_the_day_off(self):
        self.memo(scope=MEMO_ALL, text="Всем привет")

        response = self.week(self.admin)
        day = response.context["schedule_days"][5]

        self.assertTrue(day["is_saturday"])
        self.assertEqual(len(day["memos"]), 1)
        self.assertContains(response, "Всем привет")
        self.assertContains(response, 'class="day-free"')
        self.assertNotContains(response, "data-pager-go")

    def test_working_saturday_pages_to_the_right(self):
        self.add_saturday()
        self.memo(scope=MEMO_ALL, text="Всем привет")

        response = self.week(self.admin)

        self.assertContains(response, 'class="sat-pager"')
        self.assertContains(response, 'data-pager-go="1"')
        self.assertContains(response, "Записки (1)")
        self.assertContains(response, "Всем привет")

    def test_only_saturday_gets_notes(self):
        days = self.week(self.admin).context["schedule_days"]

        self.assertFalse(any(day.get("is_saturday") for day in days[:5]))

    def test_admin_and_teacher_get_the_add_button(self):
        link = (
            f'{reverse("memo_new")}?week={MONDAY.isoformat()}'
            f'&amp;group={self.group.pk}'
        )

        for user in (self.admin, self.teacher_user):
            self.assertContains(self.week(user), link)

    def test_student_has_no_buttons_and_sees_only_his_memos(self):
        self.memo(groups=[self.group], text="Для А-01")
        self.memo(groups=[self.other], text="Для Б-02")

        response = self.week(self.anna)

        self.assertContains(response, "Для А-01")
        self.assertNotContains(response, "Для Б-02")
        self.assertNotContains(response, "+ Записка")
        self.assertNotContains(response, "/edit/")
        self.assertNotContains(response, "/delete/")

    def test_edit_and_delete_links_for_the_author_only(self):
        mine = self.memo(
            scope=MEMO_ALL, author=self.teacher_user, text="моя"
        )

        edit = reverse("memo_edit", args=[mine.pk])

        self.assertContains(self.week(self.teacher_user), edit)
        self.assertContains(self.week(self.admin), edit)
        self.assertNotContains(self.week(self.petrov_user), edit)

    def test_style_flags_in_markup(self):
        self.memo(scope=MEMO_ALL, bold=True, italic=True, color="#336699",
                  important=True)

        response = self.week(self.admin)

        self.assertContains(response, "memo-text is-bold is-italic")
        self.assertContains(response, 'style="color: #336699;"')
        self.assertContains(response, "memo is-important")
        self.assertContains(response, "важно")

    def test_text_is_escaped(self):
        self.memo(scope=MEMO_ALL, text="<script>alert(1)</script>")

        response = self.week(self.admin)

        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "&lt;script&gt;")

    def test_daily_page_shows_notes_read_only(self):
        memo = self.memo(groups=[self.group], text="Для А-01")
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("groups"), {"date": SATURDAY.isoformat()}
        )

        self.assertContains(response, "Для А-01")
        self.assertNotContains(response, "+ Записка")
        self.assertNotContains(
            response, reverse("memo_edit", args=[memo.pk])
        )

    def test_daily_page_on_a_weekday_has_no_notes(self):
        self.memo(scope=MEMO_ALL, text="Уникальная записка")
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("groups"), {"date": MONDAY.isoformat()}
        )

        self.assertNotContains(response, "Уникальная записка")


class FormAccessTests(MemoBase):
    def test_student_and_anonymous_are_refused(self):
        self.client.force_login(self.anna)

        self.assertEqual(
            self.client.get(reverse("memo_new")).status_code, 403
        )

        self.client.logout()
        response = self.client.get(reverse("memo_new"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_admin_sees_all_groups_teacher_only_his(self):
        self.client.force_login(self.admin)
        admin_groups = self.client.get(reverse("memo_new")).context["groups"]
        self.client.force_login(self.teacher_user)
        teacher_page = self.client.get(reverse("memo_new"))

        self.assertEqual(len(admin_groups), 2)
        self.assertEqual(
            [g.group_name for g in teacher_page.context["groups"]], ["А-01"]
        )
        self.assertEqual(
            [s["name"] for s in teacher_page.context["students"]],
            ["Борисов Борис", "Яблокова Анна"],
        )

    def test_form_is_prefilled_from_the_link(self):
        self.client.force_login(self.admin)

        response = self.client.get(reverse("memo_new"), {
            "week": NEXT_MONDAY.isoformat(), "group": self.other.pk,
        })

        values = response.context["values"]

        self.assertEqual(values["week"], NEXT_MONDAY.isoformat())
        self.assertEqual(values["groups"], {self.other.pk})
        self.assertContains(response, 'name="use_color"')

    def test_teacher_form_has_no_color(self):
        self.client.force_login(self.teacher_user)

        response = self.client.get(reverse("memo_new"))

        self.assertNotContains(response, 'name="use_color"')
        self.assertContains(response, "Все мои группы")

    def test_unknown_memo_is_404(self):
        self.client.force_login(self.admin)

        self.assertEqual(
            self.client.get(reverse("memo_edit", args=[999])).status_code, 404
        )

    def test_foreign_teacher_cannot_open_the_edit_form(self):
        mine = self.memo(author=self.teacher_user, groups=[self.group])
        self.client.force_login(self.petrov_user)

        self.assertEqual(
            self.client.get(reverse("memo_edit", args=[mine.pk])).status_code,
            403,
        )


class PostMixin:
    def post(self, user=None, **extra):
        self.client.force_login(user or self.admin)
        data = {
            "week": MONDAY.isoformat(), "scope": MEMO_GROUPS,
            "groups": [self.group.pk], "text": "Принести паспорт",
            "back": self.group.pk,
        }
        data.update(extra)

        return self.client.post(reverse("memo_new"), data)


class CreateTests(PostMixin, MemoBase):
    def test_group_memo_is_created(self):
        response = self.post()

        memo = Memo.objects.get()
        self.assertEqual(memo.author, self.admin)
        self.assertEqual(memo.scope, MEMO_GROUPS)
        self.assertEqual(list(memo.groups.all()), [self.group])
        self.assertEqual(memo.week_start, MONDAY)
        self.assertRedirects(
            response,
            f'{reverse("group_schedule", args=[self.group.pk])}'
            f'?date={SATURDAY.isoformat()}',
            fetch_redirect_response=False,
        )
        self.assertIn("Записка сохранена", self.messages(response)[0])

    def test_any_date_of_the_week_is_turned_into_monday(self):
        self.post(week="2026-10-22")

        self.assertEqual(Memo.objects.get().week_start, MONDAY)

    def test_next_week_is_fine_and_goes_to_that_saturday(self):
        response = self.post(week=NEXT_MONDAY.isoformat())

        self.assertEqual(Memo.objects.get().week_start, NEXT_MONDAY)
        self.assertIn("2026-10-31", response.url)

    def test_without_back_it_returns_to_the_daily_page(self):
        response = self.post(back="")

        self.assertTrue(response.url.startswith(reverse("groups")))

    def test_general_memo_by_admin(self):
        self.post(scope=MEMO_ALL, groups=[self.group.pk])

        memo = Memo.objects.get()
        self.assertEqual(memo.scope, MEMO_ALL)
        self.assertEqual(memo.groups.count(), 0)

    def test_personal_memo(self):
        self.post(scope=MEMO_STUDENTS, students=[self.anna.pk, self.vera.pk],
                  groups=[self.group.pk])

        memo = Memo.objects.get()
        self.assertEqual(memo.scope, MEMO_STUDENTS)
        self.assertEqual(memo.groups.count(), 0)
        self.assertEqual(
            set(memo.students.all()), {self.anna, self.vera}
        )

    def test_whitespace_is_collapsed(self):
        self.post(text="  привет   всем \n тест ")

        self.assertEqual(Memo.objects.get().text, "привет всем тест")

    def test_flags(self):
        self.post(bold="1", italic="1", important="1")

        memo = Memo.objects.get()
        self.assertTrue(memo.bold and memo.italic and memo.important)

    def test_errors_keep_the_form_and_save_nothing(self):
        cases = {
            "Напишите текст": {"text": "   "},
            "слишком длинный": {"text": "я" * 501},
            "прошедшую неделю": {"week": "2026-10-12"},
            "не дальше чем": {"week": "2028-01-03"},
            "Укажите неделю": {"week": "не дата"},
            "Выберите, кому": {"scope": "boom"},
            "хотя бы одну группу": {"groups": []},
            "хотя бы одного студента": {"scope": MEMO_STUDENTS,
                                        "students": []},
        }

        for fragment, extra in cases.items():
            with self.subTest(fragment=fragment):
                response = self.post(**extra)

                self.assertEqual(response.status_code, 200)
                self.assertIn(fragment, " ".join(response.context["errors"]))

        self.assertFalse(Memo.objects.exists())

    def test_limit_values_are_accepted(self):
        far = memos.monday_of(MONDAY) + timedelta(weeks=memos.WEEKS_AHEAD_MAX)

        self.post(text="я" * 500, week=far.isoformat())

        self.assertEqual(Memo.objects.count(), 1)

    def test_admin_color_gets_a_fixed_brightness(self):
        self.post(use_color="1", color="#ff0000")

        self.assertEqual(Memo.objects.get().color, fix_color("#ff0000"))

    def test_color_is_off_unless_the_box_is_ticked(self):
        self.post(color="#ff0000")

        self.assertEqual(Memo.objects.get().color, "")

    def test_bad_color_is_an_error(self):
        response = self.post(use_color="1", color="красный")

        self.assertIn("#RRGGBB", " ".join(response.context["errors"]))
        self.assertFalse(Memo.objects.exists())

    def test_teacher_cannot_set_a_color(self):
        self.post(user=self.teacher_user, use_color="1", color="#ff0000")

        self.assertEqual(Memo.objects.get().color, "")

    def test_creation_is_logged(self):
        self.post()

        row = ActionLog.objects.get(object_type="Memo")
        self.assertEqual(row.area, "changes")


class TeacherLimitsTests(PostMixin, MemoBase):
    """Те же проверки, но от преподавателя, и его границы."""

    def test_teacher_cannot_address_a_foreign_group(self):
        response = self.post(
            user=self.teacher_user, groups=[self.other.pk]
        )

        self.assertFalse(Memo.objects.exists())
        self.assertIn("хотя бы одну группу",
                      " ".join(response.context["errors"]))

    def test_foreign_groups_are_dropped_from_a_mixed_choice(self):
        self.post(
            user=self.teacher_user,
            groups=[self.group.pk, self.other.pk],
        )

        self.assertEqual(
            list(Memo.objects.get().groups.all()), [self.group]
        )

    def test_teacher_all_means_all_his_groups(self):
        self.post(user=self.teacher_user, scope=MEMO_ALL, groups=[])

        memo = Memo.objects.get()
        self.assertEqual(memo.scope, MEMO_GROUPS)
        self.assertEqual(list(memo.groups.all()), [self.group])

    def test_teacher_can_write_to_his_student_but_not_a_foreign_one(self):
        self.post(user=self.teacher_user, scope=MEMO_STUDENTS,
                  students=[self.anna.pk, self.vera.pk])

        self.assertEqual(
            list(Memo.objects.get().students.all()), [self.anna]
        )

    def test_teacher_cannot_write_only_to_a_foreign_student(self):
        response = self.post(user=self.teacher_user, scope=MEMO_STUDENTS,
                             students=[self.vera.pk])

        self.assertFalse(Memo.objects.exists())
        self.assertIn("хотя бы одного студента",
                      " ".join(response.context["errors"]))

    def test_student_cannot_post(self):
        response = self.post(user=self.anna)

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Memo.objects.exists())


class EditDeleteTests(MemoBase):
    def post_edit(self, user, memo, **extra):
        self.client.force_login(user)
        data = {
            "week": memo.week_start.isoformat(), "scope": MEMO_GROUPS,
            "groups": [self.group.pk], "text": "Новый текст",
            "back": self.group.pk,
        }
        data.update(extra)

        return self.client.post(reverse("memo_edit", args=[memo.pk]), data)

    def test_author_edits(self):
        memo = self.memo(author=self.teacher_user, groups=[self.group])

        self.post_edit(self.teacher_user, memo)

        memo.refresh_from_db()
        self.assertEqual(memo.text, "Новый текст")
        self.assertEqual(memo.author, self.teacher_user)

    def test_admin_edits_a_teachers_memo_and_author_stays(self):
        memo = self.memo(author=self.teacher_user, groups=[self.group])

        self.post_edit(self.admin, memo)

        memo.refresh_from_db()
        self.assertEqual(memo.text, "Новый текст")
        self.assertEqual(memo.author, self.teacher_user)

    def test_foreign_teacher_cannot_edit(self):
        memo = self.memo(author=self.teacher_user, groups=[self.group])

        response = self.post_edit(self.petrov_user, memo)

        self.assertEqual(response.status_code, 403)
        memo.refresh_from_db()
        self.assertEqual(memo.text, "Принести паспорт")

    def test_edit_form_shows_the_current_values(self):
        memo = self.memo(
            author=self.teacher_user, groups=[self.group], bold=True,
            text="Текст",
        )
        self.client.force_login(self.teacher_user)

        response = self.client.get(reverse("memo_edit", args=[memo.pk]))
        values = response.context["values"]

        self.assertEqual(values["text"], "Текст")
        self.assertEqual(values["groups"], {self.group.pk})
        self.assertTrue(values["bold"])

    def test_past_week_memo_can_be_edited_if_the_week_stays(self):
        memo = self.memo(
            author=self.teacher_user, groups=[self.group],
            week=MONDAY - timedelta(days=7),
        )

        response = self.post_edit(self.teacher_user, memo)

        self.assertEqual(response.status_code, 302)
        memo.refresh_from_db()
        self.assertEqual(memo.text, "Новый текст")

    def test_past_memo_cannot_be_moved_to_another_past_week(self):
        memo = self.memo(
            author=self.teacher_user, groups=[self.group],
            week=MONDAY - timedelta(days=7),
        )

        response = self.post_edit(
            self.teacher_user, memo,
            week=(MONDAY - timedelta(days=14)).isoformat(),
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("прошедшую неделю",
                      " ".join(response.context["errors"]))

    def test_groups_can_be_changed(self):
        memo = self.memo(groups=[self.group])

        self.post_edit(self.admin, memo, groups=[self.other.pk])

        self.assertEqual(list(memo.groups.all()), [self.other])

    def delete(self, user, memo, **extra):
        self.client.force_login(user)

        return self.client.post(
            reverse("memo_delete", args=[memo.pk]), extra
        )

    def test_author_deletes_and_goes_back(self):
        memo = self.memo(author=self.teacher_user, groups=[self.group])

        response = self.delete(self.teacher_user, memo, back=self.group.pk)

        self.assertFalse(Memo.objects.exists())
        self.assertIn(
            reverse("group_schedule", args=[self.group.pk]), response.url
        )
        self.assertIn("2026-10-24", response.url)
        self.assertEqual(self.messages(response)[0], "Записка удалена.")

    def test_admin_deletes_any(self):
        memo = self.memo(author=self.teacher_user, groups=[self.group])

        self.delete(self.admin, memo)

        self.assertFalse(Memo.objects.exists())

    def test_foreign_teacher_and_student_cannot_delete(self):
        memo = self.memo(author=self.teacher_user, groups=[self.group])

        self.assertEqual(self.delete(self.petrov_user, memo).status_code, 403)
        self.assertEqual(self.delete(self.anna, memo).status_code, 403)
        self.assertTrue(Memo.objects.exists())

    def test_get_does_not_delete(self):
        memo = self.memo(groups=[self.group])
        self.client.force_login(self.admin)

        response = self.client.get(reverse("memo_delete", args=[memo.pk]))

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Memo.objects.exists())

    def test_deleting_the_author_keeps_the_memo(self):
        memo = self.memo(author=self.teacher_user, groups=[self.group])

        self.teacher_user.delete()

        memo.refresh_from_db()
        self.assertIsNone(memo.author)


class NotificationTests(MemoBase):
    def post(self, **extra):
        self.client.force_login(self.admin)
        data = {
            "week": MONDAY.isoformat(), "scope": MEMO_GROUPS,
            "groups": [self.group.pk], "text": "Принести паспорт",
        }
        data.update(extra)

        return self.client.post(reverse("memo_new"), data)

    def count(self, user):
        return Notification.objects.filter(user=user, kind="note").count()

    def test_plain_memo_sends_nothing(self):
        self.post()

        self.assertEqual(Notification.objects.count(), 0)

    def test_important_memo_notifies_only_the_addressees(self):
        self.post(important="1")

        self.assertEqual(self.count(self.anna), 1)
        self.assertEqual(self.count(self.boris), 1)
        self.assertEqual(self.count(self.vera), 0)
        self.assertEqual(self.count(self.admin), 0)

        note = Notification.objects.get(user=self.anna)
        self.assertEqual(note.title, "Важная записка")
        self.assertEqual(note.text, "Принести паспорт")
        self.assertEqual(note.on_date, SATURDAY)
        self.assertIn(
            reverse("group_schedule", args=[self.group.pk]), note.url
        )
        self.assertIn("2026-10-24", note.url)

    def test_general_important_memo_goes_to_every_student(self):
        self.post(scope=MEMO_ALL, important="1")

        for student in (self.anna, self.boris, self.vera):
            self.assertEqual(self.count(student), 1)

        self.assertIn(
            reverse("group_schedule", args=[self.other.pk]),
            Notification.objects.get(user=self.vera).url,
        )

    def test_personal_important_memo_goes_to_the_named_student(self):
        self.post(scope=MEMO_STUDENTS, students=[self.anna.pk],
                  important="1")

        self.assertEqual(self.count(self.anna), 1)
        self.assertEqual(self.count(self.boris), 0)

    def test_author_does_not_notify_himself(self):
        self.client.force_login(self.teacher_user)
        self.client.post(reverse("memo_new"), {
            "week": MONDAY.isoformat(), "scope": MEMO_GROUPS,
            "groups": [self.group.pk], "text": "x", "important": "1",
        })

        self.assertEqual(self.count(self.teacher_user), 0)
        self.assertEqual(self.count(self.anna), 1)

    def test_making_a_memo_important_later_notifies_once(self):
        self.post()
        memo = Memo.objects.get()
        self.client.post(reverse("memo_edit", args=[memo.pk]), {
            "week": MONDAY.isoformat(), "scope": MEMO_GROUPS,
            "groups": [self.group.pk], "text": "Принести паспорт",
            "important": "1",
        })
        self.client.post(reverse("memo_edit", args=[memo.pk]), {
            "week": MONDAY.isoformat(), "scope": MEMO_GROUPS,
            "groups": [self.group.pk], "text": "Принести два паспорта",
            "important": "1",
        })

        self.assertEqual(self.count(self.anna), 1)

    def test_inactive_students_are_skipped(self):
        self.boris.is_active = False
        self.boris.save()

        self.post(important="1")

        self.assertEqual(self.count(self.boris), 0)
        self.assertEqual(self.count(self.anna), 1)

    def test_helper_returns_the_number_sent(self):
        memo = self.memo(groups=[self.group], important=True)

        self.assertEqual(memos.notify_memo(memo), 2)
        self.assertEqual(
            memos.notify_memo(self.memo(groups=[self.group])), 0
        )
