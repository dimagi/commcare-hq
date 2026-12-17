from corehq.apps.reports.standard.users.reports import _html_list


def test_html_list_escapes_key():
    unsafe_key = 'user data: <img src=x onerror=alert(1)>'
    html = _html_list({unsafe_key: 'v'})
    assert "<li>user data: &lt;img src=x onerror=alert(1)&gt;: v</li>" in html
