/*
 * Предприятия практики (раунд 77).
 *
 * 1. В таблице практики: когда в поле «Предприятие» выбрано или набрано
 *    название из справочника, пустые поля «Адрес», «Руководитель» и
 *    «Должность» этой строки заполняются данными справочника. Заполненные
 *    поля не трогаются. Без JavaScript то же самое делает сервер.
 * 2. Подтверждение удаления (кнопка с data-confirm).
 */
(function () {
    "use strict";

    document.addEventListener("submit", function (event) {
        var button = event.submitter;
        var text = button && button.getAttribute("data-confirm");

        if (text && !window.confirm(text)) {
            event.preventDefault();
        }
    });

    var list = document.getElementById("practice-companies");

    if (!list) {
        return;
    }

    function find(name) {
        var wanted = name.trim().toLowerCase();
        var options = list.querySelectorAll("option");

        for (var index = 0; index < options.length; index += 1) {
            if (options[index].value.toLowerCase() === wanted) {
                return options[index];
            }
        }

        return null;
    }

    function fill(row, prefix, value) {
        var field = row.querySelector('[name^="' + prefix + '_"]');

        if (field && !field.value && value) {
            field.value = value;
        }
    }

    Array.prototype.forEach.call(
        document.querySelectorAll("input[data-company]"),
        function (input) {
            input.addEventListener("change", function () {
                var option = find(input.value);
                var row = input.closest("fieldset");

                if (!option || !row) {
                    return;
                }

                input.value = option.value;
                fill(row, "address", option.getAttribute("data-address"));
                fill(row, "boss_post", option.getAttribute("data-post"));
                fill(row, "boss", option.getAttribute("data-boss"));
            });
        }
    );
})();
