/*
 * Кнопка оформления в шапке (раунд 83): авто → светлое → тёмное.
 *
 * Без скриптов кнопка работает как обычная форма (сервер ставит cookie и
 * возвращает на ту же страницу). Со скриптом тема меняется сразу, без
 * перезагрузки: ставим data-theme и ту же cookie, что и сервер.
 */
(function () {
    "use strict";

    var COOKIE = "raspi_theme";
    var NEXT = { auto: "light", light: "dark", dark: "auto" };
    var YEAR = 365 * 24 * 3600;

    function currentTheme(root) {
        var value = root.getAttribute("data-theme");

        return value === "light" || value === "dark" ? value : "auto";
    }

    function remember(theme) {
        try {
            document.cookie = COOKIE + "=" + theme + "; max-age=" + YEAR +
                "; path=/; SameSite=Lax" +
                (location.protocol === "https:" ? "; Secure" : "");
        } catch (error) {
            /* cookie запрещены: тема сменится до перезагрузки */
        }
    }

    function show(button, theme) {
        var label = button.getAttribute("data-label-" + theme);

        if (label && window.T) {
            label = window.T(label);
        }

        button.value = NEXT[theme];

        if (label) {
            button.setAttribute("aria-label", label);
            button.setAttribute("title", label);
        }
    }

    document.addEventListener("submit", function (event) {
        var form = event.target;

        if (!form.classList || !form.classList.contains("theme-switch")) {
            return;
        }

        var button = form.querySelector(".theme-button");
        var root = document.documentElement;
        var next = NEXT[currentTheme(root)];

        event.preventDefault();

        if (next === "auto") {
            root.removeAttribute("data-theme");
        } else {
            root.setAttribute("data-theme", next);
        }

        remember(next);

        if (button) {
            show(button, next);
        }
    });
})();
