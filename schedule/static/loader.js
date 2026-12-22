/*
 * Загрузчик страницы (раунд 48): маленькая «R» в круге слева сверху.
 *
 * Появляется, когда человек переходит по ссылке или отправляет форму, и
 * пропадает вместе с новой страницей. Показывается не сразу, а через
 * ~180 мс: быстрые переходы обходятся без мигания.
 *
 * Если страница так и не сменилась (скачивание файла, обрыв), загрузчик
 * убирается сам через 8 секунд. Исключить ссылку или форму можно
 * атрибутом data-no-loader.
 *
 * Для других скриптов: SiteLoader.show() и SiteLoader.hide().
 */
(function () {
    "use strict";

    var DELAY_MS = 180;
    var SAFETY_MS = 8000;
    var root = document.documentElement;
    var showTimer = 0;
    var safetyTimer = 0;

    function hide() {
        window.clearTimeout(showTimer);
        window.clearTimeout(safetyTimer);
        root.classList.remove("is-loading");
    }

    function show() {
        window.clearTimeout(showTimer);
        window.clearTimeout(safetyTimer);

        showTimer = window.setTimeout(function () {
            root.classList.add("is-loading");
        }, DELAY_MS);

        safetyTimer = window.setTimeout(hide, SAFETY_MS);
    }

    window.SiteLoader = { show: show, hide: hide };

    document.addEventListener("click", function (event) {
        var link = event.target && event.target.closest
            ? event.target.closest("a[href]")
            : null;

        if (
            !link ||
            event.defaultPrevented ||
            event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.shiftKey || event.altKey ||
            link.hasAttribute("download") ||
            link.hasAttribute("data-no-loader") ||
            (link.target && link.target !== "_self")
        ) {
            return;
        }

        var href = link.getAttribute("href") || "";

        if (
            !href ||
            href.charAt(0) === "#" ||
            /^(mailto|tel|javascript):/i.test(href)
        ) {
            return;
        }

        // Переход к якорю на этой же странице не загружает ничего нового
        if (
            link.pathname === window.location.pathname &&
            link.search === window.location.search &&
            link.hash
        ) {
            return;
        }

        show();
    });

    document.addEventListener("submit", function (event) {
        var form = event.target;

        window.setTimeout(function () {
            if (
                event.defaultPrevented ||
                !form.hasAttribute ||
                form.hasAttribute("data-no-loader")
            ) {
                return;
            }

            show();
        }, 0);
    });

    // Возврат кнопкой «Назад»: страница пришла из кэша
    window.addEventListener("pageshow", hide);
    window.addEventListener("pagehide", hide);
})();
