/* Кнопка «Печать» (раунд 84): любой элемент с data-print открывает печать. */
(function () {
    document.addEventListener("click", function (event) {
        var button = event.target.closest("[data-print]");

        if (!button) {
            return;
        }

        event.preventDefault();
        window.print();
    });
})();
