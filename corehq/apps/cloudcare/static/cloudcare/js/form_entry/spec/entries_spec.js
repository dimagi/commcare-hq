import _ from "underscore";
import sinon from "sinon";
import moment from "moment";
import initialPageData from "hqwebapp/js/initial_page_data";
import constants from "cloudcare/js/form_entry/const";
import entries from "cloudcare/js/form_entry/entries";
import formUI from "cloudcare/js/form_entry/form_ui";
import UsersModels from "cloudcare/js/formplayer/users/models";
import utils from "cloudcare/js/utils";

describe('Entries', function () {
    var questionJSON,
        spy;

    before(function () {
        initialPageData.register(
            "has_geocoder_privs",
            true,
        );
        initialPageData.register(
            "toggles_dict",
            {
                WEB_APPS_ANCHORED_SUBMIT: false,
            },
        );
    });

    after(function () {
        initialPageData.unregister("toggles_dict");
    });

    beforeEach(function () {
        window.MAPBOX_ACCESS_TOKEN = 'xxx';
        questionJSON = {
            "caption_audio": null,
            "caption": "Do you want to modify the visit number?",
            "binding": "/data/start/update_visit_count",
            "caption_image": null,
            "type": "question",
            "caption_markdown": null,
            "required": 0,
            "ix": "0",
            "relevant": 1,
            "help": null,
            "help_image": null,
            "help_audio": null,
            "help_video": null,
            "answer": null,
            "datatype": "int",
            "style": {},
            "caption_video": null,
        };
        spy = sinon.spy();
        $.subscribe('formplayer.' + constants.ANSWER, spy);
        // Leave requestAnimationFrame real: the test runner polls for results with
        // it, and never sees them if a fake clock swallows its callback.
        this.clock = sinon.useFakeTimers({
            now: new Date("2020-03-15 15:41").getTime(),
            toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'],
        });
    });

    afterEach(function () {
        $.unsubscribe();
        this.clock.restore();
    });

    it('Should return the IntEntry', function () {
        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.IntEntry);
        assert.equal(entry.templateType, 'numeric');

        entry.rawAnswer('1234');
        assert.isTrue(entry.isValid('1234'));
        this.clock.tick(1000);
        assert.isTrue(spy.calledOnce);
        assert.equal(entry.answer(), 1234);
        assert.isFalse(entry.isValid('abc'));
    });

    it('Should return DropdownEntry', function () {
        var entry;

        questionJSON.datatype = constants.SELECT;
        questionJSON.style = { raw: constants.MINIMAL + " dummy" };
        questionJSON.choices = ['a', 'b'];

        entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.DropdownEntry);
        assert.equal(entry.templateType, 'dropdown');
        var options = _.rest(entry.options());      // drop placeholder
        assert.deepEqual(options, [{
            text: 'a',
            id: 1,
        }, {
            text: 'b',
            id: 2,
        }]);

        assert.equal(entry.placeholderText, 'Please choose an item');
        entry.rawAnswer(1);
        this.clock.tick(1000);
        assert.isTrue(spy.calledOnce);
        assert.equal(entry.answer(), 1);

        entry.rawAnswer(2);
        this.clock.tick(1000);
        assert.isTrue(spy.calledTwice);
    });

    it('Should return MultiDropdownEntry', function () {
        var entry;

        questionJSON.datatype = constants.MULTI_SELECT;
        questionJSON.style = { raw: constants.MINIMAL};
        questionJSON.choices = ['a', 'b'];
        questionJSON.answer = [1, 2]; // answer is based on a 1 indexed index of the choices

        entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.MultiDropdownEntry);
        assert.equal(entry.templateType, 'multidropdown');
        assert.equal(entry.placeholderText, 'Please choose an item');

        assert.isTrue(entry instanceof entries.MultiSelectEntry);
        assert.sameMembers(entry.answer(), [1, 2]);
        assert.sameMembers(entry.rawAnswer(), ['a', 'b']);

        entry.answer([1]);
        entry.choices(['a', 'c']);
        this.clock.tick(1000);
        assert.equal(spy.calledOnce, true);
        assert.equal(entry.rawAnswer()[0], 'a');
        assert.equal(entry.answer()[0], 1);
    });

    it('Should retain Dropdown value on options change', function () {
        // This behavior is necessary for changing the in-form language
        var entry,
            question;
        questionJSON.datatype = constants.SELECT;
        questionJSON.style = { raw: constants.MINIMAL };
        questionJSON.choices = ['one', 'two'];
        question = formUI.Question(questionJSON);

        entry = question.entry;
        assert.isTrue(entry instanceof entries.DropdownEntry);

        entry.rawAnswer(2);     // 'two'
        assert.equal(entry.answer(), 2);

        question.choices(['un', 'deux']);
        assert.equal(entry.answer(), 2);
    });

    it('Should return FloatEntry', function () {
        questionJSON.datatype = constants.FLOAT;
        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.FloatEntry);
        assert.equal(entry.templateType, 'numeric');

        entry.rawAnswer('2.3');
        assert.isTrue(entry.isValid('2.3'));
        this.clock.tick(1000);
        assert.isTrue(spy.calledOnce);
        assert.equal(entry.answer(), 2.3);

        entry.rawAnswer('2.4');
        this.clock.tick(1000);
        assert.isTrue(spy.calledTwice);
        assert.isFalse(entry.isValid('mouse'));
    });

    it('Should return ComboboxEntry', function () {
        var entry;
        questionJSON.datatype = constants.SELECT;
        questionJSON.style = { raw: constants.COMBOBOX };
        questionJSON.choices = ['a', 'b'];
        questionJSON.answer = 2;

        entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.ComboboxEntry);
        assert.equal(entry.rawAnswer(), 2);

        entry.rawAnswer(1);
        assert.equal(entry.answer(), 1);

        entry.rawAnswer('');
        assert.equal(entry.answer(), constants.NO_ANSWER);

        entry.rawAnswer(15);
        assert.equal(entry.answer(), constants.NO_ANSWER);
    });

    it('Should retain Combobox value on options change', function () {
        // This behavior is necessary for changing the in-form language
        var entry,
            question;
        questionJSON.datatype = constants.SELECT;
        questionJSON.style = { raw: constants.COMBOBOX };
        questionJSON.choices = ['one', 'two'];
        question = formUI.Question(questionJSON);

        entry = question.entry;
        assert.isTrue(entry instanceof entries.ComboboxEntry);

        entry.rawAnswer(2);     // 'two'
        assert.equal(entry.answer(), 2);

        question.choices(['moja', 'mbili', 'tatu']);
        assert.equal(entry.answer(), 2);
    });

    it('Should properly filter combobox', function () {
        // Standard filter
        assert.isTrue(entries.ComboboxEntry.filter('o', { text: 'one two', id: 1 }, null));
        assert.isFalse(entries.ComboboxEntry.filter('t', { text: 'one two', id: 1 }, null));

        // Multiword filter
        assert.isTrue(
            entries.ComboboxEntry.filter('one three', { text: 'one two three', id: 1 }, constants.COMBOBOX_MULTIWORD),
        );
        assert.isFalse(
            entries.ComboboxEntry.filter('two three', { text: 'one two', id: 1 }, constants.COMBOBOX_MULTIWORD),
        );

        // Fuzzy filter
        assert.isTrue(
            entries.ComboboxEntry.filter('onet', { text: 'onetwo', id: 1 }, constants.COMBOBOX_FUZZY),
        );
        assert.isTrue(
            entries.ComboboxEntry.filter('onet', { text: 'onetwothree', id: 1 }, constants.COMBOBOX_FUZZY),
        );
        assert.isFalse(
            entries.ComboboxEntry.filter('onwt', { text: 'onetwo', id: 1 }, constants.COMBOBOX_FUZZY),
        );
        assert.isTrue(
            entries.ComboboxEntry.filter('OneT', { text: 'onetwo', id: 1 }, constants.COMBOBOX_FUZZY),
        );
        assert.isTrue(
            entries.ComboboxEntry.filter('one tt', { text: 'one', id: 1 }, constants.COMBOBOX_FUZZY),
        );
        assert.isTrue(
            entries.ComboboxEntry.filter('o', { text: 'one', id: 1 }, constants.COMBOBOX_FUZZY),
        );
        assert.isTrue(
            entries.ComboboxEntry.filter('on', { text: 'on', id: 1 }, constants.COMBOBOX_FUZZY),
        );
        assert.isTrue(
            entries.ComboboxEntry.filter('three', { text: 'one two three', id: 1 }, constants.COMBOBOX_FUZZY),
        );
        assert.isTrue(
            entries.ComboboxEntry.filter('tree', { text: 'one two three', id: 1 }, constants.COMBOBOX_FUZZY),
        );
        assert.isFalse(
            entries.ComboboxEntry.filter('thirty', { text: 'one two three', id: 1 }, constants.COMBOBOX_FUZZY),
        );
    });

    it('Should return FreeTextEntry', function () {
        questionJSON.datatype = constants.STRING;
        questionJSON.style.raw = 'hint-as-placeholder';
        questionJSON.hint = 'this is a hint';
        var entry = formUI.Question(questionJSON).entry;
        entry.setPlaceHolder(entry.useHintAsPlaceHolder());
        assert.isTrue(entry instanceof entries.FreeTextEntry);
        assert.equal(entry.templateType, 'text');
        assert.equal(entry.placeholderText, 'this is a hint');

        entry.answer('harry');
        this.clock.tick(1000);
        assert.isTrue(spy.calledOnce);

        entry.rawAnswer('');
        assert.equal(entry.answer(), constants.NO_ANSWER);
    });

    it('Should return MultiSelectEntry', function () {
        questionJSON.datatype = constants.MULTI_SELECT;
        questionJSON.choices = ['a', 'b'];
        questionJSON.answer = [1]; // answer is based on a 1 indexed index of the choices

        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.MultiSelectEntry);
        assert.equal(entry.templateType, 'select');
        assert.sameMembers(entry.answer(), [1]);
        assert.sameMembers(entry.rawAnswer(), ['a']);

        // Did not change answer, do not call change
        entry.rawAnswer(['a']);
        this.clock.tick(1000);
        assert.equal(spy.callCount, 0);
        assert.sameMembers(entry.answer(), [1]);

        entry.rawAnswer(['b']);
        assert.equal(spy.calledOnce, true);
        assert.sameMembers(entry.answer(), [2]);
    });

    it('Should retain MultiSelectEntry when choices change', function () {
        questionJSON.datatype = constants.MULTI_SELECT;
        questionJSON.choices = ['a', 'b'];
        questionJSON.answer = [1, 2]; // answer is based on a 1 indexed index of the choices

        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.MultiSelectEntry);
        assert.sameMembers(entry.answer(), [1, 2]);
        assert.sameMembers(entry.rawAnswer(), ['a', 'b']);

        entry.answer([1]);
        entry.choices(['a', 'c']);
        this.clock.tick(1000);
        assert.equal(spy.calledOnce, true);
        assert.sameMembers(entry.rawAnswer(), ['a']);
        assert.sameMembers(entry.answer(), [1]);
    });

    it('Should return SingleSelectEntry', function () {
        questionJSON.datatype = constants.SELECT;
        questionJSON.choices = ['a', 'b'];
        questionJSON.answer = 1;

        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.SingleSelectEntry);
        assert.equal(entry.templateType, 'select');
        assert.equal(entry.rawAnswer(), 'a');

        entry.rawAnswer('b');
        this.clock.tick(1000);
        assert.isTrue(spy.calledOnce);
        assert.equal(entry.answer(), 2);
        assert.equal(entry.rawAnswer(), 'b');
    });

    it('Should retain SingleSelect value on choices change with valid value', function () {
        questionJSON.datatype = constants.SELECT;
        questionJSON.choices = ['a', 'b'];
        questionJSON.answer = 1;

        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.SingleSelectEntry);
        assert.equal(entry.rawAnswer(), 'a');

        entry.choices(['c', 'a', 'b']);
        entry.answer(2);
        this.clock.tick(1000);
        assert.isTrue(spy.calledOnce);
        assert.equal(entry.answer(), 2);
        assert.equal(entry.rawAnswer(), 'a');
    });

    it('Should retain SingleSelect value on choices change with invalid value', function () {
        questionJSON.datatype = constants.SELECT;
        questionJSON.choices = ['a', 'b'];
        questionJSON.answer = 1;

        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.SingleSelectEntry);
        assert.equal(entry.rawAnswer(), 'a');

        entry.choices(['c', 'b']);
        entry.answer(null);
        this.clock.tick(1000);
        assert.isTrue(spy.calledOnce);
        assert.isNull(entry.answer());
        assert.isNull(entry.rawAnswer());
    });

    it('Should return ButtonSelectEntry', function () {
        questionJSON.datatype = constants.SELECT;
        questionJSON.style = { raw: constants.BUTTON_SELECT };
        questionJSON.choices = ['a', 'b'];
        questionJSON.answer = 1;

        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.ButtonSelectEntry);
        assert.equal(entry.templateType, 'button');
        assert.equal(entry.rawAnswer(), 'a');
    });

    it('Should cycle through ButtonSelect choices on click', function () {
        questionJSON.datatype = constants.SELECT;
        questionJSON.style = { raw: constants.BUTTON_SELECT };
        questionJSON.choices = ['a', 'b', 'c'];
        questionJSON.answer = 1;

        var entry = formUI.Question(questionJSON).entry;
        // value 'a' shows label 'b' to indicate what will be selected when clicked
        assert.equal(entry.rawAnswer(), 'a');
        assert.equal(entry.buttonLabel(), 'b');

        entry.onClick();
        assert.equal(entry.rawAnswer(), 'b');
        assert.equal(entry.buttonLabel(), 'c');

        entry.onClick();
        assert.equal(entry.rawAnswer(), 'c');
        assert.equal(entry.buttonLabel(), 'a');
    });

    it('Should return DateEntry', function () {
        questionJSON.datatype = constants.DATE;
        questionJSON.answer = '1990-09-26';

        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.DateEntry);
        assert.equal(entry.templateType, 'datetime');

        entry.answer('1987-11-19');
        this.clock.tick(1000);
        assert.isTrue(spy.calledOnce);
    });

    it('Should convert two-digit dates to four-digit dates', function () {
        assert.equal(utils.convertTwoDigitYear("03-04-50"), "03/04/1950");
        assert.equal(utils.convertTwoDigitYear("03-04-28"), "03/04/2028");
        assert.equal(utils.convertTwoDigitYear("3/4/1928"), "3/4/1928");
        assert.equal(utils.convertTwoDigitYear("not-a-date"), "not-a-date");
    });

    it('Should coerce user input dates to moment objects', function () {
        let assertParsesAs = function (userInput, expected) {
            let res = utils.parseInputDate(userInput);
            assert.isTrue(moment.isMoment(res));
            assert.equal(
                res.toISOString(),
                moment(expected, "YYYY-MM-DD").toISOString(),
            );
        };

        assertParsesAs("03/04/20", "2020-03-04");
        assertParsesAs("3/4/20", "2020-03-04");
        assertParsesAs("2020-03-04", "2020-03-04");
        assertParsesAs("03/04/2020", "2020-03-04");
        assertParsesAs("3/04/2020", "2020-03-04");
        assertParsesAs("03/4/2020", "2020-03-04");
        assertParsesAs("03-04-2020", "2020-03-04");
        assertParsesAs("3-04-2020", "2020-03-04");
        assertParsesAs("03-4-2020", "2020-03-04");
        assertParsesAs("3-4-2020", "2020-03-04");
    });

    it('Should fail to interpret invalid date inputs', function () {
        let assertInvalid = function (userInput) {
            assert.isNull(utils.parseInputDate(userInput));
        };

        assertInvalid("23/01/2022");
        assertInvalid("23/1/22");
        assertInvalid("23-1-22");
    });

    it('Should coerce user input times to moment objects', function () {
        const assertParsesAs = function (userInput, timeFormat, expected, locale) {
            const res = utils.parseInputTime(userInput, timeFormat, locale);
            assert.isTrue(moment.isMoment(res));
            assert.equal(res.format("HH:mm"), expected);
        };

        assertParsesAs("11:11", "HH:mm", "11:11");
        assertParsesAs("1111", "HH:mm", "11:11");
        assertParsesAs("930", "HH:mm", "09:30");
        assertParsesAs("125", "HH:mm", "01:25");

        assertParsesAs("11:11 PM", "hh:mm A", "23:11");
        assertParsesAs("930pm", "hh:mm A", "21:30");
        assertParsesAs("12:30", "hh:mm A", "12:30");
        assertParsesAs("2000", "hh:mm A", "20:00");

        assertParsesAs("09:30 ከሰዓት", "hh:mm A", "21:30", "am-ET");
        assertParsesAs("12:05 ጥዋት", "hh:mm A", "00:05", "am-ET");
    });

    it('Should fail to interpret invalid time inputs', function () {
        assert.isNull(utils.parseInputTime("", "HH:mm"));
        assert.isNull(utils.parseInputTime("abc", "HH:mm"));
        assert.isNull(utils.parseInputTime("abc", "hh:mm A"));
    });

    it('Should return TimeEntry', function () {
        questionJSON.datatype = constants.TIME;
        questionJSON.answer = '12:30';

        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.TimeEntry);
        assert.equal(entry.templateType, 'datetime');

        entry.rawAnswer('12:45');
        this.clock.tick(1000);
        assert.isTrue(spy.calledOnce);
    });

    it('Should parse a time typed without a separator into the TimeEntry answer', function () {
        questionJSON.datatype = constants.TIME;
        const entry = formUI.Question(questionJSON).entry;
        entry.entryId = 'time-entry';
        entry.afterRender();

        const input = document.getElementById('time-entry');
        input.value = '1111';
        input.dispatchEvent(new Event('change'));

        assert.equal(entry.answer(), '11:11');
    });

    it('Should parse and display a time typed into a 12-hour TimeEntry', function () {
        questionJSON.datatype = constants.TIME;
        questionJSON.style = { raw: constants.TIME_12_HOUR };
        const entry = formUI.Question(questionJSON).entry;
        entry.entryId = 'time-entry-12-hour';
        entry.afterRender();

        const input = document.getElementById('time-entry-12-hour');
        input.value = '12:05 AM';
        input.dispatchEvent(new Event('change'));

        assert.equal(entry.answer(), '00:05');
        assert.equal(input.value, '12:05 AM');
        assert.equal(entry.picker.dates.picked[0].format(), '12:05 AM');
    });

    it('Should return EthiopanDateEntry', function () {
        questionJSON.datatype = constants.DATE;
        questionJSON.answer = '2021-01-29'; // 2013-05-21 in Ethiopian
        questionJSON.style = { raw: 'ethiopian' };

        var entry = formUI.Question(questionJSON).entry;
        entry.entryId = 'date-entry-ethiopian';
        assert.isTrue(entry instanceof entries.EthiopianDateEntry);
        assert.equal(entry.templateType, 'ethiopian-date');

        entry.afterRender();

        // the date is set correctly to ethiopian
        assert.equal(entry.$picker.calendarsPicker('getDate').toString(), '2013-05-21');

        // select a new date, ensure the correct gregorian date is saved as the answer
        entry.$picker.calendarsPicker('selectDate', $("[title='Select Kidame, Tir 22, 2013']")[0]);
        assert.equal(entry.answer(), '2021-01-30');

        entry.$picker.calendarsPicker('clear');
        assert.equal(entry.answer(), constants.NO_ANSWER);

        this.clock.tick(1000);
        assert.isTrue(spy.calledTwice);
    });

    it('Should return InfoEntry', function () {
        questionJSON.datatype = constants.INFO;
        var entry = formUI.Question(questionJSON).entry;

        assert.isTrue(entry instanceof entries.InfoEntry);
    });

    it('Should return a GeoPointEntry', function () {
        questionJSON.datatype = constants.GEO;
        questionJSON.answer = [1.2, 3.4];

        var entry = formUI.Question(questionJSON).entry;
        assert.equal(entry.answer()[0], 1.2);
        assert.equal(entry.answer()[1], 3.4);

        entry.answer([3,3]);
        this.clock.tick(1000);
        assert.isTrue(spy.calledOnce);

        entry.answer([3,3]); // do not call on same values
        assert.isTrue(spy.calledOnce);
    });

    it('Should return a PhoneEntry', function () {
        questionJSON.datatype = constants.STRING;
        questionJSON.style = { raw: 'numeric' };

        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.PhoneEntry);
        assert.equal(entry.answer(), null);
        assert.equal(entry.templateType, 'numeric');

        entry.rawAnswer('1234');
        this.clock.tick(1000);
        assert.isTrue(spy.calledOnce);
        assert.equal(entry.answer(), '1234');

        entry.rawAnswer('abc'); // Invalid entry should not answer question
        assert.isTrue(spy.calledOnce);
        assert.isOk(entry.question.error());

        entry.rawAnswer('');
        assert.equal(entry.answer(), constants.NO_ANSWER);
    });

    it('Should return a AddressEntry', function () {
        questionJSON.datatype = constants.STRING;
        questionJSON.style = { raw: constants.ADDRESS };

        var entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.AddressEntry);
    });

    it('Should allow decimals in a PhoneEntry', function () {
        questionJSON.datatype = constants.STRING;
        questionJSON.style = { raw: 'numeric' };

        var entry = formUI.Question(questionJSON).entry;
        entry.rawAnswer('-123.4');
        assert.equal(entry.answer(), '-123.4');

        entry.rawAnswer('-+123');
        assert.isOk(entry.question.error());

        entry.rawAnswer('...123');
        assert.isOk(entry.question.error());
    });

    it('Should return ImageEntry', function () {
        var entry;
        questionJSON.datatype = constants.BINARY;
        questionJSON.control = constants.CONTROL_IMAGE_CHOOSE;

        entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.ImageEntry);
    });

    it('Should return AudioEntry', function () {
        var entry;
        questionJSON.datatype = constants.BINARY;
        questionJSON.control = constants.CONTROL_AUDIO_CAPTURE;

        entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.AudioEntry);
    });

    it('Should return VideoEntry', function () {
        var entry;
        questionJSON.datatype = constants.BINARY;
        questionJSON.control = constants.CONTROL_VIDEO_CAPTURE;

        entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.VideoEntry);
    });

    it('Should return SignatureEntry', function () {
        var entry;
        questionJSON.datatype = constants.BINARY;
        questionJSON.control = constants.CONTROL_IMAGE_CHOOSE;
        questionJSON.style = { raw: constants.SIGNATURE };

        entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.SignatureEntry);
    });

    it('Should return UnsupportedEntry when binary question has an unsupported control', function () {
        var entry;
        questionJSON.datatype = constants.BINARY;
        questionJSON.control = constants.CONTROL_UPLOAD;

        entry = formUI.Question(questionJSON).entry;
        assert.isTrue(entry instanceof entries.UnsupportedEntry);
    });

    describe('RenderDocumentEntry', function () {
        var csrfInput,
            entry,
            fetchStub,
            revokeStub;

        var pdfResponse = function () {
            return new Response(new Blob(['%PDF']), {status: 200});
        };

        var failureResponse = function (failed) {
            return new Response(
                JSON.stringify({error: "Some cases could not be rendered", failed: failed}),
                {status: 400, headers: {'Content-Type': 'application/json'}},
            );
        };

        const casesJSON = function (caseIds, answer = null) {
            return _.extend({}, questionJSON, {
                datatype: constants.INTENT,
                style: { raw: 'intent:print' },
                answer: answer,
                intent: {
                    id: 'print',
                    class: constants.RENDER_DOCUMENT,
                    extras: caseIds ? { case_ids: JSON.stringify(caseIds) } : {},
                },
            });
        };

        before(function () {
            initialPageData.registerUrl('render_document', '/render_document/');
            initialPageData.registerUrl('render_document_from_context', '/render_document_from_context/');
            csrfInput = document.createElement('input');
            csrfInput.id = 'csrfTokenContainer';
            csrfInput.value = 'token';
            document.body.appendChild(csrfInput);
        });

        after(function () {
            csrfInput.remove();
        });

        beforeEach(function () {
            entry = formUI.Question(casesJSON(['a', 'b', 'c'])).entry;
            fetchStub = sinon.stub(window, 'fetch');
            sinon.stub(URL, 'createObjectURL').returns('blob:pdf');
            revokeStub = sinon.stub(URL, 'revokeObjectURL');
            sinon.stub(window.console, 'error');
        });

        afterEach(function () {
            sinon.restore();
        });

        it('Should link to the PDF and set the answer to its cases', async function () {
            assert.isTrue(entry.question.isIntent);
            assert.equal(entry.templateType, 'fetch_value');
            fetchStub.resolves(pdfResponse());

            await entry.onClickGenerate();
            this.clock.tick(1000);

            assert.equal(fetchStub.firstCall.args[0], '/render_document/');
            assert.deepEqual(JSON.parse(fetchStub.firstCall.args[1].body).case_ids, ['a', 'b', 'c']);
            assert.equal(entry.pdfUrl(), 'blob:pdf');
            assert.equal(entry.answer(), 'a b c');
            assert.isTrue(spy.calledOnce);
            assert.isNull(entry.failure());
            assert.isFalse(entry.isLoading());
        });

        it('Should send the login-as user', async function () {
            sinon.stub(UsersModels, 'getCurrentUser').returns({restoreAs: 'worker'});
            entry = formUI.Question(casesJSON(['a', 'b', 'c'])).entry;
            fetchStub.resolves(pdfResponse());

            await entry.onClickGenerate();

            assert.equal(JSON.parse(fetchStub.firstCall.args[1].body).restore_as, 'worker');
        });

        it('Should send a null login-as user if there is none', async function () {
            sinon.stub(UsersModels, 'getCurrentUser').returns({restoreAs: null});
            entry = formUI.Question(casesJSON(['a', 'b', 'c'])).entry;
            fetchStub.resolves(pdfResponse());

            await entry.onClickGenerate();

            assert.isNull(JSON.parse(fetchStub.firstCall.args[1].body).restore_as);
        });

        it('Should list failed cases and offer to generate the remaining ones', async function () {
            const failed = [{case_id: 'b', name: 'Bob', reason: 'Missing property'}];
            fetchStub.resolves(failureResponse(failed));

            await entry.onClickGenerate();
            this.clock.tick(1000);

            assert.equal(entry.failure().error, "Some cases could not be rendered");
            assert.deepEqual(entry.failure().failed, failed);
            assert.isTrue(entry.hasFailureDetails());
            assert.isTrue(entry.canGeneratePartial());
            assert.isNull(entry.pdfUrl());
            assert.isNull(entry.answer());
            assert.isFalse(spy.called);
        });

        it('Should not offer to generate the remaining cases when every case failed', async function () {
            entry = formUI.Question(casesJSON(['a', 'b', 'a'])).entry;
            fetchStub.resolves(failureResponse([
                {case_id: 'a', name: '', reason: 'Not found'},
                {case_id: 'b', name: 'Bob', reason: 'Missing property'},
            ]));

            await entry.onClickGenerate();

            assert.isTrue(entry.hasFailureDetails());
            assert.isFalse(entry.canGeneratePartial());
        });

        it('Should generate the remaining cases and set the answer to them', async function () {
            entry = formUI.Question(casesJSON(['a', 'b', 'c', 'a'])).entry;
            fetchStub.onFirstCall().resolves(failureResponse([
                {case_id: 'b', name: 'Bob', reason: 'Missing property'},
            ]));
            fetchStub.onSecondCall().resolves(pdfResponse());

            await entry.onClickGenerate();
            await entry.onClickGeneratePartial();
            this.clock.tick(1000);

            assert.equal(fetchStub.secondCall.args[0], '/render_document/');
            assert.deepEqual(JSON.parse(fetchStub.secondCall.args[1].body).case_ids, ['a', 'c']);
            assert.equal(entry.answer(), 'a c');
            assert.isTrue(spy.calledOnce);
            assert.equal(entry.pdfUrl(), 'blob:pdf');
            assert.isNull(entry.failure());
            assert.isFalse(revokeStub.called);
        });

        it('Should forget the failures when the modal is closed', async function () {
            fetchStub.resolves(failureResponse([{case_id: 'b', name: 'Bob', reason: 'Missing property'}]));

            await entry.onClickGenerate();
            entry.onFailureDetailsHidden();

            assert.isNull(entry.failure());
            assert.isFalse(entry.hasFailureDetails());
            assert.isNull(entry.pdfUrl());
        });

        it('Should keep the PDF and answer when the extra is unchanged', async function () {
            const form = formUI.Form({tree: [casesJSON(['a', 'b'])]});
            entry = form.children()[0].children()[0].entry;
            fetchStub.resolves(pdfResponse());

            await entry.onClickGenerate();
            form.fromJS({children: [casesJSON(['a', 'b'], 'a b')]});
            this.clock.tick(1000);

            assert.equal(entry.pdfUrl(), 'blob:pdf');
            assert.equal(entry.answer(), 'a b');
        });

        it('Should drop the PDF and clear the answer when the extra changes', async function () {
            const form = formUI.Form({tree: [casesJSON(['a', 'b'])]});
            entry = form.children()[0].children()[0].entry;
            fetchStub.resolves(pdfResponse());

            await entry.onClickGenerate();
            form.fromJS({children: [casesJSON(['a', 'b'], 'a b')]});
            // The server does not know yet that the answer is outdated
            form.fromJS({children: [casesJSON(['x', 'y'], 'a b')]});
            this.clock.tick(1000);

            assert.isNull(entry.pdfUrl());
            assert.isTrue(revokeStub.calledOnceWith('blob:pdf'));
            assert.isNull(entry.answer());
            assert.isNull(spy.lastCall.args[1].answer());
        });

        it('Should drop a partial PDF and its answer when the extra changes to the same cases', async function () {
            fetchStub.onFirstCall().resolves(failureResponse([
                {case_id: 'b', name: 'Bob', reason: 'Missing property'},
            ]));
            fetchStub.onSecondCall().resolves(pdfResponse());

            await entry.onClickGenerate();
            await entry.onClickGeneratePartial();
            assert.equal(entry.answer(), 'a c');
            entry.question.fromJS(casesJSON(['a', 'c'], 'a c'));
            this.clock.tick(1000);

            assert.isNull(entry.pdfUrl());
            assert.isNull(entry.answer());
        });

        it('Should discard the PDF when the extra changes during the request', async function () {
            fetchStub.resolves(pdfResponse());

            const request = entry.onClickGenerate();
            entry.question.fromJS(casesJSON(['x', 'y']));
            await request;

            assert.isNull(entry.pdfUrl());
            assert.isNull(entry.answer());
            assert.isFalse(entry.isLoading());
        });

        it('Should discard a partial PDF when the extra changes during the request', async function () {
            fetchStub.onFirstCall().resolves(failureResponse([
                {case_id: 'b', name: 'Bob', reason: 'Missing property'},
            ]));
            fetchStub.onSecondCall().resolves(pdfResponse());

            await entry.onClickGenerate();
            const request = entry.onClickGeneratePartial();
            entry.question.fromJS(casesJSON(['x', 'y']));
            await request;

            assert.isNull(entry.pdfUrl());
            assert.isNull(entry.answer());
        });

        it('Should send no cases when the extra is missing', async function () {
            entry = formUI.Question(casesJSON(null)).entry;
            fetchStub.resolves(failureResponse([]));

            await entry.onClickGenerate();

            assert.deepEqual(JSON.parse(fetchStub.firstCall.args[1].body).case_ids, []);
        });

        it('Should clear the failure when the extra changes', async function () {
            fetchStub.resolves(failureResponse([{case_id: 'b', name: 'Bob', reason: 'Missing property'}]));

            await entry.onClickGenerate();
            assert.isTrue(entry.hasFailureDetails());
            entry.question.fromJS(casesJSON(['x', 'y']));

            assert.isNull(entry.failure());
            assert.isFalse(entry.hasFailureDetails());
        });

        it('Should discard the failure when the extra changes during the request', async function () {
            fetchStub.resolves(failureResponse([{case_id: 'b', name: 'Bob', reason: 'Missing property'}]));

            const request = entry.onClickGenerate();
            entry.question.fromJS(casesJSON(['x', 'y']));
            await request;

            assert.isNull(entry.failure());
            assert.isFalse(entry.isLoading());
        });

        it('Should send an extra that is not JSON as is, for the server to reject', async function () {
            const json = casesJSON(null);
            json.intent.extras.case_ids = 'a b';
            entry = formUI.Question(json).entry;
            fetchStub.resolves(failureResponse([]));

            await entry.onClickGenerate();

            assert.equal(JSON.parse(fetchStub.firstCall.args[1].body).case_ids, 'a b');
            assert.isNotNull(entry.failure());
            assert.isFalse(entry.canGeneratePartial());
        });

        it('Should take the labels from the extras and keep the PDF when they change', async function () {
            const json = casesJSON(['a', 'b']);
            assert.isUndefined(entry.downloadLabel());
            assert.isUndefined(entry.generateRemainingLabel());

            _.extend(json.intent.extras, {download_label: 'Open letters', generate_remaining_label: 'Skip them'});
            entry = formUI.Question(json).entry;
            fetchStub.resolves(pdfResponse());
            await entry.onClickGenerate();
            assert.equal(entry.downloadLabel(), 'Open letters');
            assert.equal(entry.generateRemainingLabel(), 'Skip them');

            const newJSON = casesJSON(['a', 'b'], 'a b');
            newJSON.intent.extras.download_label = 'Open 2 letters';
            entry.question.fromJS(newJSON);
            this.clock.tick(1000);

            assert.equal(entry.downloadLabel(), 'Open 2 letters');
            assert.equal(entry.pdfUrl(), 'blob:pdf');
            assert.equal(entry.answer(), 'a b');
        });

        it('Should show the error inline for request-level errors', async function () {
            fetchStub.resolves(failureResponse([]));

            await entry.onClickGenerate();

            assert.equal(entry.failure().error, "Some cases could not be rendered");
            assert.isFalse(entry.hasFailureDetails());
            assert.isFalse(entry.canGeneratePartial());
        });

        it('Should show a generic message for a non-JSON failure', async function () {
            fetchStub.resolves(new Response('Server Error', {status: 500}));

            await entry.onClickGenerate();

            assert.equal(entry.failure().error, "Generation Failed");
            assert.isFalse(entry.hasFailureDetails());
            assert.isNull(entry.pdfUrl());
            assert.isNull(entry.answer());
        });

        it('Should show a generic message for a 400 without JSON', async function () {
            fetchStub.resolves(new Response('Bad Request', {status: 400}));

            await entry.onClickGenerate();

            assert.equal(entry.failure().error, "Generation Failed");
            assert.isFalse(entry.hasFailureDetails());
        });

        describe('render-document-context callout', function () {
            const context = '{"document_template_slug": "welcome", "first_name": "Alice"}';

            var calloutJSON = function (contextExtra) {
                return _.extend({}, questionJSON, {
                    datatype: constants.INTENT,
                    style: { raw: 'intent:print' },
                    answer: null,
                    intent: {
                        id: 'print',
                        class: constants.RENDER_DOCUMENT_CONTEXT,
                        extras: { context: contextExtra },
                    },
                });
            };

            it('Should post the context extra and leave the answer unset', async function () {
                const question = formUI.Question(calloutJSON(context));
                entry = question.entry;
                fetchStub.resolves(pdfResponse());

                await entry.onClickGenerate();

                assert.isTrue(question.isIntent);
                assert.equal(entry.templateType, 'fetch_value');
                assert.equal(fetchStub.firstCall.args[0], '/render_document_from_context/');
                assert.equal(fetchStub.firstCall.args[1].body, context);
                assert.equal(entry.pdfUrl(), 'blob:pdf');
                assert.isNull(entry.answer());
                assert.isFalse(spy.called);
            });

            it('Should drop the PDF when the context changes', async function () {
                const question = formUI.Question(calloutJSON(context));
                entry = question.entry;
                fetchStub.resolves(pdfResponse());

                await entry.onClickGenerate();
                question.fromJS(calloutJSON('{"document_template_slug": "welcome", "first_name": "Bob"}'));

                assert.isNull(entry.pdfUrl());
                assert.isTrue(revokeStub.calledOnceWith('blob:pdf'));
            });

            it('Should keep the PDF when the context is unchanged', async function () {
                const question = formUI.Question(calloutJSON(context));
                entry = question.entry;
                fetchStub.resolves(pdfResponse());

                await entry.onClickGenerate();
                question.fromJS(calloutJSON(context));

                assert.equal(entry.pdfUrl(), 'blob:pdf');
            });

            it('Should not offer a partial PDF', async function () {
                entry = formUI.Question(calloutJSON(context)).entry;
                fetchStub.resolves(failureResponse([{case_id: 'b', name: 'Bob', reason: 'Missing property'}]));

                await entry.onClickGenerate();
                entry.onClickGeneratePartial();

                assert.isTrue(entry.hasFailureDetails());
                assert.isFalse(entry.canGeneratePartial());
                assert.isTrue(fetchStub.calledOnce);
            });

            it('Should not use a callout of another class', function () {
                const json = calloutJSON(context);
                json.intent.class = 'org.example.OTHER';
                const question = formUI.Question(json);

                assert.notEqual(question.entry.templateType, 'fetch_value');
            });
        });
    });
});
