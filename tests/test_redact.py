"""Credentials never reach logs or error details."""

import json

import h11
import httpx
import pytest

from ociproxy.config import load_config
from ociproxy.redact import REDACTED, describe_exception, redact
from ociproxy.replication import describe_error

TOKEN = "4296c92a748e86343efcd1365e5dc3486b36228dc5dc7d3165fe5b82c94e4d64"


def test_illegal_header_value_hides_the_token():
    # What h11 raised for a token read from a Secret with a trailing newline.
    err = h11.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")
    text = describe_exception(err)
    assert TOKEN not in text and TOKEN[:12] not in text
    assert text == f"LocalProtocolError: Illegal header value b'Bearer {REDACTED}\\n'"


def test_describe_error_keeps_method_and_url_but_not_credentials():
    req = httpx.Request("POST", f"http://ci:{TOKEN}@primary:5000/replication/v2/register?t={TOKEN}")
    err = httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'", request=req)
    text = describe_error(err)
    assert TOKEN not in text
    assert "(POST http://<redacted>@primary:5000/replication/v2/register)" in text


@pytest.mark.parametrize("raw", [
    f"Authorization: Bearer {TOKEN}",
    f"authorization={TOKEN}",
    f"'X-OCIProxy-Token': '{TOKEN}'",
    f"Basic {TOKEN}",
    f"proxy http://user:{TOKEN}@squid:3128 refused",
])
def test_redact_forms(raw):
    assert TOKEN not in redact(raw)


@pytest.mark.parametrize("plain", [
    "token exchange failed",
    "Basic auth is required",
    "the bearer token expired",
    "GET https://registry-1.docker.io/v2/library/redis/manifests/7.2-alpine",
    "sha256:3349027f008842af07715b7cf8d0e00cd44525526c1cedd26911632d9d8c24a2",
])
def test_ordinary_text_is_unchanged(plain):
    assert redact(plain) == plain


def test_tokens_from_secrets_lose_trailing_whitespace(monkeypatch, tmp_path):
    monkeypatch.setenv("OCIPROXY_REPLICATION_TOKEN", TOKEN + "\n")
    monkeypatch.setenv("OCIPROXY_REPLICATION_ID", "replica-a")
    monkeypatch.setenv("OCIPROXY_PRIMARY_URL", "http://primary:5000")
    monkeypatch.setenv("OCIPROXY_ROLE", "replica")
    cfg = load_config(None)
    assert cfg.replication_token == TOKEN


def test_peer_tokens_lose_trailing_whitespace(monkeypatch):
    monkeypatch.setenv("OCIPROXY_REPLICATION_PEERS", json.dumps({"replica-a": {"token": TOKEN + "\n"}}))
    cfg = load_config(None)
    assert cfg.replication_peers["replica-a"]["token"] == TOKEN
