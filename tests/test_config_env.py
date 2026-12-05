"""Environment-driven configuration (container deployment path)."""

from __future__ import annotations

import json

import pytest

from ociproxy.config import load_config


def test_env_overrides_file(tmp_path, monkeypatch):
    cfg = tmp_path / "c.toml"
    cfg.write_text(
        '[node]\nrole = "primary"\nsecret = "filesecret"\n'
        '[storage]\npath = "./var"\n'
    )
    monkeypatch.setenv("OCIPROXY_ROLE", "replica")
    monkeypatch.setenv("OCIPROXY_SECRET", "envsecret")
    monkeypatch.setenv("OCIPROXY_PRIMARY_URL", "http://primary:5000")
    monkeypatch.setenv("OCIPROXY_STORAGE_PATH", str(tmp_path / "store"))
    monkeypatch.setenv("OCIPROXY_PORT", "6000")
    c = load_config(str(cfg))
    assert c.role == "replica"
    assert c.secret == "envsecret"
    assert c.primary_url == "http://primary:5000"
    assert c.storage_path == str(tmp_path / "store")
    assert c.port == 6000
    # replica without advertised_url defaults to a resolvable http URL
    assert c.advertised_url and c.advertised_url.startswith("http://")
    assert c.advertised_url.endswith(":6000")


def test_env_only_no_file(monkeypatch):
    monkeypatch.setenv("OCIPROXY_ROLE", "primary")
    monkeypatch.setenv("OCIPROXY_SECRET", "s3cret")
    monkeypatch.setenv("OCIPROXY_STORAGE_PATH", "/tmp/dpx-env-store")
    monkeypatch.setenv("OCIPROXY_UPSTREAMS", json.dumps([
        {"name": "dockerhub", "base_url": "https://registry-1.docker.io", "prefix": "dh"},
        {"name": "ghcr", "base_url": "https://ghcr.io", "prefix": "ghcr"},
    ]))
    c = load_config(None)
    assert c.role == "primary"
    assert c.secret == "s3cret"
    assert [u.prefix for u in c.upstreams] == ["dh", "ghcr"]


def test_replica_requires_primary(monkeypatch):
    monkeypatch.setenv("OCIPROXY_ROLE", "replica")
    monkeypatch.delenv("OCIPROXY_PRIMARY_URL", raising=False)
    monkeypatch.delenv("OCIPROXY_ADVERTISED_URL", raising=False)
    with pytest.raises(ValueError, match="primary"):
        load_config(None)


def test_primary_rejects_primary_url(monkeypatch):
    monkeypatch.setenv("OCIPROXY_ROLE", "primary")
    monkeypatch.setenv("OCIPROXY_PRIMARY_URL", "http://elsewhere:5000")
    with pytest.raises(ValueError, match="must not"):
        load_config(None)


def test_bad_upstreams_json(monkeypatch):
    monkeypatch.setenv("OCIPROXY_ROLE", "primary")
    monkeypatch.setenv("OCIPROXY_UPSTREAMS", "{not json")
    with pytest.raises(ValueError, match="JSON"):
        load_config(None)


def test_file_only_config_still_works(tmp_path, monkeypatch):
    for var in list(__import__("os").environ):
        if var.startswith("OCIPROXY_"):
            monkeypatch.delenv(var)
    cfg = tmp_path / "c.toml"
    cfg.write_text(
        '[node]\nrole = "replica"\nsecret = "s"\nprimary_url = "http://p:1"\n'
        f'[storage]\npath = "{tmp_path}/v"\n'
        '[[upstream]]\nname = "hub"\nbase_url = "https://registry-1.docker.io"\nprefix = "hub"\n'
    )
    c = load_config(str(cfg))
    assert c.role == "replica"
    assert c.primary_url == "http://p:1"
    assert c.upstreams[0].name == "hub"


def test_managed_sources_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("OCIPROXY_SECRET", "s")
    assert load_config().managed_sources is True
    cfg = tmp_path / "c.toml"
    cfg.write_text("[sources]\nmanaged = false\n")
    assert load_config(str(cfg)).managed_sources is False
    monkeypatch.setenv("OCIPROXY_MANAGED_SOURCES", "true")  # env wins
    assert load_config(str(cfg)).managed_sources is True
    monkeypatch.setenv("OCIPROXY_MANAGED_SOURCES", "maybe")
    with pytest.raises(ValueError, match="MANAGED_SOURCES"):
        load_config()


# -- per-source credential files (e.g. a mounted Kubernetes Secret) -------------

def test_source_credentials_from_files(tmp_path):
    from ociproxy.config import load_config

    (tmp_path / "user").write_text("robot\n")
    (tmp_path / "pass").write_text("s3cret\n")
    (tmp_path / "token").write_text("tok")
    cfg = tmp_path / "c.toml"
    cfg.write_text(
        '[node]\nsecret = "x"\n\n'
        f'[[upstream]]\nname = "harbor"\nbase_url = "https://harbor.example"\n'
        f'username_file = "{tmp_path / "user"}"\npassword_file = "{tmp_path / "pass"}"\n\n'
        f'[[upstream]]\nname = "ecr"\nbase_url = "https://ecr.example"\n'
        f'username = "AWS"\npassword_file = "{tmp_path / "token"}"\n\n'
        f'[[helm]]\nname = "internal"\nbase_url = "https://charts.example"\n'
        f'username_file = "{tmp_path / "user"}"\npassword_file = "{tmp_path / "token"}"\n'
    )
    c = load_config(str(cfg))
    assert [(u.name, u.username, u.password) for u in c.upstreams] == [
        ("harbor", "robot", "s3cret"), ("ecr", "AWS", "tok")]
    assert (c.helm_repos[0].username, c.helm_repos[0].password) == ("robot", "tok")


@pytest.mark.parametrize("extra, match", [
    ('password = "p"\npassword_file = "{f}"\n', "not both"),
    ('password_file = "{d}/missing"\n', "cannot read"),
    ('password_file = "{d}/empty"\n', "empty"),
    ('password_file = "{f}"\nsharing = "public"\nvisibility = "public"\n', "anonymous"),
])
def test_source_credential_file_errors(tmp_path, extra, match):
    from ociproxy.config import load_config

    (tmp_path / "p").write_text("x")
    (tmp_path / "empty").write_text("\n")
    cfg = tmp_path / "c.toml"
    cfg.write_text('[[upstream]]\nname = "r"\nbase_url = "https://r.example"\n'
                   + extra.format(f=tmp_path / "p", d=tmp_path))
    with pytest.raises(ValueError, match=match):
        load_config(str(cfg))


def test_credential_files_refused_outside_node_config(tmp_path):
    """UI-managed and replicated entries must not read files on the node."""
    from ociproxy.config import parse_helm_repo, parse_upstream
    from ociproxy.sources import SourceError, spec_from_request

    (tmp_path / "p").write_text("x")
    for parse in (parse_upstream, parse_helm_repo):
        with pytest.raises(ValueError, match="only allowed"):
            parse({"name": "r", "base_url": "https://r.example", "password_file": str(tmp_path / "p")})
    spec = spec_from_request("oci", "r", {"base_url": "https://r.example",
                                          "password_file": str(tmp_path / "p")})
    assert "password_file" not in spec
