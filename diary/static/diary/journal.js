/*
 * Фильтры журнала. Без JavaScript форма работает как обычная (флажки и
 * «Показать»); скрипт добавляет удобства:
 *   • период: «Неделя», семестры и курсы взаимно исключают друг друга
 *     (data-journal-week / data-journal-semester / data-journal-course),
 *     кнопки «все» у семестров и курсов (data-journal-all);
 *   • выпадающие списки: открыт только один, закрываются по Esc и щелчку
 *     снаружи;
 *   • поиск по списку групп и предметов (data-pop-search);
 *   • «все» (data-all): у групп отправляется как group=all и блокирует
 *     остальные флажки, у предметов снимает выбор (пусто = все предметы);
 *   • панель выбранного (data-picked): плашки со снятием по щелчку, при «все»
 *     скрыта;
 *   • переключатель «только средние» отправляет форму сразу.
 */
(function () {
    "use strict";

    var form = document.querySelector("[data-journal-filters]");

    if (!form) {
        return;
    }

    function all(root, selector) {
        return Array.prototype.slice.call(root.querySelectorAll(selector));
    }

    function uncheck(selector) {
        all(form, selector).forEach(function (box) {
            box.checked = false;
        });
    }

    // ---------- период: неделя / семестры / курсы ----------

    var KINDS = {
        week: "[data-journal-week]",
        semester: "[data-journal-semester]",
        course: "[data-journal-course]"
    };

    function syncPeriodAll() {
        ["semester", "course"].forEach(function (kind) {
            var boxes = all(form, KINDS[kind]);
            var every = form.querySelector('[data-journal-all="' + kind + '"]');

            if (every) {
                every.checked = boxes.length > 0 && boxes.every(function (box) {
                    return box.checked;
                });
            }
        });
    }

    function clearOthers(kind) {
        Object.keys(KINDS).forEach(function (other) {
            if (other !== kind) {
                uncheck(KINDS[other]);
            }
        });
    }

    // ---------- выпадающие списки ----------

    var pops = all(form, "[data-pop]");

    function sync(pop) {
        var every = pop.querySelector("[data-all]");
        var mode = every ? every.getAttribute("data-all-mode") : "";
        var boxes = all(pop, "[data-item-box]");
        var picked = pop.querySelector("[data-picked]");
        var anyChecked = boxes.some(function (box) {
            return box.checked;
        });

        if (mode === "submit") {
            // «все» отправляется как group=all, остальные флажки не нужны
            boxes.forEach(function (box) {
                box.disabled = every.checked;
            });
        } else if (mode === "clear") {
            every.checked = !anyChecked;
        }

        if (!picked) {
            return;
        }

        while (picked.firstChild) {
            picked.removeChild(picked.firstChild);
        }

        var showAll = mode === "submit" && every.checked;

        boxes.forEach(function (box) {
            if (!box.checked || showAll) {
                return;
            }

            var chip = document.createElement("button");
            var label = box.parentNode.querySelector("span");

            chip.type = "button";
            chip.className = "jf-picked-chip";
            chip.textContent = (label ? label.textContent : box.value) + " ×";
            chip.setAttribute("aria-label", T("Убрать: {}", chip.textContent));
            chip.addEventListener("click", function () {
                box.checked = false;
                sync(pop);
            });
            picked.appendChild(chip);
        });

        picked.hidden = showAll || !picked.firstChild;
    }

    function search(pop, text) {
        var needle = text.trim().toLowerCase();
        var shown = 0;

        all(pop, "[data-item]").forEach(function (item) {
            var match = !needle ||
                (item.getAttribute("data-text") || "").indexOf(needle) !== -1;

            item.hidden = !match;
            shown += match ? 1 : 0;
        });

        var empty = pop.querySelector("[data-pop-empty]");

        if (empty) {
            empty.hidden = shown > 0 || !needle;
        }
    }

    pops.forEach(function (pop) {
        var input = pop.querySelector("[data-pop-search]");

        if (input) {
            input.addEventListener("input", function () {
                search(pop, input.value);
            });
        }

        // Открыт только один список
        pop.addEventListener("toggle", function () {
            if (!pop.open) {
                return;
            }

            pops.forEach(function (other) {
                if (other !== pop) {
                    other.open = false;
                }
            });

            // На телефоне клавиатуру без просьбы не открываем
            if (input && window.matchMedia("(hover: hover)").matches) {
                input.focus();
            }
        });

        sync(pop);
    });

    document.addEventListener("click", function (event) {
        pops.forEach(function (pop) {
            if (pop.open && !pop.contains(event.target)) {
                pop.open = false;
            }
        });
    });

    document.addEventListener("keydown", function (event) {
        if (event.key !== "Escape") {
            return;
        }

        pops.forEach(function (pop) {
            if (pop.open) {
                pop.open = false;
                pop.querySelector("summary").focus();
            }
        });
    });

    // ---------- изменения флажков ----------

    form.addEventListener("change", function (event) {
        var target = event.target;
        var pop = target.closest("[data-pop]");

        if (target.hasAttribute("data-journal-avg")) {
            var toggle = document.querySelector("[data-journal-toggle]");

            if (toggle) {
                toggle.classList.toggle("is-on", target.checked);
            }

            if (form.requestSubmit) {
                form.requestSubmit();
            } else {
                form.submit();
            }

            return;
        }

        var allKind = target.getAttribute("data-journal-all");

        if (allKind) {
            all(form, KINDS[allKind]).forEach(function (box) {
                box.checked = target.checked;
            });

            if (target.checked) {
                clearOthers(allKind);
            }

            syncPeriodAll();

            return;
        }

        if (target.checked) {
            if (target.hasAttribute("data-journal-week")) {
                clearOthers("week");
            } else if (target.hasAttribute("data-journal-semester")) {
                clearOthers("semester");
            } else if (target.hasAttribute("data-journal-course")) {
                clearOthers("course");
            }
        }

        syncPeriodAll();

        if (target.hasAttribute("data-all") && target.getAttribute("data-all-mode") === "clear") {
            // «все» у предметов: снять выбор
            if (pop) {
                all(pop, "[data-item-box]").forEach(function (box) {
                    box.checked = false;
                });
            }
        }

        if (pop) {
            sync(pop);
        }
    });

    syncPeriodAll();
})();
