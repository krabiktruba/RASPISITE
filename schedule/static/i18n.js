/*
 * Переводы для скриптов сайта (раунд 82).
 *
 * T(фраза, значения…) возвращает фразу на языке страницы и подставляет
 * значения вместо {} по порядку (или вместо {1}, {2}, … по номеру, если в
 * казахском порядок слов другой). Для русского и для непереведённых фраз
 * вернётся сама фраза. Словарь window.RASPI_KK сервер вставляет в страницу
 * только при казахском языке.
 */
(function () {
    "use strict";

    var dictionary = window.RASPI_KK || {};

    window.T = function (phrase) {
        var text = Object.prototype.hasOwnProperty.call(dictionary, phrase)
            ? dictionary[phrase]
            : phrase;
        var values = Array.prototype.slice.call(arguments, 1);
        var next = 0;

        return text.replace(/\{(\d*)\}/g, function (match, number) {
            var index = number ? Number(number) - 1 : next++;

            return index < values.length ? String(values[index]) : match;
        });
    };
})();
