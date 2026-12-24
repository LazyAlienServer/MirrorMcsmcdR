import json
from types import SimpleNamespace
from typing import Optional
from urllib.parse import quote_plus, urlencode

import pytest

from mirror_mcsmcdr.server.backend.mcsm import MCSManagerProxyError

# quote_plus changes "+", "/" and "=", so the raw and encoded forms differ.
APIKEY = "k3y+s3cr/et=42"
QUERY = urlencode({"uuid": "u1", "remote_uuid": "r1", "apikey": APIKEY})
URL = f"http://panel.local/api/protected_instance/open?{QUERY}"


def make_error(body: str, status_code: int = 500, apikey: Optional[str] = APIKEY) -> MCSManagerProxyError:
    return MCSManagerProxyError(SimpleNamespace(text=body, url=URL, status_code=status_code), apikey)


@pytest.mark.parametrize("body, detail", [
    ({"status": 500, "error": "instance not found"}, "instance not found"),
    ({"status": 403, "data": "permission denied"}, "permission denied"),
])
def test_json_detail(body, detail):
    error = make_error(json.dumps(body), 403)
    assert error.detail == detail
    assert error.status_code == 403
    assert str(error) == f"[403] {detail}"


def test_html_page_becomes_one_line_excerpt():
    page = "<html>\r\n<head><title>502 Bad Gateway</title></head>\n<body>\n" + "x" * 500 + "\n</body></html>"
    error = make_error(page, 502)
    assert len(error.detail) <= 256
    assert "\n" not in error.detail and "\r" not in error.detail
    assert error.detail.startswith("<html> <head><title>502 Bad Gateway</title></head>")
    assert str(error) == f"[502] {error.detail}"


def leaked(error: MCSManagerProxyError) -> list[str]:
    secrets = [APIKEY, quote_plus(APIKEY), QUERY, APIKEY[:4], quote_plus(APIKEY)[:4]]
    return [secret for secret in secrets if secret in error.detail or secret in str(error)]


@pytest.mark.parametrize("body", [
    json.dumps({"error": f"bad apikey {APIKEY}"}),
    json.dumps({"error": f"bad request {URL}"}),
    json.dumps({"data": {"apikey": APIKEY}}),
    f"<html><body>Forbidden: {quote_plus(APIKEY)}</body></html>",
    f"<html><body>GET {URL} failed</body></html>",
    # The key straddles the 256-character excerpt: it must be redacted before the cut, or a part of it would remain.
    "<html>" + "x" * 245 + APIKEY + "</html>",
])
def test_apikey_never_leaks(body):
    assert leaked(make_error(body)) == []
