/*
 * Рабочая суббота (раунд 59–60): карточка листается вправо.
 * Первая страница — пары, вторая — записки. Кнопки «Пары» и «Записки»
 * прокручивают карточку; без JavaScript её можно листать пальцем или
 * колёсиком по горизонтали.
 */
(function () {
    "use strict";

    function init(card) {
        var pager = card.querySelector("[data-pager]");
        var buttons = card.querySelectorAll("[data-pager-go]");

        if (!pager) {
            return;
        }

        function mark() {
            var index = Math.round(pager.scrollLeft / (pager.clientWidth || 1));

            Array.prototype.forEach.call(buttons, function (button) {
                button.classList.toggle(
                    "is-active",
                    Number(button.getAttribute("data-pager-go")) === index
                );
            });
        }

        Array.prototype.forEach.call(buttons, function (button) {
            button.addEventListener("click", function () {
                var index = Number(button.getAttribute("data-pager-go"));
                pager.scrollTo({
                    left: index * pager.clientWidth,
                    behavior: "smooth"
                });
            });
        });

        pager.addEventListener("scroll", mark, { passive: true });
    }

    document.addEventListener("DOMContentLoaded", function () {
        Array.prototype.forEach.call(
            document.querySelectorAll(".day-card"), init
        );
    });
}());
