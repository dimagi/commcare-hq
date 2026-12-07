import $ from "jquery";

function customIconManager() {
    var self = {};

    const $customIconXpathInput = $("#custom-icon-xpath");
    const $customIconTextBodyInput = $("#custom-icon-text-body");

    var showXpathInput = function () {
        $customIconXpathInput.removeClass('hide d-none');
        $customIconTextBodyInput.addClass('hide d-none');
    };

    var showTextBodyInput = function () {
        $customIconTextBodyInput.removeClass('hide d-none');
        $customIconXpathInput.addClass('hide d-none');
    };

    self.init = function () {
        $('#custom-icon-type-select').on('change', function () {
            var selectedType = $(this).val();
            if (selectedType === "xpath") {
                showXpathInput();
            } else {
                showTextBodyInput();
            }
        });
    };

    return self;
}

export { customIconManager };
