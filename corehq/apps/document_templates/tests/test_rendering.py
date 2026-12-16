import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.platypus import ListFlowable, PageBreak, Paragraph, Table

from corehq.apps.document_templates.models import Area
from corehq.apps.document_templates.rendering import (
    FONT,
    MYANMAR_BOLD_FONT,
    MYANMAR_FONT,
    DocumentRenderError,
    MAX_AREA_LENGTH,
    MAX_RENDERED_LENGTH,
    Document,
    ImageContent,
    MarkdownContent,
    get_area_definitions,
    _markdown_to_flowables,
    _register_fonts,
    _markdown_to_html,
    _parse_variable_names,
    get_area_names,
    generate_document,
    get_variable_names,
    render_pdf,
)

from .utils import make_image

VALUES = {'header': '', 'address': '', 'body': '', 'footer': ''}


def _areas(values):
    return {name: Area(value=value) for name, value in values.items()}


def _generate(values, context):
    document = generate_document(_areas(values), context)
    return {name: content.text for name, content in document.areas.items()}


def test_get_area_names():
    assert get_area_names() == ['header', 'address', 'body', 'footer']


def test_only_the_body_flows_over_pages():
    assert [area.name for area in get_area_definitions() if not area.is_fixed] == ['body']


@pytest.mark.parametrize('text, expected', [
    ('', []),
    ('no variables here', []),
    ('{{ b }} {{ a }}', ['b', 'a']),
    ('{{ a }} {{ b }} {{ a }}', ['a', 'b']),
    ('{{ a | safe }} {{ b | default("x") }}', ['a', 'b']),
    ('{% for item in items %}{{ item }} {{ other }}{% endfor %}', ['items', 'other']),
    ('{% set x = 1 %}{{ x }} {{ y }}', ['y']),
    ('{% if a %}{{ b }}{% endif %}', ['a', 'b']),
])
def test_parse_variable_names(text, expected):
    assert _parse_variable_names(text) == expected


@pytest.mark.parametrize('value, expected', [
    ('', ''),
    ('**bold**', '<p><strong>bold</strong></p>'),
    ('line one\nline two', '<p>line one<br />\nline two</p>'),
    ('Dear {{ first_name }}', '<p>Dear {{ first_name }}</p>'),
    ('{{ x | default("a") }}', '<p>{{ x | default("a") }}</p>'),
    ('<script>alert(1)</script>', '<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>'),
    ('<!-- comment -->', '<p>&lt;!-- comment --&gt;</p>'),
    ('a <ul><li>x</li></ul>', '<p>a &lt;ul&gt;&lt;li&gt;x&lt;/li&gt;&lt;/ul&gt;</p>'),
])
def test_markdown_to_html_escapes_html(value, expected):
    assert _markdown_to_html(value) == expected


def test_variable_names_lists_variables_used_in_areas():
    area_values = {**VALUES, 'address': '{{ name }}\n{{ street }}', 'body': 'Dear {{ name }}'}
    assert get_variable_names(_areas(area_values)) == ['name', 'street']


def test_variable_names_is_empty_without_variables():
    assert get_variable_names(_areas(VALUES)) == []


def test_variable_names_reports_a_syntax_error():
    with pytest.raises(DocumentRenderError, match='syntax error in body, line 1'):
        get_variable_names(_areas({**VALUES, 'body': '{% if %}'}))


def test_generate_document_fills_in_the_context():
    area_values = {**VALUES, 'address': '{{ name }}', 'body': 'Dear {{ name }}'}
    rendered = _generate(area_values, {'name': 'Ada'})
    assert rendered == {**VALUES, 'address': 'Ada', 'body': 'Dear Ada'}


@pytest.mark.parametrize('value, expected', [
    ('**x**', r'\*\*x\*\*'),
    ('<script>x</script>', '&lt;script&gt;x&lt;/script&gt;'),
    ('[a](http://b.test)', r'\[a\]\(http://b\.test\)'),
    ('# not a heading', r'\# not a heading'),
])
def test_generate_document_makes_context_values_literal(value, expected):
    rendered = _generate({**VALUES, 'body': '{{ name }}'}, {'name': value})
    assert rendered['body'] == expected


def test_generate_document_keeps_authors_markdown():
    rendered = _generate({**VALUES, 'body': '**Dear** {{ name }}'}, {'name': 'Ada'})
    assert rendered['body'] == '**Dear** Ada'


def test_generate_document_requires_every_variable():
    with pytest.raises(DocumentRenderError, match="body: 'name' is undefined"):
        _generate({**VALUES, 'body': '{{ name }}'}, {})


def test_generate_document_is_sandboxed():
    with pytest.raises(DocumentRenderError, match='Range too big'):
        _generate({**VALUES, 'body': '{{ range(1000000) | list | length }}'}, {})


def test_generate_document_rejects_a_long_area():
    with pytest.raises(DocumentRenderError, match='body is too long'):
        _generate({**VALUES, 'body': 'x' * (MAX_AREA_LENGTH + 1)}, {})


def test_generate_document_rejects_a_long_result():
    with pytest.raises(DocumentRenderError, match='too long once rendered'):
        _generate({**VALUES, 'body': f"{{{{ 'x' * {MAX_RENDERED_LENGTH + 1} }}}}"}, {})


def test_variable_names_rejects_a_long_area():
    with pytest.raises(DocumentRenderError, match='body is too long'):
        get_variable_names(_areas({**VALUES, 'body': 'x' * (MAX_AREA_LENGTH + 1)}))


def test_generate_document_reports_a_syntax_error():
    with pytest.raises(DocumentRenderError, match='syntax error in footer, line 1'):
        _generate({**VALUES, 'footer': '{% if %}'}, {})


@pytest.mark.parametrize('value, expected', [
    ('__underlined__', '<p><u>underlined</u></p>'),
    ('~~struck~~', '<p><strike>struck</strike></p>'),
    ('**bold** and *italic*', '<p><strong>bold</strong> and <em>italic</em></p>'),
    ('__a *b* c__', '<p><u>a <em>b</em> c</u></p>'),
    ('**__both__**', '<p><strong><u>both</u></strong></p>'),
    ('~~__both__~~', '<p><strike><u>both</u></strike></p>'),
    ('snake__case__name', '<p>snake__case__name</p>'),
    ('`__code__`', '<p><code>__code__</code></p>'),
    ('a\\__b__', '<p>a__b__</p>'),
])
def test_markdown_underline_and_strike(value, expected):
    assert _markdown_to_html(value) == expected


def test_markdown_underline_mangles_dunder_names_in_values():
    # __word__ is underlined, so such names cannot be used in a value
    html = _markdown_to_html("{{ ''.__class__.__mro__ }}")
    assert html == "<p>{{ ''.<u>class</u>.<u>mro</u> }}</p>"


def _markups(flowables):
    return [flowable.text for flowable in flowables]


@pytest.mark.parametrize('markdown_text, expected', [
    ('plain', ['plain']),
    ('**b** *i*', ['<b>b</b> <i>i</i>']),
    ('__u__ ~~s~~', ['<u>u</u> <strike>s</strike>']),
    ('line one\nline two', ['line one<br/> line two']),
    ('a < b & c', ['a &lt; b &amp; c']),
    ('`code`', ['<font name="Courier">code</font>']),
    ('[link](https://a.test)', ['<a href="https://a.test" color="#0b57d0">link</a>']),
    ('[mail](mailto:a@b.test)', ['<a href="mailto:a@b.test" color="#0b57d0">mail</a>']),
    ('[link](javascript:alert(1))', ['link']),
    ('[link](relative/path)', ['link']),
    ('one\n\ntwo', ['one', 'two']),
    ('# Title', ['Title']),
    ('> quoted', ['quoted']),
    ('<b>x</b>', ['&lt;b&gt;x&lt;/b&gt;']),
    ('a [[blank:3]] b', ['a <u>&nbsp;&nbsp;&nbsp;</u> b']),
    ('[[blank]]', [f'<u>{"&nbsp;" * 20}</u>']),
    ('[[blank:999]]', [f'<u>{"&nbsp;" * 100}</u>']),
    ('[[blank:x]] [[blanks]]', ['[[blank:x]] [[blanks]]']),
    ('', []),
])
def test_markdown_to_flowables_paragraphs(markdown_text, expected):
    flowables = _markdown_to_flowables(markdown_text)
    assert all(isinstance(flowable, Paragraph) for flowable in flowables)
    assert _markups(flowables) == expected


@pytest.mark.parametrize('markdown_text, style_name', [
    ('# One', 'Heading1'),
    ('## Two', 'Heading2'),
    ('###### Six', 'Heading3'),
    ('> quoted', 'quote'),
])
def test_markdown_to_flowables_styles(markdown_text, style_name):
    assert _markdown_to_flowables(markdown_text)[0].style.name == style_name


@pytest.mark.parametrize('markdown_text, bullet_type, items', [
    ('- a\n- **b**', 'bullet', ['a', '<b>b</b>']),
    ('1. a\n2. b', '1', ['a', 'b']),
])
def test_markdown_to_flowables_lists(markdown_text, bullet_type, items):
    [flowable] = _markdown_to_flowables(markdown_text)
    assert isinstance(flowable, ListFlowable)
    assert flowable._flowables[0].__class__.__name__ == 'ListItem'
    assert flowable._bulletType == bullet_type
    assert [item._flowables[0].text for item in flowable._flowables] == items


TABLE = '| a | **b** |\n|---|---|\n| 1 | 2 |\n| 3 |'


def test_markdown_to_flowables_table():
    [table] = _markdown_to_flowables(TABLE)
    assert isinstance(table, Table)
    assert [[cell.text for cell in row] for row in table._cellvalues] == [['a', '<b>b</b>'], ['1', '2'], ['3', '']]
    assert [cell.style.name for cell in table._cellvalues[0]] == ['table_header'] * 2
    assert table._cellvalues[1][0].style.name == 'BodyText'


def test_render_pdf_lays_out_a_table():
    assert render_pdf([_document(body=TABLE)]).startswith(b'%PDF')


def _document(**areas):
    """Areas given as text are markdown"""
    return Document({
        name: MarkdownContent(area) if isinstance(area, str) else area
        for name, area in {**VALUES, **areas}.items()
    })


def test_render_pdf_returns_a_pdf():
    assert render_pdf([_document(body='Hello')]).startswith(b'%PDF')


def test_render_pdf_embeds_latin_and_myanmar_fonts():
    pdf = render_pdf([_document(header='# ¡Hola, señor!', body='**မင်္ဂလာပါ** _ok_')])
    for font in [b'NunitoSans-Bold', b'NunitoSans-Italic', b'NotoSansMyanmar-Bold']:
        assert b'+' + font in pdf


@pytest.mark.parametrize('markdown_text, expected', [
    ('plain *it* **bo** ***bi***', [
        ('NunitoSans', 'plain '), ('NunitoSans-Italic', 'it'), ('NunitoSans', ' '),
        ('NunitoSans-Bold', 'bo'), ('NunitoSans', ' '), ('NunitoSans-BoldItalic', 'bi'),
    ]),
    ('ok မြန်မာ ok', [('NunitoSans', 'ok '), ('NotoSansMyanmar', 'မြန်မာ'), ('NunitoSans', ' ok')]),
    ('*မြန်မာ*', [('NotoSansMyanmar', 'မြန်မာ')]),  # no italic Burmese
    ('**မြန်မာ**', [('NotoSansMyanmar-Bold', 'မြန်မာ')]),
    ('# မြန်မာ ok', [('NotoSansMyanmar-Bold', 'မြန်မာ'), ('NunitoSans-Bold', ' ok')]),
    ('`မြန်မာ`', [('NotoSansMyanmar', 'မြန်မာ')]),
    ('မြန်\u200bမာ', [('NotoSansMyanmar', 'မြန်\u200bမာ')]),
])
def test_paragraph_fonts(markdown_text, expected):
    [paragraph] = _markdown_to_flowables(markdown_text)
    assert [(frag.fontName, frag.text) for frag in paragraph.frags] == expected


def test_table_header_myanmar_is_bold():
    [table] = _markdown_to_flowables('| မြန်မာ |\n|---|\n| မြန်မာ |')
    assert [row[0].frags[0].fontName for row in table._cellvalues] == [MYANMAR_BOLD_FONT, MYANMAR_FONT]


@pytest.mark.parametrize('font', [FONT, 'NunitoSans-Bold', 'NunitoSans-Italic', 'NunitoSans-BoldItalic'])
def test_latin_fonts_cover_spanish_and_haitian_creole(font):
    _register_fonts()
    glyphs = pdfmetrics.getFont(font).face.charToGlyph
    assert [char for char in 'áéíóúüñÁÉÍÓÚÜÑ¿¡èòàÈÒÀ‘’“”–—€' if ord(char) not in glyphs] == []


def test_myanmar_fonts_are_shaped():
    # ReportLab silently renders unshaped text if uharfbuzz cannot be imported
    _register_fonts()
    assert pdfmetrics.getFont(MYANMAR_FONT).isShaped
    assert pdfmetrics.getFont(MYANMAR_BOLD_FONT).isShaped


@pytest.mark.parametrize('area', [
    Area(type='unknown', value='x'),
    Area(type='image', value='a-key'),  # images not loaded
])
def test_generate_document_rejects_an_area_it_cannot_render(area):
    with pytest.raises(TypeError, match='body: an area of type'):
        generate_document({**_areas(VALUES), 'body': area}, {})


def test_render_pdf_starts_each_document_on_a_new_page():
    one = render_pdf([_document(body='Hello')])
    two = render_pdf([_document(body='Hello'), _document(body='World')])
    assert two.count(b'/Type /Page\n') == one.count(b'/Type /Page\n') + 1


def test_blank_is_underlined():
    [paragraph] = _markdown_to_flowables('a [[blank:5]] b')
    paragraph.wrap(400, 100)
    frags = paragraph.blPara.lines[0].words
    assert [frag.text for frag in frags if frag.us_lines] == ['\xa0'] * 5


@pytest.mark.parametrize('markdown_text, expected', [
    ('a\n\n[[page break]]\n\nb', [Paragraph, PageBreak, Paragraph]),
    ('a\n[[page break]]\nb', [Paragraph, PageBreak, Paragraph]),
    ('a\n  [[page break]]  \nb', [Paragraph, PageBreak, Paragraph]),
    ('a\n[[page break]]\n[[page break]]\nb', [Paragraph, PageBreak, PageBreak, Paragraph]),
    ('[[page break]]\nb', [PageBreak, Paragraph]),
    ('a [[page break]] b', [Paragraph]),
    ('a\n[[Page Break]]\nb', [Paragraph]),
])
def test_markdown_to_flowables_page_break(markdown_text, expected):
    assert [type(flowable) for flowable in _markdown_to_flowables(markdown_text)] == expected


def test_page_break_in_a_context_value_is_text():
    document = generate_document(_areas({**VALUES, 'body': 'a\n{{ value }}\nb'}), {'value': '[[page break]]'})
    flowables = document.areas['body'].flowables(400, 400, 'LEFT')
    assert [type(flowable) for flowable in flowables] == [Paragraph]
    assert '[[page break]]' in flowables[0].text


@pytest.mark.parametrize('breaks, pages', [(1, 2), (2, 3)])
def test_render_pdf_breaks_the_body_onto_a_new_page(breaks, pages):
    body = '\n'.join(['a', *['[[page break]]'] * breaks, 'b'])
    assert render_pdf([_document(body=body)]).count(b'/Type /Page\n') == pages


@pytest.mark.parametrize('area_name', ['header', 'address', 'footer'])
def test_generate_document_rejects_a_page_break_in_a_fixed_area(area_name):
    with pytest.raises(DocumentRenderError, match=f'{area_name} cannot have a page break'):
        _generate({**VALUES, area_name: 'a\n[[page break]]\nb'}, {})


LONG_TEXT = '\n\n'.join(['paragraph'] * 200)


@pytest.mark.parametrize('area_name', ['header', 'address', 'footer'])
def test_generate_document_rejects_an_overflowing_fixed_area(area_name):
    with pytest.raises(DocumentRenderError, match=f'{area_name} does not fit its area'):
        _generate({**VALUES, area_name: LONG_TEXT}, {})


@pytest.mark.parametrize('area_name', ['header', 'address', 'footer'])
def test_generate_document_rejects_a_single_paragraph_taller_than_a_fixed_area(area_name):
    with pytest.raises(DocumentRenderError, match=f'{area_name} does not fit its area'):
        _generate({**VALUES, area_name: 'word ' * 2000}, {})


def test_generate_document_accepts_fixed_areas_that_fit():
    _generate({**VALUES, 'header': 'Clinic', 'address': 'Ada\n1 Main St\nTown', 'footer': 'Page'}, {})


def test_generate_document_accepts_a_long_body():
    _generate({**VALUES, 'body': LONG_TEXT}, {})


def test_render_pdf_flows_the_body_over_pages():
    short = render_pdf([_document(body='paragraph')])
    long = render_pdf([_document(body=LONG_TEXT)])
    assert long.count(b'/Type /Page\n') > short.count(b'/Type /Page\n')


def test_generate_document_keeps_images():
    image = _image(make_image())
    document = generate_document({**_areas(VALUES), 'body': image}, {})
    assert document.areas['body'] is image


@pytest.mark.parametrize('area', [
    Area(type='image', value='{{ name }}'),
    ImageContent(b'{{ name }}', (1, 1)),
])
def test_variable_names_ignores_other_area_types(area):
    assert get_variable_names({**_areas(VALUES), 'body': area}) == []


def _image(data):
    return ImageContent.from_data(data)


def _image_flowable(data, width, height, alignment):
    [flowable] = _image(data).flowables(width, height, alignment)
    return flowable


def test_image_content_reads_the_size():
    assert _image(make_image(size=(10, 20))).size == (10, 20)


def test_image_content_rejects_an_image_that_cannot_be_read():
    with pytest.raises(DocumentRenderError, match='The image cannot be read'):
        _image(b'not an image')


@pytest.mark.parametrize('image_size, frame, expected', [
    ((100, 50), (504, 72), (100, 50)),  # never scaled up
    ((2000, 100), (504, 72), (504, 25.2)),  # too wide
    ((100, 1000), (504, 72), (7.2, 72)),  # too tall
    ((4000, 4000), (504, 612), (504, 504)),
])
def test_image_is_scaled_down_to_fit_keeping_its_ratio(image_size, frame, expected):
    flowable = _image_flowable(make_image(size=image_size), *frame, 'LEFT')
    assert (round(flowable.drawWidth, 1), round(flowable.drawHeight, 1)) == expected


@pytest.mark.parametrize('alignment', ['LEFT', 'CENTER'])
def test_image_is_aligned(alignment):
    assert _image_flowable(make_image(), 504, 72, alignment).hAlign == alignment


@pytest.mark.parametrize('area_name', list(VALUES))
def test_render_pdf_draws_an_image_in_any_area(area_name):
    pdf = render_pdf([_document(**{area_name: _image(make_image())})])
    assert b'/Subtype /Image' in pdf


@pytest.mark.parametrize('area_name', list(VALUES))
def test_render_pdf_fits_an_image_that_is_larger_than_the_area(area_name):
    render_pdf([_document(**{area_name: _image(make_image(size=(4000, 4000)))})])


@pytest.mark.parametrize('area_name', ['header', 'address', 'footer'])
@pytest.mark.parametrize('image_size', [(504, 72), (504, 90), (4000, 4000)])
def test_generate_document_accepts_an_image_as_large_as_or_larger_than_a_fixed_area(area_name, image_size):
    generate_document({**_areas(VALUES), area_name: _image(make_image(size=image_size))}, {})


def test_render_pdf_moves_a_body_image_that_does_not_fit_below_the_address_to_the_next_page():
    small = render_pdf([_document(body=_image(make_image(size=(100, 50))))])
    tall = render_pdf([_document(body=_image(make_image(size=(100, 4000))))])
    assert small.count(b'/Type /Page\n') == 1
    assert tall.count(b'/Type /Page\n') == 2


def test_generate_document_renders_markdown_around_an_image():
    areas = {**_areas(VALUES), 'header': _image(make_image()), 'body': Area(value='Dear {{ name }}')}
    document = generate_document(areas, {'name': 'Ada'})
    assert document.areas['header'] is areas['header']
    assert document.areas['body'] == MarkdownContent('Dear Ada')
    assert b'/Subtype /Image' in render_pdf([document])


def test_render_pdf_leaves_a_missing_area_blank():
    document = _document()
    del document.areas['header']
    assert render_pdf([document]).startswith(b'%PDF')
