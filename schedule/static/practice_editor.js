/*
 * Редактор отчёта о практике — «мини-Word» (раунд 76).
 *
 * Работает на contenteditable. Вставка из Word идёт через обычную вставку
 * браузера, а чистит и приводит к единому виду текст сервер (белый список
 * тегов), поэтому здесь нет собственного разбора. Картинки загружаются на
 * сайт отдельными запросами, а в тексте остаётся только их адрес.
 *
 * Черновик хранится в браузере этого устройства (localStorage) и
 * предлагается к восстановлению, если страница закрылась без сохранения.
 * После «Сохранить» страница открывается с ?saved=1, и черновик удаляется.
 */
(function () {
    "use strict";

    var root = document.getElementById("rte");

    if (!root) {
        return;
    }

    var editor = document.getElementById("rte-body");
    var form = root.closest("form");
    var field = document.getElementById("report-body");
    var statusBox = document.getElementById("rte-status");
    var toolbar = root.querySelector(".rte-toolbar");
    var fileInput = document.getElementById("rte-file");
    var blockSelect = toolbar.querySelector("[data-block]");
    var uploadUrl = root.getAttribute("data-upload-url");
    var draftKey = root.getAttribute("data-draft-key");
    var maxMb = Number(root.getAttribute("data-image-mb")) || 5;
    var token = form.querySelector("[name=csrfmiddlewaretoken]").value;
    var OWN = /^\/practice\/image\//;
    var TYPES = /^image\/(png|jpeg|gif)$/;
    var savedRange = null;

    try {
        document.execCommand("defaultParagraphSeparator", false, "p");
    } catch (error) { /* старый браузер: останутся div, сервер их поймёт */ }

    function say(text, bad) {
        statusBox.textContent = text || "";
        statusBox.className = "rte-status" + (bad ? " is-bad" : "");
    }

    // --- выделение ------------------------------------------------------------

    function inEditor(node) {
        return node && editor.contains(node);
    }

    document.addEventListener("selectionchange", function () {
        var selection = window.getSelection();

        if (selection.rangeCount && inEditor(selection.anchorNode)) {
            savedRange = selection.getRangeAt(0).cloneRange();
        }
    });

    function focusEditor() {
        editor.focus();

        if (savedRange) {
            var selection = window.getSelection();
            selection.removeAllRanges();
            selection.addRange(savedRange);
        }
    }

    function anchorElement() {
        var selection = window.getSelection();
        var node = selection.rangeCount ? selection.anchorNode : null;

        if (!inEditor(node)) {
            node = savedRange ? savedRange.startContainer : null;
        }

        if (node && node.nodeType === 3) {
            node = node.parentNode;
        }

        return inEditor(node) ? node : null;
    }

    // --- загрузка картинок ------------------------------------------------------

    function upload(file) {
        if (!TYPES.test(file.type)) {
            return Promise.reject(new Error(T("Нужна картинка PNG, JPEG или GIF.")));
        }

        if (file.size > maxMb * 1024 * 1024) {
            return Promise.reject(new Error(T("Картинка больше {} МБ.", maxMb)));
        }

        var data = new FormData();
        data.append("file", file, file.name || "image.png");

        return fetch(uploadUrl, {
            method: "POST",
            body: data,
            credentials: "same-origin",
            headers: {"X-CSRFToken": token}
        }).then(function (response) {
            return response.json().then(function (json) {
                if (!response.ok) {
                    throw new Error(json.error || T("Не удалось загрузить картинку."));
                }

                return json.url;
            });
        });
    }

    function insertImage(url) {
        focusEditor();
        document.execCommand("insertHTML", false, '<img src="' + url + '" alt="">');
    }

    function addFiles(files) {
        var list = Array.prototype.slice.call(files).filter(function (file) {
            return /^image\//.test(file.type);
        });

        if (!list.length) {
            return Promise.resolve();
        }

        say(T("Загружаю картинки: {}…", list.length));

        return list.reduce(function (chain, file) {
            return chain.then(function () {
                return upload(file).then(insertImage);
            });
        }, Promise.resolve()).then(function () {
            say("");
        }).catch(function (error) {
            say(error.message, true);
        });
    }

    function dataToFile(src) {
        return fetch(src).then(function (response) {
            return response.blob();
        }).then(function (blob) {
            return new File([blob], "image", {type: blob.type});
        });
    }

    // Картинки, которые браузер вставил вместе с текстом: загружаем на сайт,
    // а недоступные (файлы на компьютере, чужие сайты) убираем.
    function fixImages(files) {
        var queue = files.slice();
        var lost = 0;
        var jobs = [];

        Array.prototype.forEach.call(editor.querySelectorAll("img"), function (img) {
            var src = img.getAttribute("src") || "";

            if (OWN.test(src)) {
                return;
            }

            var job;

            if (/^data:image\//.test(src)) {
                job = dataToFile(src).then(upload);
            } else if (queue.length) {
                job = upload(queue.shift());
            } else {
                lost += 1;
                img.parentNode.removeChild(img);

                return;
            }

            jobs.push(job.then(function (url) {
                img.setAttribute("src", url);
            }).catch(function () {
                lost += 1;

                if (img.parentNode) {
                    img.parentNode.removeChild(img);
                }
            }));
        });

        return Promise.all(jobs).then(function () {
            if (lost) {
                say(
                    T("Не все картинки удалось вставить вместе с текстом (браузер не отдаёт картинки Word). Вставь их отдельно: скопируй картинку и нажми Ctrl+V или кнопку «Картинка»."),
                    true
                );
            }
        });
    }

    editor.addEventListener("paste", function (event) {
        var data = event.clipboardData;

        if (!data) {
            return;
        }

        var files = Array.prototype.slice.call(data.files || []).filter(function (file) {
            return /^image\//.test(file.type);
        });
        var html = data.getData("text/html");

        if (files.length && !html) {
            event.preventDefault();
            addFiles(files);

            return;
        }

        window.setTimeout(function () {
            fixImages(files);
            changed();
        }, 0);
    });

    editor.addEventListener("dragover", function (event) {
        if (event.dataTransfer && event.dataTransfer.types &&
                Array.prototype.indexOf.call(event.dataTransfer.types, "Files") >= 0) {
            event.preventDefault();
        }
    });

    editor.addEventListener("drop", function (event) {
        var files = event.dataTransfer && event.dataTransfer.files;

        if (!files || !files.length) {
            return;
        }

        event.preventDefault();

        if (document.caretRangeFromPoint) {
            var range = document.caretRangeFromPoint(event.clientX, event.clientY);

            if (range) {
                savedRange = range;
            }
        }

        addFiles(files);
    });

    fileInput.addEventListener("change", function () {
        addFiles(fileInput.files).then(function () {
            fileInput.value = "";
        });
    });

    // --- таблицы ----------------------------------------------------------------

    function cellOf() {
        var node = anchorElement();

        return node ? node.closest("td, th") : null;
    }

    function insertTable() {
        var answer = window.prompt(T("Размер таблицы: строки × столбцы"), "3x3");

        if (!answer) {
            return;
        }

        var found = /^\s*(\d{1,2})\s*[xх×*]\s*(\d{1,2})\s*$/i.exec(answer);

        if (!found || +found[1] < 1 || +found[2] < 1) {
            say(T("Напиши размер так: 3x4 (строки, затем столбцы)."), true);

            return;
        }

        var html = "<table><tbody>";

        for (var row = 0; row < +found[1]; row += 1) {
            html += "<tr>";

            for (var col = 0; col < +found[2]; col += 1) {
                html += "<td><br></td>";
            }

            html += "</tr>";
        }

        html += "</tbody></table><p><br></p>";
        focusEditor();
        document.execCommand("insertHTML", false, html);
    }

    function emptyCell(like) {
        var cell = document.createElement(like.tagName.toLowerCase());
        cell.innerHTML = "<br>";

        return cell;
    }

    function tableAction(name) {
        var cell = cellOf();

        if (!cell) {
            say(T("Поставь курсор в ячейку таблицы."), true);

            return;
        }

        var row = cell.parentNode;
        var table = row.closest("table");
        var index = Array.prototype.indexOf.call(row.children, cell);

        if (name === "rowAdd") {
            var copy = row.cloneNode(false);

            Array.prototype.forEach.call(row.children, function (item) {
                copy.appendChild(emptyCell(item));
            });

            row.parentNode.insertBefore(copy, row.nextSibling);
        } else if (name === "colAdd") {
            Array.prototype.forEach.call(table.rows, function (item) {
                var ref = item.children[index];

                if (ref) {
                    item.insertBefore(emptyCell(ref), ref.nextSibling);
                }
            });
        } else if (name === "rowDel") {
            row.parentNode.removeChild(row);

            if (!table.rows.length) {
                table.parentNode.removeChild(table);
            }
        } else if (name === "colDel") {
            Array.prototype.forEach.call(table.rows, function (item) {
                if (item.children[index]) {
                    item.removeChild(item.children[index]);
                }
            });

            if (!table.rows[0] || !table.rows[0].children.length) {
                table.parentNode.removeChild(table);
            }
        } else if (name === "tableDel") {
            table.parentNode.removeChild(table);
        }

        changed();
    }

    // --- красная строка, ссылки, команды ---------------------------------------

    function toggleIndent() {
        var node = anchorElement();
        var block = node ? node.closest("p, h1, h2, h3, h4, li, div, td, th") : null;

        if (!block || block === editor) {
            focusEditor();
            document.execCommand("formatBlock", false, "<p>");
            node = anchorElement();
            block = node ? node.closest("p, h1, h2, h3, h4, li, div, td, th") : null;
        }

        if (!block || block === editor) {
            return;
        }

        block.style.textIndent = block.style.textIndent ? "" : "1.25cm";
        changed();
    }

    function addLink() {
        var url = window.prompt(T("Адрес ссылки (https://…)"), "https://");

        if (!url) {
            return;
        }

        if (!/^(https?:\/\/|mailto:)/i.test(url)) {
            url = "https://" + url;
        }

        focusEditor();
        document.execCommand("createLink", false, url);
    }

    function run(name) {
        if (name === "image") {
            fileInput.click();
        } else if (name === "table") {
            insertTable();
        } else if (/^(row|col)(Add|Del)$|^tableDel$/.test(name)) {
            tableAction(name);
        } else if (name === "indentFirst") {
            toggleIndent();
        } else if (name === "link") {
            addLink();
        } else {
            focusEditor();
            document.execCommand(name, false, null);
        }

        changed();
    }

    toolbar.addEventListener("mousedown", function (event) {
        if (event.target.closest("button")) {
            event.preventDefault();
        }
    });

    toolbar.addEventListener("click", function (event) {
        var button = event.target.closest("button[data-cmd]");

        if (button) {
            run(button.getAttribute("data-cmd"));
        }
    });

    blockSelect.addEventListener("change", function () {
        focusEditor();
        document.execCommand("formatBlock", false, "<" + blockSelect.value + ">");
        changed();
    });

    document.addEventListener("selectionchange", function () {
        var node = anchorElement();
        var block = node ? node.closest("h1, h2, h3, h4, p") : null;
        var tag = block ? block.tagName.toLowerCase() : "p";

        if (blockSelect.querySelector('option[value="' + tag + '"]')) {
            blockSelect.value = tag;
        }
    });

    // --- черновик ----------------------------------------------------------------

    function storage() {
        try {
            return window.localStorage;
        } catch (error) {
            return null;
        }
    }

    var store = storage();
    var timer = null;
    var startHtml = editor.innerHTML;
    var note = document.getElementById("rte-draft");
    var noteText = document.getElementById("rte-draft-text");

    function saveDraft() {
        if (!store) {
            return;
        }

        try {
            if (editor.innerHTML === startHtml) {
                store.removeItem(draftKey);
            } else {
                store.setItem(draftKey, JSON.stringify({
                    html: editor.innerHTML,
                    t: Date.now(),
                    base: root.getAttribute("data-edited")
                }));
            }
        } catch (error) { /* память недоступна: черновика не будет */ }
    }

    function changed() {
        window.clearTimeout(timer);
        timer = window.setTimeout(saveDraft, 400);
    }

    function stamp(time) {
        var date = new Date(time);

        return date.toLocaleDateString("ru-RU") + " " +
            date.toLocaleTimeString("ru-RU", {hour: "2-digit", minute: "2-digit"});
    }

    editor.addEventListener("input", changed);

    if (root.getAttribute("data-saved") === "1") {
        if (store) {
            try {
                store.removeItem(draftKey);
            } catch (error) { /* ничего */ }
        }

        if (window.history && window.history.replaceState) {
            window.history.replaceState(null, "", window.location.pathname);
        }
    } else if (store) {
        var draft = null;

        try {
            draft = JSON.parse(store.getItem(draftKey) || "null");
        } catch (error) {
            draft = null;
        }

        if (draft && draft.html && draft.html !== startHtml) {
            noteText.textContent =
                T("На этом устройстве есть несохранённый черновик от {}.",
                    stamp(draft.t));
            note.hidden = false;

            document.getElementById("rte-draft-restore").addEventListener(
                "click", function () {
                    editor.innerHTML = draft.html;
                    note.hidden = true;
                    changed();
                }
            );
            document.getElementById("rte-draft-drop").addEventListener(
                "click", function () {
                    try {
                        store.removeItem(draftKey);
                    } catch (error) { /* ничего */ }

                    note.hidden = true;
                }
            );
        }
    }

    // --- отправка ---------------------------------------------------------------

    form.addEventListener("submit", function (event) {
        if (form.getAttribute("data-ready") === "1") {
            form.removeAttribute("data-ready");
            field.value = editor.innerHTML;

            return;
        }

        if (editor.querySelector('img[src^="data:"]')) {
            event.preventDefault();
            var submitter = event.submitter;
            say(T("Загружаю вставленные картинки…"));

            fixImages([]).then(function () {
                form.setAttribute("data-ready", "1");

                if (form.requestSubmit) {
                    form.requestSubmit(submitter || undefined);
                } else {
                    form.submit();
                }
            });

            return;
        }

        field.value = editor.innerHTML;
    });
})();
