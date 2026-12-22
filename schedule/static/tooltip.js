/*
 * Свои подсказки вместо системных (раунд 48).
 *
 * Скрипт находит элементы с атрибутом title и переносит текст в data-tip:
 * системная подсказка браузера не показывается, а вместо неё выводится
 * оформленная «.tip». Подсказки можно писать и сразу как data-tip="…".
 *
 *   Мышь        — подсказка появляется через долю секунды после наведения.
 *   Клавиатура  — при фокусе, Esc убирает.
 *   Сенсорный   — долгое нажатие (около полусекунды). Текст под пальцем не
 *                 выделяется, контекстное меню не открывается, а ссылка,
 *                 на которой держали палец, после этого не открывается.
 *
 * Если у элемента нет видимого текста и нет aria-label (кнопка-значок),
 * текст подсказки сохраняется в aria-label: так название не пропадает для
 * экранного диктора. Без JavaScript остаются обычные title.
 */
(function () {
    "use strict";

    var HOVER_DELAY = 350;
    var HOLD_DELAY = 450;
    var TOUCH_SHOW_MS = 2800;
    var GAP = 8;
    var MARGIN = 8;

    var tip = null;
    var owner = null;
    var hoverTimer = 0;
    var holdTimer = 0;
    var hideTimer = 0;
    var lastTouch = 0;
    var holdShown = false;
    var holdStart = null;

    function ensure() {
        if (!tip) {
            tip = document.createElement("div");
            tip.className = "tip";
            tip.id = "site-tip";
            tip.setAttribute("role", "tooltip");
            tip.hidden = true;
            document.body.appendChild(tip);
        }

        return tip;
    }

    function convert(element) {
        var text = element.getAttribute("title");

        if (text === null) {
            return;
        }

        element.removeAttribute("title");
        text = text.trim();

        if (!text) {
            return;
        }

        element.setAttribute("data-tip", text);

        if (
            !element.hasAttribute("aria-label") &&
            !element.hasAttribute("aria-labelledby") &&
            !(element.textContent || "").trim() &&
            element.tagName !== "INPUT"
        ) {
            element.setAttribute("aria-label", text);
        }
    }

    function convertAll(root) {
        if (root.nodeType !== 1) {
            return;
        }

        if (root.hasAttribute("title")) {
            convert(root);
        }

        Array.prototype.forEach.call(
            root.querySelectorAll("[title]"),
            convert
        );
    }

    function place(element) {
        var box = element.getBoundingClientRect();
        var width = tip.offsetWidth;
        var height = tip.offsetHeight;
        var left = box.left + box.width / 2 - width / 2;
        var top = box.top - height - GAP;

        if (top < MARGIN) {
            top = box.bottom + GAP;
        }

        left = Math.max(
            MARGIN,
            Math.min(left, window.innerWidth - width - MARGIN)
        );

        tip.style.left = Math.round(left) + "px";
        tip.style.top = Math.round(top) + "px";
    }

    function show(element) {
        var text = element.getAttribute("data-tip");

        if (!text) {
            return;
        }

        window.clearTimeout(hideTimer);
        ensure();
        tip.textContent = text;
        tip.hidden = false;
        tip.style.left = "0px";
        tip.style.top = "0px";
        place(element);
        tip.classList.add("is-visible");

        if (owner && owner !== element) {
            owner.removeAttribute("aria-describedby");
        }

        owner = element;
        element.setAttribute("aria-describedby", "site-tip");
    }

    function hide() {
        window.clearTimeout(hoverTimer);
        window.clearTimeout(holdTimer);
        window.clearTimeout(hideTimer);

        if (tip) {
            tip.classList.remove("is-visible");
            tip.hidden = true;
        }

        if (owner) {
            owner.removeAttribute("aria-describedby");
            owner = null;
        }
    }

    function target(event) {
        var node = event.target;

        if (!node || !node.closest) {
            return null;
        }

        return node.closest("[data-tip]");
    }

    // ---- мышь и клавиатура ----

    document.addEventListener("mouseover", function (event) {
        var element = target(event);

        // Эмуляция мыши после касания подсказку не вызывает
        if (Date.now() - lastTouch < 800) {
            return;
        }

        if (!element) {
            return;
        }

        window.clearTimeout(hoverTimer);
        hoverTimer = window.setTimeout(function () {
            show(element);
        }, HOVER_DELAY);
    });

    document.addEventListener("mouseout", function (event) {
        var element = target(event);

        if (element && !element.contains(event.relatedTarget)) {
            hide();
        }
    });

    document.addEventListener("focusin", function (event) {
        var element = target(event);

        if (element) {
            show(element);
        }
    });

    document.addEventListener("focusout", hide);

    document.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
            hide();
        }
    });

    window.addEventListener("scroll", hide, true);
    window.addEventListener("resize", hide);

    // ---- сенсорный экран: долгое нажатие ----

    function unlockSelection() {
        document.documentElement.classList.remove("tip-lock");
    }

    document.addEventListener(
        "touchstart",
        function (event) {
            var element = target(event);
            var point = event.touches && event.touches[0];

            lastTouch = Date.now();
            holdShown = false;
            window.clearTimeout(holdTimer);

            if (!element || !point) {
                hide();
                return;
            }

            holdStart = { x: point.clientX, y: point.clientY };
            document.documentElement.classList.add("tip-lock");

            holdTimer = window.setTimeout(function () {
                holdShown = true;

                if (window.getSelection) {
                    window.getSelection().removeAllRanges();
                }

                show(element);
            }, HOLD_DELAY);
        },
        { passive: true }
    );

    document.addEventListener(
        "touchmove",
        function (event) {
            var point = event.touches && event.touches[0];

            if (!holdStart || !point) {
                return;
            }

            if (
                Math.abs(point.clientX - holdStart.x) > 10 ||
                Math.abs(point.clientY - holdStart.y) > 10
            ) {
                window.clearTimeout(holdTimer);
                holdStart = null;
                unlockSelection();
            }
        },
        { passive: true }
    );

    function endTouch() {
        window.clearTimeout(holdTimer);
        holdStart = null;
        lastTouch = Date.now();

        window.setTimeout(unlockSelection, 300);

        if (holdShown) {
            window.clearTimeout(hideTimer);
            hideTimer = window.setTimeout(hide, TOUCH_SHOW_MS);
        }
    }

    document.addEventListener("touchend", endTouch);
    document.addEventListener("touchcancel", endTouch);

    // После долгого нажатия ссылка не открывается и меню не появляется
    document.addEventListener(
        "click",
        function (event) {
            if (holdShown && target(event)) {
                event.preventDefault();
                event.stopPropagation();
                holdShown = false;
            }
        },
        true
    );

    document.addEventListener("contextmenu", function (event) {
        if (holdStart || holdShown) {
            event.preventDefault();
        }
    });

    // ---- перенос title → data-tip ----

    function start() {
        convertAll(document.body);

        if (!window.MutationObserver) {
            return;
        }

        var queued = false;

        new MutationObserver(function () {
            if (queued) {
                return;
            }

            queued = true;
            window.requestAnimationFrame(function () {
                queued = false;
                convertAll(document.body);
            });
        }).observe(document.body, {
            subtree: true,
            childList: true,
            attributes: true,
            attributeFilter: ["title"],
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();
