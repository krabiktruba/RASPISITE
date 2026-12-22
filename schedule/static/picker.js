/*
 * Плавающий поиск (раунд 63): один компонент для всех «больших» списков.
 *
 * Подключается атрибутами у обычного <select>:
 *   data-pick="groups"          — какой список (groups, teachers, students, actors)
 *   data-pick-label="Группа"    — заголовок окна (по умолчанию — подпись поля)
 *   data-pick-from="group=#id"  — параметры отбора из других полей:
 *                                 имя=селектор, через запятую
 *   data-pick-query="replace_for=5" — постоянные параметры отбора
 *   data-pick-recent="off"      — не хранить и не показывать недавних
 *                                 (список поля зависит от правила, и недавний
 *                                 выбор мог бы ему не подойти)
 * Рядом с полем появляется кнопка «ъ»; она открывает небольшое окно слева
 * (или справа, где больше места; на телефоне — снизу во всю ширину): строка
 * поиска, до пяти недавних выборов и первые совпадения, которые сервер находит
 * по мере набора. Выбирается одно значение. Обычный список остаётся рабочим,
 * без скрипта страница работает как раньше.
 * Недавние хранятся в браузере (localStorage), у каждого списка свои.
 */
(function () {
    "use strict";

    var script = document.currentScript;
    var ENDPOINT = (script && script.getAttribute("data-url")) || "/pick/";
    var RECENT_MAX = 5;
    var DELAY = 180;
    var WIDTH = 320;
    var HEIGHT = 380;
    var GAP = 8;
    var SHEET_BELOW = 560;

    var panel = null;
    var backdrop = null;
    var input = null;
    var recentBox = null;
    var recentList = null;
    var foundList = null;
    var note = null;
    var title = null;
    var current = null;     // { select, button, source, params }
    var timer = null;
    var controller = null;
    var token = 0;

    function storageKey(source) {
        return "raspisite:pick:" + source;
    }

    function recentOff(select) {
        return select.getAttribute("data-pick-recent") === "off";
    }

    function readRecent(source) {
        try {
            var list = JSON.parse(localStorage.getItem(storageKey(source)));

            return Array.isArray(list) ? list.slice(0, RECENT_MAX) : [];
        } catch (error) {
            return [];
        }
    }

    function writeRecent(source, item) {
        var list = readRecent(source).filter(function (old) {
            return String(old.id) !== String(item.id);
        });

        list.unshift({ id: String(item.id), text: item.text, hint: item.hint || "" });

        try {
            localStorage.setItem(
                storageKey(source), JSON.stringify(list.slice(0, RECENT_MAX))
            );
        } catch (error) {
            /* браузер не даёт хранить — недавних просто не будет */
        }
    }

    function labelOf(select) {
        var own = select.getAttribute("data-pick-label");

        if (own) {
            return own;
        }

        var label = select.id &&
            document.querySelector('label[for="' + select.id + '"]');

        return (label && label.textContent.trim()) ||
            select.getAttribute("aria-label") || T("Поиск");
    }

    function paramsOf(select) {
        var fixed = select.getAttribute("data-pick-query");
        var query = fixed ? [fixed] : [];
        var spec = select.getAttribute("data-pick-from");

        if (!spec) {
            return query.join("&");
        }

        spec.split(",").forEach(function (pair) {
            var at = pair.indexOf("=");
            var field = at > 0 && document.querySelector(pair.slice(at + 1).trim());

            if (field && field.value) {
                query.push(
                    encodeURIComponent(pair.slice(0, at).trim()) + "=" +
                    encodeURIComponent(field.value)
                );
            }
        });

        return query.join("&");
    }

    function element(tag, className, text) {
        var node = document.createElement(tag);

        if (className) {
            node.className = className;
        }

        if (text !== undefined) {
            node.textContent = text;
        }

        return node;
    }

    function build() {
        if (panel) {
            return;
        }

        backdrop = element("div", "pick-backdrop");
        backdrop.hidden = true;
        backdrop.addEventListener("click", close);

        panel = element("div", "pick-panel");
        panel.hidden = true;
        panel.setAttribute("role", "dialog");
        panel.setAttribute("aria-label", T("Поиск"));

        var head = element("div", "pick-head");
        title = element("span", "pick-title");
        var closeButton = element("button", "pick-close", "×");

        closeButton.type = "button";
        closeButton.setAttribute("aria-label", T("Закрыть"));
        closeButton.addEventListener("click", close);
        head.appendChild(title);
        head.appendChild(closeButton);

        input = element("input", "pick-input");
        input.type = "search";
        input.autocomplete = "off";
        input.placeholder = T("Начните вводить…");
        input.setAttribute("aria-label", T("Строка поиска"));
        input.addEventListener("input", schedule);
        input.addEventListener("keydown", onKey);

        recentBox = element("div", "pick-section");
        recentBox.appendChild(element("p", "pick-caption", T("Недавние")));
        recentList = element("ul", "pick-list");
        recentBox.appendChild(recentList);

        var foundBox = element("div", "pick-section");
        foundList = element("ul", "pick-list");
        foundBox.appendChild(foundList);
        note = element("p", "pick-note");
        note.setAttribute("aria-live", "polite");
        foundBox.appendChild(note);

        panel.appendChild(head);
        panel.appendChild(input);
        panel.appendChild(recentBox);
        panel.appendChild(foundBox);
        document.body.appendChild(backdrop);
        document.body.appendChild(panel);

        panel.addEventListener("keydown", function (event) {
            if (event.key === "Escape") {
                close();
            }
        });
    }

    function row(item, extra) {
        var li = element("li");
        var button = element("button", "pick-item" + (extra ? " " + extra : ""));

        button.type = "button";
        button.setAttribute("data-id", item.id);
        button.appendChild(element("span", "pick-text", item.text));

        if (item.hint) {
            button.appendChild(element("span", "pick-hint", item.hint));
        }

        button.addEventListener("click", function () {
            choose(item);
        });
        li.appendChild(button);

        return li;
    }

    function fill(list, items, extra) {
        list.textContent = "";
        items.forEach(function (item) {
            list.appendChild(row(item, extra));
        });
    }

    function emptyOption() {
        var option = current && Array.prototype.find.call(
            current.select.options, function (candidate) {
                return candidate.value === "";
            }
        );

        return option ? { id: "", text: option.textContent.trim(), hint: "" } : null;
    }

    function showRecent(query) {
        var items = query || recentOff(current.select)
            ? [] : readRecent(current.source);
        var blank = query ? null : emptyOption();

        if (blank) {
            items = [blank].concat(items);
        }

        recentBox.hidden = !items.length;
        fill(recentList, items, "is-recent");

        // подпись «Недавние» — только если есть что-то кроме строки «Все…»
        recentBox.querySelector(".pick-caption").hidden =
            !items.length || (blank && items.length === 1);
    }

    function activeItems() {
        return Array.prototype.slice.call(panel.querySelectorAll(".pick-item"));
    }

    function move(step) {
        var items = activeItems();

        if (!items.length) {
            return;
        }

        var index = items.findIndex(function (item) {
            return item.classList.contains("is-active");
        });

        items.forEach(function (item) {
            item.classList.remove("is-active");
        });

        index = index === -1
            ? (step > 0 ? 0 : items.length - 1)
            : (index + step + items.length) % items.length;
        items[index].classList.add("is-active");
        items[index].scrollIntoView({ block: "nearest" });
    }

    function onKey(event) {
        if (event.key === "ArrowDown") {
            event.preventDefault();
            move(1);
        } else if (event.key === "ArrowUp") {
            event.preventDefault();
            move(-1);
        } else if (event.key === "Enter") {
            event.preventDefault();

            var active = panel.querySelector(".pick-item.is-active") ||
                foundList.querySelector(".pick-item");

            if (active) {
                active.click();
            }
        }
    }

    function schedule() {
        window.clearTimeout(timer);
        showRecent(input.value.trim());
        timer = window.setTimeout(load, DELAY);
    }

    function load() {
        var query = input.value.trim();
        var mine = ++token;

        if (controller) {
            controller.abort();
        }

        controller = "AbortController" in window ? new AbortController() : null;
        note.textContent = T("Ищу…");

        var url = ENDPOINT + "?source=" + encodeURIComponent(current.source) +
            "&q=" + encodeURIComponent(query);
        var extra = paramsOf(current.select);

        if (extra) {
            url += "&" + extra;
        }

        fetch(url, {
            credentials: "same-origin",
            headers: { "Accept": "application/json" },
            signal: controller ? controller.signal : undefined
        }).then(function (response) {
            if (!response.ok) {
                throw new Error(String(response.status));
            }

            return response.json();
        }).then(function (data) {
            if (mine !== token || !current) {
                return;
            }

            fill(foundList, data.items, "");
            note.textContent = !data.items.length
                ? T("Ничего не найдено")
                : data.more
                    ? T("Показаны первые {}: уточните запрос", data.limit)
                    : "";
            activeItems().forEach(function (item) {
                item.classList.remove("is-active");
            });
        }).catch(function (error) {
            if (error && error.name === "AbortError") {
                return;
            }

            if (mine === token) {
                foundList.textContent = "";
                note.textContent =
                    T("Не удалось выполнить поиск: выберите из обычного списка");
            }
        });
    }

    function place() {
        var rect = current.select.getBoundingClientRect();
        var width = Math.min(WIDTH, window.innerWidth - 2 * GAP);
        var narrow = window.innerWidth < SHEET_BELOW;

        panel.classList.toggle("is-sheet", narrow);
        backdrop.hidden = !narrow;

        if (narrow) {
            panel.style.left = panel.style.top = panel.style.width = "";
            panel.style.maxHeight = "";

            return;
        }

        var left;
        var roomLeft = rect.left;
        var roomRight = window.innerWidth - rect.right;

        // слева, если там помещается (твой C11.4), иначе справа, иначе поверх
        if (roomLeft >= width + 2 * GAP) {
            left = rect.left - width - GAP;
        } else if (roomRight >= width + 2 * GAP) {
            left = rect.right + GAP;
        } else {
            left = Math.max(GAP, Math.min(rect.left, window.innerWidth - width - GAP));
        }

        panel.style.width = width + "px";
        panel.style.left = left + "px";

        // высоту резервируем сразу: список подгружается и окно растёт,
        // но за низ экрана не уйдёт
        var height = Math.min(HEIGHT, window.innerHeight - 2 * GAP);

        panel.style.maxHeight = height + "px";
        panel.style.top = Math.min(
            Math.max(GAP, rect.top), window.innerHeight - height - GAP
        ) + "px";
    }

    function open(select, button) {
        build();

        if (current) {
            close(true);
        }

        current = {
            select: select,
            button: button,
            source: select.getAttribute("data-pick")
        };
        title.textContent = labelOf(select);
        input.value = "";
        panel.hidden = false;
        showRecent("");
        foundList.textContent = "";
        note.textContent = "";
        place();
        input.focus();
        load();
        window.addEventListener("resize", place);
        document.addEventListener("mousedown", outside, true);
    }

    function outside(event) {
        if (current && !panel.contains(event.target) &&
                event.target !== current.button) {
            close();
        }
    }

    function close(keepFocus) {
        if (!current) {
            return;
        }

        window.clearTimeout(timer);

        if (controller) {
            controller.abort();
        }

        token += 1;
        panel.hidden = true;
        backdrop.hidden = true;
        window.removeEventListener("resize", place);
        document.removeEventListener("mousedown", outside, true);

        var button = current.button;

        current = null;

        if (keepFocus !== true && button) {
            button.focus();
        }
    }

    function choose(item) {
        var select = current.select;
        var source = current.source;
        var id = String(item.id);
        var option = Array.prototype.find.call(select.options, function (candidate) {
            return candidate.value === id;
        });

        if (!option) {
            option = new Option(item.text, id);
            select.add(option);
        }

        select.value = id;

        if (id !== "" && !recentOff(select)) {
            writeRecent(source, item);
        }

        close();
        select.dispatchEvent(new Event("input", { bubbles: true }));
        select.dispatchEvent(new Event("change", { bubbles: true }));
    }

    function enhance(select) {
        if (select.disabled || select.multiple || select.hasAttribute("data-pick-ready")) {
            return;
        }

        select.setAttribute("data-pick-ready", "");

        var wrap = element("span", "pick-field");
        var button = element("button", "pick-call", "ъ");

        button.type = "button";
        button.setAttribute("aria-label", T("Поиск: {}", labelOf(select)));
        button.title = T("Поиск по списку");
        button.addEventListener("click", function () {
            if (current && current.select === select) {
                close();
            } else {
                open(select, button);
            }
        });

        select.parentNode.insertBefore(wrap, select);
        wrap.appendChild(select);
        wrap.appendChild(button);

        select.addEventListener("keydown", function (event) {
            if (event.key === "ъ" || event.key === "Ъ") {
                event.preventDefault();
                open(select, button);
            }
        });
    }

    Array.prototype.forEach.call(
        document.querySelectorAll("select[data-pick]"), enhance
    );
})();
