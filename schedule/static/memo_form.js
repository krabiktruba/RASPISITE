/*
 * Форма записки (раунд 60): показывает только нужный список адресатов и
 * даёт быстрый выбор групп («Все», «Снять», «N курс»).
 * Без JavaScript видны оба списка, лишний сервер просто игнорирует.
 */
(function () {
    "use strict";

    function init(form) {
        var radios = form.querySelectorAll("[data-memo-scope]");
        var groups = form.querySelector("[data-memo-groups]");
        var students = form.querySelector("[data-memo-students]");

        function apply() {
            var scope = "groups";

            Array.prototype.forEach.call(radios, function (radio) {
                if (radio.checked) {
                    scope = radio.value;
                }
            });

            if (groups) {
                groups.hidden = scope !== "groups";
            }

            if (students) {
                students.hidden = scope !== "students";
            }
        }

        Array.prototype.forEach.call(radios, function (radio) {
            radio.addEventListener("change", apply);
        });

        form.addEventListener("click", function (event) {
            var button = event.target && event.target.closest
                ? event.target.closest("[data-memo-pick]")
                : null;

            if (!button || !groups) {
                return;
            }

            var mode = button.getAttribute("data-memo-pick");
            var course = button.getAttribute("data-course");

            Array.prototype.forEach.call(
                groups.querySelectorAll("input[name='groups']"),
                function (box) {
                    if (mode === "all") {
                        box.checked = true;
                    } else if (mode === "none") {
                        box.checked = false;
                    } else if (box.getAttribute("data-course") === course) {
                        box.checked = true;
                    }
                }
            );
        });

        apply();
    }

    document.addEventListener("DOMContentLoaded", function () {
        Array.prototype.forEach.call(
            document.querySelectorAll("[data-memo-form]"), init
        );
    });
}());
