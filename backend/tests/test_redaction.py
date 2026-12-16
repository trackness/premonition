import pytest

from app.logging import redact_query, redact_url


@pytest.mark.parametrize(
    ("query", "redacted"),
    [
        ("code=abc&state=xyz", "code=REDACTED&state=REDACTED"),
        ("next=%2Fsettings&code=abc", "next=%2Fsettings&code=REDACTED"),
        (
            "session_state=s&id_token=i&access_token=a&refresh_token=r&client_secret=c",
            "session_state=REDACTED&id_token=REDACTED&access_token=REDACTED&refresh_token=REDACTED&client_secret=REDACTED",
        ),
        (
            "AWSAccessKeyId=a&Signature=b&sig=c&X-Goog-Signature=d&X-Amz-Signature=e&X-Amz-Credential=f&X-Amz-Security-Token=g",
            "AWSAccessKeyId=REDACTED&Signature=REDACTED&sig=REDACTED&X-Goog-Signature=REDACTED&X-Amz-Signature=REDACTED&X-Amz-Credential=REDACTED&X-Amz-Security-Token=REDACTED",
        ),
        ("co%64e=abc", "co%64e=REDACTED"),
        ("code", "code"),
        ("codes=1&mode=dark", "codes=1&mode=dark"),
        ("", ""),
    ],
)
def test_redact_query(query, redacted):
    assert redact_query(query) == redacted


def test_redact_url_keeps_the_path_and_the_order():
    assert (
        redact_url("/auth/callback?state=s&code=c&next=/")
        == "/auth/callback?state=REDACTED&code=REDACTED&next=/"
    )
    assert redact_url("https://idp.test/a%20token") == "https://idp.test/a%20token"


@pytest.mark.parametrize(
    "url",
    ["/x%3Fcode=abc&keep=1", "/x%3fcode%3Dabc%26keep%3D1", "/x%3Fcode=abc?keep=1"],
)
def test_redact_url_finds_parameters_after_an_encoded_question_mark(url):
    assert redact_url(url).startswith("/x?code=REDACTED")
    assert redact_url(url).endswith("keep=1")
