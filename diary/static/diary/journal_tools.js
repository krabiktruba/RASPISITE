/*
 * Журнал: поиск и сортировка по загруженным строкам (раунд 62).
 *
 * По твоему C10.5 работают только с теми студентами, что сейчас в таблице:
 * свёрнутые и ещё не подгруженные строки не участвуют. Поиск прячет
 * несовпавшие строки (все слова запроса должны встретиться в ФИО или группе).
 * Сортировка идёт внутри каждой группы, разделители остаются на месте:
 * клик по заголовку — по возрастанию (для чисел сначала большие), второй —
 * наоборот, третий — исходный порядок. Пустые и «Н»/«Б» — всегда в конце.
 * После подгрузки порции (событие journal:rows) всё применяется заново.
 */
(function () {
    "use strict";

    var table = document.querySelector("table.journal-grid");

    if (!table || !table.tBodies.length) {
        return;
    }

    var body = table.tBodies[0];
    var search = document.querySelector("[data-journal-search]");
    var found = document.querySelector("[data-journal-found]");
    var state = { col: null, dir: 0, type: "text" };
    var counter = 0;

    function norm(text) {
        return (text || "").toLowerCase().replace(/ё/g, "е")
            .replace(/\s+/g, " ").trim();
    }

    function rows() {
        return Array.prototype.slice.call(
            body.querySelectorAll("tr[data-journal-row]")
        );
    }

    function stamp() {
        rows().forEach(function (row) {
            if (row._ord === undefined) {
                row._ord = counter++;
                row._text = norm(
                    (row.cells[0].getAttribute("title") ||
                        row.cells[0].textContent) + " " +
                    row.cells[1].textContent
                );
            }
        });
    }

    function applySearch() {
        var query = search ? norm(search.value) : "";
        var words = query ? query.split(" ") : [];
        var all = rows();
        var shown = 0;

        all.forEach(function (row) {
            var match = words.every(function (word) {
                return row._text.indexOf(word) !== -1;
            });

            row.classList.toggle("is-filtered", !match);

            if (match) {
                shown += 1;
            }
        });

        if (!found) {
            return;
        }

        if (!query) {
            found.textContent = "";
        } else if (!shown) {
            found.textContent = T("Среди загруженных строк никого нет");
        } else {
            found.textContent = T("Найдено: {} из {}", shown, all.length);
        }
    }

    function cellText(row, col) {
        var cell = row.cells[col];

        if (!cell) {
            return "";
        }

        return col === 0
            ? (cell.getAttribute("title") || cell.textContent)
            : cell.textContent;
    }

    function number(text) {
        var value = parseFloat((text || "").replace(",", ".").replace(/\s/g, ""));

        return isNaN(value) ? null : value;
    }

    function compare(a, b) {
        var textA = cellText(a, state.col);
        var textB = cellText(b, state.col);

        if (state.type === "num") {
            var numA = number(textA);
            var numB = number(textB);

            // без числа — в конец при любом направлении
            if (numA === null && numB === null) {
                return a._ord - b._ord;
            }

            if (numA === null) {
                return 1;
            }

            if (numB === null) {
                return -1;
            }

            return numA === numB
                ? a._ord - b._ord
                : (numA - numB) * state.dir;
        }

        var result = norm(textA).localeCompare(norm(textB), "ru") * state.dir;

        return result || a._ord - b._ord;
    }

    function applySort() {
        var block = [];

        function flush() {
            if (block.length > 1) {
                var next = block[block.length - 1].nextSibling;
                var ordered = block.slice().sort(
                    state.dir === 0
                        ? function (a, b) { return a._ord - b._ord; }
                        : compare
                );

                ordered.forEach(function (row) {
                    body.insertBefore(row, next);
                });
            }

            block = [];
        }

        Array.prototype.slice.call(body.children).forEach(function (row) {
            if (row.hasAttribute("data-journal-row")) {
                block.push(row);
            } else {
                flush();
            }
        });

        flush();
    }

    function mark() {
        Array.prototype.forEach.call(
            table.querySelectorAll("[data-sort]"),
            function (head) {
                var active = state.dir !== 0 &&
                    String(state.col) === head.getAttribute("data-sort-col");
                var th = head.closest("th");
                var sign = active ? (state.dir === 1 ? "↑" : "↓") : "↕";

                if (head.tagName === "BUTTON") {
                    head.textContent = sign;
                    head.classList.toggle("is-active", active);
                } else if (active) {
                    head.setAttribute(
                        "aria-sort", state.dir === 1 ? "ascending" : "descending"
                    );
                } else {
                    head.removeAttribute("aria-sort");
                }

                if (th && th !== head) {
                    th.classList.toggle("is-sorted", active);
                }
            }
        );
    }

    function choose(head) {
        var col = head.getAttribute("data-sort-col");
        var type = head.getAttribute("data-sort") || "text";
        var first = type === "num" ? -1 : 1;

        if (String(state.col) === col && state.dir !== 0) {
            state.dir = state.dir === first ? -first : 0;
        } else {
            state.col = col;
            state.type = type;
            state.dir = first;
        }

        state.col = parseInt(col, 10);
        stamp();
        applySort();
        mark();
    }

    table.addEventListener("click", function (event) {
        var head = event.target.closest("[data-sort]");

        if (head && table.contains(head)) {
            choose(head);
        }
    });

    table.addEventListener("keydown", function (event) {
        var head = event.target.closest("th[data-sort]");

        if (head && (event.key === "Enter" || event.key === " ")) {
            event.preventDefault();
            choose(head);
        }
    });

    if (search) {
        search.addEventListener("input", function () {
            stamp();
            applySearch();
        });

        search.addEventListener("keydown", function (event) {
            if (event.key === "Escape" && search.value) {
                search.value = "";
                applySearch();
            }
        });
    }

    table.addEventListener("journal:rows", function () {
        stamp();
        applySearch();

        if (state.dir !== 0) {
            applySort();
        }
    });

    stamp();
})();
