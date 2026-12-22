/*
 * Дневник практики (раунд 76).
 *
 * 1. Черновик записи хранится в браузере этого устройства (localStorage):
 *    название, дата и описание сохраняются по мере набора. Закрыл вкладку,
 *    пропала связь, перезагрузил страницу — текст на месте. После успешного
 *    сохранения записи (страница открывается с ?saved=1) черновики этой
 *    практики удаляются.
 * 2. Счётчик знаков у названия (до 100) и описания.
 * 3. Подтверждение удаления записи.
 *
 * Без JavaScript форма работает как обычная.
 */
(function () {
    "use strict";

    function storage() {
        try {
            return window.localStorage;
        } catch (error) {
            return null;
        }
    }

    function read(store, key) {
        try {
            return JSON.parse(store.getItem(key) || "null");
        } catch (error) {
            return null;
        }
    }

    function write(store, key, value) {
        try {
            if (value === null) {
                store.removeItem(key);
            } else {
                store.setItem(key, JSON.stringify(value));
            }
        } catch (error) {
            /* память браузера недоступна или переполнена: черновика не будет */
        }
    }

    document.addEventListener("submit", function (event) {
        var form = event.target;
        var button = event.submitter;
        var text = (button && button.getAttribute("data-confirm")) ||
            (form.getAttribute && form.getAttribute("data-confirm"));

        if (text && !window.confirm(text)) {
            event.preventDefault();
        }
    });

    var form = document.getElementById("practice-entry-form");

    if (!form) {
        return;
    }

    var store = storage();
    var key = form.getAttribute("data-draft-key");
    var prefix = form.getAttribute("data-draft-prefix");
    var fields = Array.prototype.slice.call(form.querySelectorAll("[data-draft]"));
    var note = document.getElementById("practice-draft-note");
    var initial = {};

    fields.forEach(function (field) {
        initial[field.name] = field.value;
    });

    function values() {
        var result = {};

        fields.forEach(function (field) {
            result[field.name] = field.value;
        });

        return result;
    }

    function clearAll() {
        if (!store) {
            return;
        }

        var drop = [];

        for (var index = 0; index < store.length; index += 1) {
            var name = store.key(index);

            if (name && name.indexOf(prefix) === 0) {
                drop.push(name);
            }
        }

        drop.forEach(function (name) {
            write(store, name, null);
        });
    }

    function counters() {
        Array.prototype.forEach.call(
            form.querySelectorAll("[data-counter]"),
            function (box) {
                var field = form.elements[box.getAttribute("data-counter")];
                var max = box.getAttribute("data-max");
                box.textContent = field.value.length + " / " + max;
                box.classList.toggle("is-full", field.value.length >= Number(max));
            }
        );
    }

    if (form.getAttribute("data-saved") === "1") {
        clearAll();

        if (window.history && window.history.replaceState) {
            window.history.replaceState(null, "", window.location.pathname);
        }
    } else if (store) {
        var draft = read(store, key);

        if (draft && draft.v) {
            var changed = fields.some(function (field) {
                return draft.v[field.name] !== undefined &&
                    draft.v[field.name] !== field.value;
            });

            if (changed) {
                fields.forEach(function (field) {
                    if (draft.v[field.name] !== undefined) {
                        field.value = draft.v[field.name];
                    }
                });

                if (note) {
                    note.hidden = false;
                }
            }
        }
    }

    function save() {
        if (!store) {
            return;
        }

        var current = values();

        if (!current.title.trim() && !current.body.trim()) {
            write(store, key, null);

            return;
        }

        write(store, key, {v: current, t: Date.now()});
    }

    form.addEventListener("input", function () {
        save();
        counters();
    });

    var reset = document.getElementById("practice-draft-reset");

    if (reset) {
        reset.addEventListener("click", function () {
            fields.forEach(function (field) {
                field.value = initial[field.name];
            });

            write(store, key, null);

            if (note) {
                note.hidden = true;
            }

            counters();
        });
    }

    counters();
})();
