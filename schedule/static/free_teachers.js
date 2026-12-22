/*
 * «Кто свободен сейчас» в форме замены преподавателя (раунд 55).
 *
 * Список не грузится вместе со страницей: он запрашивается по кнопке
 * (GET group_free_teachers), пока идёт запрос, рядом крутятся точки.
 * Свободные показываются плашками: клик по плашке выбирает преподавателя
 * в списке. Занятые перечислены ниже вместе с группой, где они заняты,
 * а в самом списке к их именам дописывается «— занят».
 *
 * Без скрипта форма работает как раньше: преподавателя выбирают из списка.
 */
(function () {
    "use strict";

    function clear(node) {
        while (node.firstChild) {
            node.removeChild(node.firstChild);
        }
    }

    function el(tag, className, text) {
        var node = document.createElement(tag);

        if (className) {
            node.className = className;
        }

        if (text !== undefined) {
            node.textContent = text;
        }

        return node;
    }

    function dots() {
        var box = el("span", "free-loading");
        box.setAttribute("role", "status");
        box.setAttribute("aria-label", T("Загрузка"));
        box.appendChild(el("i"));
        box.appendChild(el("i"));
        box.appendChild(el("i"));
        return box;
    }

    function showMessage(result, text, isError) {
        clear(result);
        result.appendChild(
            el("p", isError ? "free-note is-error" : "free-note", text)
        );
        result.hidden = false;
    }

    function markBusy(select, busy) {
        var taken = {};

        busy.forEach(function (item) {
            taken[String(item.id)] = item.group;
        });

        Array.prototype.forEach.call(select.options, function (option) {
            var name = option.getAttribute("data-name");

            if (!name) {
                return;
            }

            option.textContent = taken[option.value]
                ? T("{} — занят: {}", name, taken[option.value])
                : name;
        });
    }

    function render(box, select, data) {
        var result = box.querySelector("[data-free-result]");
        clear(result);

        if (!data.free.length) {
            result.appendChild(
                el("p", "free-note", T("Свободных преподавателей нет."))
            );
        } else {
            var list = el("div", "free-list");

            data.free.forEach(function (item) {
                var button = el("button", "free-chip", item.name);
                button.type = "button";
                button.addEventListener("click", function () {
                    if (select) {
                        select.value = String(item.id);
                        select.dispatchEvent(
                            new Event("change", { bubbles: true })
                        );
                    }

                    Array.prototype.forEach.call(
                        list.children,
                        function (chip) {
                            chip.classList.toggle("is-picked", chip === button);
                        }
                    );
                });
                list.appendChild(button);
            });

            result.appendChild(el("p", "free-title", T("Свободны:")));
            result.appendChild(list);
        }

        if (data.busy.length) {
            var busy = el("p", "free-busy");
            busy.appendChild(el("strong", "", T("Заняты:") + " "));
            busy.appendChild(
                document.createTextNode(
                    data.busy.map(function (item) {
                        return item.name + " (" + item.group + ")";
                    }).join(", ")
                )
            );
            result.appendChild(busy);
        }

        result.hidden = false;

        if (select) {
            markBusy(select, data.busy);
        }
    }

    function load(box) {
        var button = box.querySelector("[data-free-load]");
        var result = box.querySelector("[data-free-result]");
        var select = document.getElementById(box.getAttribute("data-select"));
        var url = box.getAttribute("data-url") +
            "?date=" + encodeURIComponent(box.getAttribute("data-date")) +
            "&number=" + encodeURIComponent(box.getAttribute("data-number"));

        button.disabled = true;
        clear(result);
        result.appendChild(dots());
        result.hidden = false;

        fetch(url, {
            credentials: "same-origin",
            headers: { "Accept": "application/json" }
        }).then(function (response) {
            return response.json().then(function (data) {
                return { ok: response.ok, data: data };
            });
        }).then(function (answer) {
            if (!answer.ok) {
                showMessage(
                    result,
                    answer.data && answer.data.error
                        ? answer.data.error
                        : T("Не удалось получить список."),
                    true
                );
                return;
            }

            render(box, select, answer.data);
            button.textContent = T("Обновить список");
        }).catch(function () {
            showMessage(result, T("Не удалось получить список. Попробуйте ещё раз."), true);
        }).then(function () {
            button.disabled = false;
        });
    }

    document.addEventListener("click", function (event) {
        var button = event.target && event.target.closest
            ? event.target.closest("[data-free-load]")
            : null;

        if (!button) {
            return;
        }

        var box = button.closest("[data-free-teachers]");

        if (box) {
            event.preventDefault();
            load(box);
        }
    });
}());
