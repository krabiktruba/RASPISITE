/*
 * Журнал: «Развернуть» группу с подгрузкой порциями (раунд 61).
 *
 * Работает, когда группы свёрнуты (таблица с data-journal-rows). Кнопка
 * «Развернуть» у группы просит у сервера первую порцию студентов, дальше
 * порции подгружаются при прокрутке (или кнопкой «Показать ещё»).
 * «Развернуть все» открывает первую порцию каждой группы, предупредив, что
 * это тяжело. Пока идёт загрузка, по центру места таблицы крутится «R».
 * Без скрипта таблица остаётся свёрнутой (адрес журнала с меньшим числом
 * групп покажет строки сразу).
 */
(function () {
    "use strict";

    var table = document.querySelector("[data-journal-rows]");

    if (!table) {
        return;
    }

    var url = table.getAttribute("data-journal-rows");
    var query = table.getAttribute("data-journal-query") || "";
    var body = table.tBodies[0];
    var columns = table.querySelectorAll("colgroup col").length || 1;
    var scroller = table.closest("[data-scroll-x]");
    var totals = document.querySelector("[data-journal-totals]");
    var groups = {};
    var observer = null;

    if ("IntersectionObserver" in window) {
        observer = new IntersectionObserver(function (entries) {
            entries.forEach(function (entry) {
                if (entry.isIntersecting) {
                    var state = groups[entry.target.getAttribute("data-more")];

                    if (state) {
                        load(state);
                    }
                }
            });
        }, { rootMargin: "200px" });
    }

    function makeRow(className, group) {
        var row = document.createElement("tr");
        var cell = document.createElement("td");

        row.className = className;
        row.setAttribute("data-more", group);
        cell.colSpan = columns;
        row.appendChild(cell);

        return { row: row, cell: cell };
    }

    function loaderRow(state) {
        var made = makeRow("journal-loading", state.id);
        var box = document.createElement("div");
        var ring = document.createElement("span");
        var letter = document.createElement("span");

        box.className = "chunk-loader";
        box.setAttribute("role", "status");
        box.setAttribute("aria-label", T("Загрузка"));
        ring.className = "chunk-loader-ring";
        letter.className = "chunk-loader-r";
        letter.textContent = "R";
        box.appendChild(ring);
        box.appendChild(letter);

        // По центру видимой части таблицы, а не всей её ширины
        if (scroller) {
            box.style.width = scroller.clientWidth + "px";
        }

        made.cell.appendChild(box);

        return made.row;
    }

    function lastRowOf(state) {
        return state.rows.length ? state.rows[state.rows.length - 1] : state.head;
    }

    function removeExtra(state) {
        [state.loader, state.more].forEach(function (row) {
            if (row && row.parentNode) {
                if (observer) {
                    observer.unobserve(row);
                }

                row.parentNode.removeChild(row);
            }
        });

        state.loader = state.more = null;
    }

    function showMore(state, message) {
        var made = makeRow("journal-more", state.id);
        var button = document.createElement("button");

        button.type = "button";
        button.className = "journal-more-button";
        button.textContent = message ||
            T("Показать ещё ({})", state.total - state.shown);
        button.addEventListener("click", function () {
            load(state);
        });
        made.cell.appendChild(button);
        lastRowOf(state).after(made.row);
        state.more = made.row;

        if (observer && !message) {
            observer.observe(made.row);
        }
    }

    function setStat(head, name, text) {
        var node = head.querySelector('[data-stat="' + name + '"]');

        if (node) {
            node.textContent = text;
        }
    }

    // Взвешенное среднее: то же правило, что в diary/grading.py (Scale.value).
    // buckets: {id типа: [сумма, число]}; weights: {id типа: вес, %}.
    // Среднее каждого типа умножается на вес; веса типов без оценок не берутся.
    function weightedAverage(buckets, weights) {
        var weighted = 0;
        var covered = 0;

        Object.keys(weights).forEach(function (id) {
            var bucket = buckets[id];

            if (bucket && bucket[1]) {
                weighted += weights[id] * bucket[0] / bucket[1];
                covered += weights[id];
            }
        });

        return covered ? weighted / covered : null;
    }

    // «От .5 вверх», как на сервере (в toFixed округление зависит от
    // двоичного представления числа)
    function formatAverage(value) {
        var tenths = Math.floor(value * 10 + 0.5 + 1e-9) / 10;

        return tenths.toFixed(1).replace(".", ",");
    }

    function refreshTotals() {
        var scores = 0;
        var buckets = {};
        var weights = {};
        var any = false;

        Object.keys(groups).forEach(function (id) {
            var stats = groups[id].stats;

            if (stats && groups[id].open) {
                any = true;
                scores += stats.scores;
                weights = stats.weights || weights;

                Object.keys(stats.buckets || {}).forEach(function (type) {
                    var from = stats.buckets[type];
                    var into = buckets[type] || (buckets[type] = [0, 0]);

                    into[0] += from[0];
                    into[1] += from[1];
                });
            }
        });

        if (!totals) {
            return;
        }

        var value = weightedAverage(buckets, weights);

        totals.hidden = !any;
        totals.querySelector('[data-total="scores"]').textContent = scores;
        totals.querySelector('[data-total="average"]').textContent =
            value === null ? "—" : formatAverage(value);
    }

    function setOpen(state, open) {
        var button = state.head.querySelector("[data-journal-expand]");

        state.open = open;
        button.textContent = open ? T("Свернуть") : T("Развернуть");
        button.setAttribute("aria-expanded", open ? "true" : "false");
        state.head.classList.toggle("is-folded", !open);

        state.rows.forEach(function (row) {
            row.hidden = !open;
        });

        if (state.more) {
            state.more.hidden = !open;
        }

        refreshTotals();
    }

    function parse(html) {
        var holder = document.createElement("tbody");

        holder.innerHTML = html;

        return Array.prototype.slice.call(holder.rows);
    }

    function load(state) {
        if (state.busy || state.next === null) {
            return Promise.resolve();
        }

        state.busy = true;
        removeExtra(state);
        state.loader = loaderRow(state);
        lastRowOf(state).after(state.loader);

        return fetch(
            url + "?" + query + "&open=" + state.id + "&offset=" + state.next,
            {
                credentials: "same-origin",
                headers: { "Accept": "application/json" }
            }
        ).then(function (response) {
            if (!response.ok) {
                throw new Error(String(response.status));
            }

            return response.json();
        }).then(function (data) {
            var rows = parse(data.html);
            var anchor = lastRowOf(state);

            removeExtra(state);

            rows.forEach(function (row) {
                row.setAttribute("data-group-row", state.id);
                anchor.after(row);
                anchor = row;
                state.rows.push(row);
            });

            table.dispatchEvent(new CustomEvent("journal:rows"));

            state.next = data.next;
            state.shown = data.shown;
            state.total = data.total;
            state.loaded = true;

            if (data.stats) {
                state.stats = data.stats;
                setStat(state.head, "scores", data.stats.scores);
                setStat(state.head, "average", data.stats.average);
            }

            if (data.next !== null) {
                showMore(state);
            }

            refreshTotals();
        }).catch(function () {
            removeExtra(state);
            showMore(state, T("Не удалось загрузить. Повторить"));
        }).then(function () {
            state.busy = false;
        });
    }

    function toggle(state) {
        if (state.open) {
            setOpen(state, false);

            return Promise.resolve();
        }

        setOpen(state, true);

        return state.loaded ? Promise.resolve() : load(state);
    }

    Array.prototype.forEach.call(
        body.querySelectorAll("tr[data-journal-group]"),
        function (head) {
            var id = head.getAttribute("data-journal-group");
            var state = groups[id] = {
                id: id,
                head: head,
                total: parseInt(head.getAttribute("data-total"), 10) || 0,
                rows: [],
                next: 0,
                shown: 0,
                open: false,
                loaded: false,
                busy: false,
                stats: null,
                more: null,
                loader: null
            };

            head.querySelector("[data-journal-expand]").addEventListener(
                "click", function () {
                    toggle(state);
                }
            );
        }
    );

    var all = document.querySelector("[data-journal-expand-all]");

    if (all) {
        all.addEventListener("click", function () {
            var list = Object.keys(groups).map(function (id) {
                return groups[id];
            }).filter(function (state) {
                return !state.open;
            });

            if (!list.length) {
                return;
            }

            var people = list.reduce(function (sum, state) {
                return sum + state.total;
            }, 0);

            var ok = window.confirm(
                T("Развернуть все группы ({}, студентов: {})? Это тяжело: для каждой группы загрузится первая порция, остальные подгружаются при прокрутке.", list.length, people)
            );

            if (!ok) {
                return;
            }

            // По очереди, чтобы не завалить сервер запросами
            list.reduce(function (chain, state) {
                return chain.then(function () {
                    return toggle(state);
                });
            }, Promise.resolve());
        });
    }
})();
