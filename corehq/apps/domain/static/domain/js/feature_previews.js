import "commcarehq";
import $ from "jquery";

function trackChanges() {
    let unsavedChanges = false;
    let initialStates = {};

    // Store initial checkbox states
    $("#feature-previews-form input[type='checkbox']").each(function () {
        initialStates[$(this).attr('name')] = $(this).is(':checked');
    });

    $("#feature-previews-form input[type='checkbox']").on('change', function () {
        unsavedChanges = true;
    });

    $(window).on('beforeunload', function () {
        if (unsavedChanges) {
            let hasChanges = false;
            $("#feature-previews-form input[type='checkbox']").each(function () {
                if ($(this).is(':checked') !== initialStates[$(this).attr('name')]) {
                    hasChanges = true;
                }
            });

            if (hasChanges) {
                return true;
            }
        }
    });

    $("#feature-previews-form").on('submit', function () {
        $(window).off("beforeunload");
    });
}

$(function () {
    trackChanges();
});
