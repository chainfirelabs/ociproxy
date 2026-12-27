"""Node-local TOML/environment configuration.

OCIPROXY_* environment overrides win over TOML. SECRET, bootstrap accounts,
private upstreams, Helm sources, access rules and managed-source settings belong
only to this node. Public-v2 uses separate REPLICATION_ID/REPLICATION_TOKEN on
replicas and REPLICATION_PEERS (JSON allowlist) on the primary. Sources default
to sharing=local and visibility=private. See docs/ISOLATION.md for migration/setup.
"""

from __future__ import annotations

import json
import os
import math
import re
import socket
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import tomllib

ENV_PREFIX = "OCIPROXY_"

# Upstream names/prefixes and Helm repo names: one URL path segment.
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

VISIBILITIES = ("public", "private")

# "local": this node only. "public": every replica (anonymous sources only).
# "peers": only the replication peers named in the source's ``peers`` list;
# credentials stay on the primary, which serves the content to those peers.
SHARING_SCOPES = ("local", "public", "peers")

# Storage namespace prefix of a peer-scoped source ("peers:<name>").
PEERS_NS = "peers:"


def storage_name(name: str, sharing: str) -> str:
    """Cache namespace of a source: shared, peer-scoped and local content
    never share a namespace, so a scope change can't expose cached data."""
    if sharing == "public":
        return name
    if sharing == "peers":
        return PEERS_NS + name
    return f"private:{name}"

# Docker Hub's API host differs from the registry name clients use (docker.io).
_DOCKER_HUB_HOSTS = {h: "docker.io" for h in
                     ("docker.io", "index.docker.io", "registry-1.docker.io", "registry.hub.docker.com")}


def _visibility(value, where: str, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    v = str(value).strip().lower()
    if v not in VISIBILITIES:
        raise ValueError(f'{where}: visibility must be "public" or "private", got {value!r}')
    return v


def _env(name: str) -> str | None:
    v = os.environ.get(ENV_PREFIX + name)
    return v if v not in (None, "") else None


@dataclass
class UpstreamConfig:
    name: str
    base_url: str
    prefix: str
    username: str | None = None
    password: str | None = None
    default: bool = False
    # Docker-Hub-style official images: a single-segment repo gets this
    # namespace prepended ("nginx" -> "library/nginx"). None = no rewrite.
    official_namespace: str | None = None
    # "public" | "private"; None inherits the default visibility.
    visibility: str | None = "private"
    sharing: str = "local"
    # sharing="peers" only: replication peer IDs allowed to receive it.
    peers: tuple[str, ...] = ()

    @property
    def storage_name(self) -> str:
        return storage_name(self.name, self.sharing)

    def normalize_repo(self, repo: str) -> str:
        if self.official_namespace and "/" not in repo:
            return f"{self.official_namespace}/{repo}"
        return repo


@dataclass
class HelmRepoConfig:
    """A classic HTTP Helm chart repository (index.yaml + .tgz files),
    served at /helm/<name>/."""
    name: str
    base_url: str
    username: str | None = None
    password: str | None = None
    visibility: str | None = "private"
    sharing: str = "local"
    peers: tuple[str, ...] = ()

    @property
    def storage_name(self) -> str:
        return storage_name(self.name, self.sharing)


@dataclass
class AccessRule:
    """Visibility for client-visible repo paths matching a glob, e.g.
    "internal/*", "ghcr/myorg/*", "helm/stable". ``*`` also matches "/"."""
    path: str
    visibility: str


@dataclass
class Config:
    role: str  # "primary" | "replica"
    storage_path: str
    listen: str = "127.0.0.1"
    port: int = 5001
    secret: str = ""
    primary_url: str | None = None
    # Separate from secret: only public replication endpoints accept these.
    replication_id: str = ""
    replication_token: str = ""
    replication_peers: dict = field(default_factory=dict)
    push_username: str | None = None
    push_password: str | None = None
    upstreams: list[UpstreamConfig] = field(default_factory=list)
    helm_repos: list[HelmRepoConfig] = field(default_factory=list)
    advertised_url: str | None = None
    # Explicit proxy for upstream registry fetches. Unset -> httpx trust_env
    # picks up HTTP_PROXY / HTTPS_PROXY / NO_PROXY from the environment.
    # Internal node-to-node traffic is NEVER proxied.
    upstream_proxy: str | None = None
    # Extra CAs (PEM file or directory) trusted for outbound HTTPS, on top of
    # the public bundle: replication and upstream fetches. See tls.py.
    ca_path: str | None = None
    # Visibility of anything no access rule / upstream / helm repo sets:
    # "public" (anonymous pulls) or "private" (any signed-in user).
    default_visibility: str = "public"
    access_rules: list[AccessRule] = field(default_factory=list)
    # Push upload sessions: dropped after this long without data; capped.
    upload_idle_timeout: float = 900.0
    upload_max_sessions: int = 256
    # Seconds a cached tag (not a digest) is served before it is revalidated
    # against its source; 0 revalidates on every pull. Digests are immutable
    # and never revalidated.
    tag_ttl: float = 300.0
    # Maintenance (see store.gc / store.compact_changelog).
    gc_interval: float = 3600.0
    gc_manifest_max_idle: float = 0.0  # seconds; 0 = never expire manifests
    gc_blob_grace: float = 86400.0
    gc_disk_high_percent: float = 0.0
    gc_disk_low_percent: float = 75.0
    gc_max_cache_bytes: int = 0
    # Upstreams / Helm repos added in the web UI (see sources.py). When off,
    # stored ones are ignored and the UI can't add more.
    managed_sources: bool = True

    @property
    def is_primary(self) -> bool:
        return self.role == "primary"

    def upstream_by_prefix(self, prefix: str) -> UpstreamConfig | None:
        for u in self.upstreams:
            if u.prefix == prefix:
                return u
        return None

    def upstream_for_registry(self, host: str) -> UpstreamConfig | None:
        """The source serving registry ``host``, as named by a mirroring
        client's ``ns`` query parameter (Docker sends ns=docker.io, containerd
        ns=<registry host>). Public sources win over private ones."""
        host = _DOCKER_HUB_HOSTS.get(host.lower(), host.lower())
        matches = []
        for u in self.upstreams:
            netloc = (urlsplit(u.base_url).netloc or "").lower()
            if _DOCKER_HUB_HOSTS.get(netloc, netloc) == host:
                matches.append(u)
        matches.sort(key=lambda u: u.visibility != "public")
        return matches[0] if matches else None

    def default_upstream(self) -> UpstreamConfig | None:
        for u in self.upstreams:
            if u.default:
                return u
        return None

    def helm_repo(self, name: str) -> HelmRepoConfig | None:
        for r in self.helm_repos:
            if r.name == name:
                return r
        return None


def _sharing(entry: dict) -> str:
    sharing = entry.get("sharing", "local")
    if sharing not in SHARING_SCOPES:
        raise ValueError('sharing must be "local", "public" or "peers"')
    return sharing


def _peers(entry: dict, sharing: str) -> tuple[str, ...]:
    peers = entry.get("peers")
    if peers in (None, [], ()):
        return ()
    if sharing != "peers":
        raise ValueError('peers is only allowed with sharing = "peers"')
    if not isinstance(peers, (list, tuple)) or not all(isinstance(p, str) for p in peers):
        raise ValueError("peers must be a list of replication peer IDs")
    for p in peers:
        if not _NAME_RE.fullmatch(p):
            raise ValueError(f"invalid replication peer ID {p!r}")
    return tuple(sorted(set(peers)))


def validate_source_scope(source) -> None:
    if source.sharing not in SHARING_SCOPES:
        raise ValueError('sharing must be "local", "public" or "peers"')
    if source.sharing == "public" and (
        source.visibility != "public" or source.username or source.password
    ):
        raise ValueError("shared sources require visibility=public and anonymous upstream access")
    if source.sharing != "peers" and getattr(source, "peers", ()):
        raise ValueError('peers is only allowed with sharing = "peers"')
    from urllib.parse import urlsplit
    url = urlsplit(source.base_url)
    if url.username or url.password:
        raise ValueError("base_url must not contain credentials")


def _read_secret_file(path, where: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            value = f.read()
    except OSError as e:
        raise ValueError(f"{where}: cannot read {path}: {e.strerror or e}") from None
    # Secrets created with `kubectl --from-file` or `echo` often end in a newline.
    value = value.rstrip("\r\n")
    if not value:
        raise ValueError(f"{where}: {path} is empty")
    return value


def _credentials(entry: dict, where: str, allow_files: bool) -> tuple[str | None, str | None]:
    """username/password of a source entry, either inline or read from files
    (``username_file`` / ``password_file``, e.g. a mounted Kubernetes Secret).
    Files are only honoured for this node's own config (TOML / environment):
    never for entries from the web UI or a replication catalog, which could
    otherwise read any file on the node and send it upstream."""
    out = []
    for key in ("username", "password"):
        inline, path = entry.get(key), entry.get(f"{key}_file")
        if path is not None and not allow_files:
            raise ValueError(f"{where}: {key}_file is only allowed in the node's config file")
        if path is not None and not isinstance(path, str):
            raise ValueError(f"{where}: {key}_file must be a path")
        if inline and path:
            raise ValueError(f"{where}: set {key} or {key}_file, not both")
        out.append(_read_secret_file(path, where) if path else (inline or None))
    return out[0], out[1]


def parse_upstream(entry: dict, *, allow_files: bool = False) -> UpstreamConfig:
    """One upstream entry (file, env or web UI), validated on its own."""
    username, password = _credentials(entry, f"upstream {entry.get('name')}", allow_files)
    u = UpstreamConfig(
        name=entry["name"],
        base_url=entry["base_url"].rstrip("/"),
        prefix=entry.get("prefix") or entry["name"],
        username=username,
        password=password,
        default=bool(entry.get("default", False)),
        official_namespace=entry.get("official_namespace") or None,
    )
    u.sharing = _sharing(entry)
    u.peers = _peers(entry, u.sharing)
    u.visibility = _visibility(entry.get("visibility", "private"), f"upstream {u.name}")
    validate_source_scope(u)
    if not u.base_url.startswith(("http://", "https://")):
        raise ValueError(f"upstream {u.name}: base_url must be http(s)")
    for value in (u.name, u.prefix):
        if not _NAME_RE.fullmatch(value):
            raise ValueError(f"upstream {u.name}: invalid name/prefix {value!r}")
    if u.official_namespace is not None and not _NAME_RE.fullmatch(u.official_namespace):
        raise ValueError(f"upstream {u.name}: invalid official_namespace {u.official_namespace!r}")
    return u


def parse_helm_repo(entry: dict, *, allow_files: bool = False) -> HelmRepoConfig:
    """One classic Helm repo entry (file, env or web UI), validated on its own."""
    username, password = _credentials(entry, f"helm repo {entry.get('name')}", allow_files)
    r = HelmRepoConfig(
        name=entry["name"],
        base_url=entry["base_url"].rstrip("/"),
        username=username,
        password=password,
    )
    r.sharing = _sharing(entry)
    r.peers = _peers(entry, r.sharing)
    r.visibility = _visibility(entry.get("visibility", "private"), f"helm repo {r.name}")
    validate_source_scope(r)
    if not _NAME_RE.fullmatch(r.name):
        raise ValueError(f"helm repo {r.name!r}: invalid name")
    if not r.base_url.startswith(("http://", "https://")):
        raise ValueError(f"helm repo {r.name}: base_url must be http(s)")
    return r


def _parse_upstreams(entries: list[dict]) -> list[UpstreamConfig]:
    upstreams: list[UpstreamConfig] = []
    seen: set[str] = set()
    for entry in entries:
        u = parse_upstream(entry, allow_files=True)
        for other in seen:
            if other == u.prefix or other == u.name:
                raise ValueError(f"upstream {u.name}: duplicate name/prefix")
        seen.add(u.prefix)
        seen.add(u.name)
        upstreams.append(u)
    return upstreams


def _parse_helm_repos(entries: list[dict]) -> list[HelmRepoConfig]:
    repos: list[HelmRepoConfig] = []
    for entry in entries:
        r = parse_helm_repo(entry, allow_files=True)
        if any(other.name == r.name for other in repos):
            raise ValueError(f"helm repo {r.name}: duplicate name")
        repos.append(r)
    return repos


def _number(name: str, value, *, minimum: float = 0.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number, got {value!r}")
    if not math.isfinite(v):
        raise ValueError(f"{name} must be finite")
    if v < minimum:
        raise ValueError(f"{name} must be >= {minimum:g}, got {v:g}")
    return v


def load_config(
    path: str | None = None,
    *,
    role: str | None = None,
    listen: str | None = None,
    port: int | None = None,
) -> Config:
    """Load TOML + environment. ``role``/``listen``/``port`` are CLI
    overrides: they win over everything and go through the same validation."""
    raw: dict = {}
    if path:
        with open(path, "rb") as f:
            raw = tomllib.load(f)

    node = raw.get("node", {})
    server = raw.get("server", {})
    storage = raw.get("storage", {})
    auth = raw.get("auth", {})

    role = role or _env("ROLE") or node.get("role", "primary")
    if role not in ("primary", "replica"):
        raise ValueError(f"role must be 'primary' or 'replica', got {role!r}")

    replication = raw.get("replication", {})
    replication_id = _env("REPLICATION_ID") or replication.get("id", "")
    # Secrets mounted from files often end in a newline: never send it.
    replication_token = (_env("REPLICATION_TOKEN") or replication.get("token", "")).strip()
    replication_peers = replication.get("peers", {})
    if _env("REPLICATION_PEERS"):
        replication_peers = json.loads(_env("REPLICATION_PEERS"))
    if not isinstance(replication_peers, dict):
        raise ValueError("replication.peers must be a mapping of peer IDs to token/publish settings")
    for peer_id, peer in replication_peers.items():
        if not _NAME_RE.fullmatch(peer_id) or not isinstance(peer, dict) or not peer.get("token"):
            raise ValueError("each replication peer needs a valid ID and a nonempty token")
        if not isinstance(peer["token"], str) or not isinstance(peer.get("publish", False), bool):
            raise ValueError("peer token must be a string and publish must be a boolean")
        peer["token"] = peer["token"].strip()
        if not peer["token"]:
            raise ValueError("each replication peer needs a valid ID and a nonempty token")
    primary_url = _env("PRIMARY_URL") or node.get("primary_url")
    if role == "replica" and not primary_url:
        raise ValueError("replicas require a primary: set OCIPROXY_PRIMARY_URL or node.primary_url")
    if role == "primary" and primary_url:
        raise ValueError("primary nodes must not set a primary_url")

    listen = listen or _env("LISTEN") or server.get("listen", "127.0.0.1")
    port = int(_number("port", port or _env("PORT") or server.get("port", 5001), minimum=1))
    if port > 65535:
        raise ValueError(f"port must be <= 65535, got {port}")
    secret = _env("SECRET") or node.get("secret", "")
    storage_path = os.path.abspath(_env("STORAGE_PATH") or storage.get("path", "./var"))

    advertised = _env("ADVERTISED_URL") or node.get("advertised_url")
    if role == "replica" and not advertised:
        # In containers the hostname is the service name (unique per scaled
        # replica), for the replication status display.
        advertised = f"http://{socket.gethostname()}:{port}"

    push_username = _env("PUSH_USERNAME") or auth.get("push_username")
    push_password = _env("PUSH_PASSWORD") or auth.get("push_password")

    access = raw.get("access", {})
    default_visibility = _env("DEFAULT_VISIBILITY") or access.get("default_visibility")
    if default_visibility is None:
        # Older spelling: pull_auth = "none" (public) | "basic" (private).
        pull_auth = (_env("PULL_AUTH") or auth.get("pull_auth") or "none").strip().lower()
        if pull_auth not in ("none", "basic"):
            raise ValueError(f'pull_auth must be "none" or "basic", got {pull_auth!r}')
        default_visibility = "private" if pull_auth == "basic" else "public"
    default_visibility = _visibility(default_visibility, "access.default_visibility", required=True)
    access_rules = []
    for i, rule in enumerate(access.get("rule", [])):
        path = rule.get("path")
        if not isinstance(path, str) or not path.strip("/"):
            raise ValueError(f"access.rule[{i}]: path must be a non-empty string")
        access_rules.append(AccessRule(
            path.strip("/"), _visibility(rule.get("visibility"), f"access.rule[{i}]", required=True),
        ))

    uploads = raw.get("uploads", {})
    upload_idle_timeout = _number(
        "uploads.idle_timeout", _env("UPLOAD_IDLE_TIMEOUT") or uploads.get("idle_timeout", 900),
        minimum=1,
    )
    upload_max_sessions = int(_number(
        "uploads.max_sessions", _env("UPLOAD_MAX_SESSIONS") or uploads.get("max_sessions", 256),
        minimum=1,
    ))

    cache = raw.get("cache", {})
    tag_ttl = _number("tag_ttl", _env("TAG_TTL") or cache.get("tag_ttl", 300))

    gc = raw.get("gc", {})
    gc_interval = _number("gc.interval", _env("GC_INTERVAL") or gc.get("interval", 3600))
    gc_idle_days = _number(
        "gc.manifest_max_idle_days",
        _env("GC_MANIFEST_MAX_IDLE_DAYS") or gc.get("manifest_max_idle_days", 0),
    )
    gc_blob_grace = _number("gc.blob_grace", _env("GC_BLOB_GRACE") or gc.get("blob_grace", 86400))
    gc_high = _number("gc.disk_high_percent", _env("GC_DISK_HIGH_PERCENT") or gc.get("disk_high_percent", 0))
    gc_low = _number("gc.disk_low_percent", _env("GC_DISK_LOW_PERCENT") or gc.get("disk_low_percent", 75))
    gc_max = _number("gc.max_cache_bytes", _env("GC_MAX_CACHE_BYTES") or gc.get("max_cache_bytes", 0))
    if (not all(math.isfinite(n) for n in (gc_high, gc_low, gc_max))
            or gc_high > 100 or gc_low >= 100 or (gc_high and gc_low >= gc_high) or int(gc_max) != gc_max):
        raise ValueError("invalid cleanup disk thresholds or cache byte limit")

    network = raw.get("network", {})

    sources = raw.get("sources", {})
    managed = _env("MANAGED_SOURCES")
    if managed is None:
        managed_sources = bool(sources.get("managed", True))
    elif managed.strip().lower() in ("1", "true", "yes", "on"):
        managed_sources = True
    elif managed.strip().lower() in ("0", "false", "no", "off"):
        managed_sources = False
    else:
        raise ValueError(f"OCIPROXY_MANAGED_SOURCES must be true or false, got {managed!r}")

    upstream_proxy = _env("UPSTREAM_PROXY") or network.get("upstream_proxy")
    ca_path = _env("CA_PATH") or network.get("ca_path") or None
    if ca_path:
        from .tls import ca_files
        ca_files(ca_path)  # fail at startup, not on the first replication call

    env_upstreams = _env("UPSTREAMS")

    if env_upstreams is not None:
        try:
            entries = json.loads(env_upstreams)
        except ValueError as e:
            raise ValueError(f"OCIPROXY_UPSTREAMS is not valid JSON: {e}")
        upstreams = _parse_upstreams(entries)
    else:
        upstreams = _parse_upstreams(raw.get("upstream", []))

    env_helm = _env("HELM_REPOS")
    if env_helm is not None:
        try:
            helm_entries = json.loads(env_helm)
        except ValueError as e:
            raise ValueError(f"OCIPROXY_HELM_REPOS is not valid JSON: {e}")
        helm_repos = _parse_helm_repos(helm_entries)
    else:
        helm_repos = _parse_helm_repos(raw.get("helm", []))

    return Config(
        role=role,
        storage_path=storage_path,
        listen=listen,
        port=port,
        secret=secret,
        upstream_proxy=upstream_proxy,
        ca_path=ca_path,
        default_visibility=default_visibility,
        access_rules=access_rules,
        upload_idle_timeout=upload_idle_timeout,
        upload_max_sessions=upload_max_sessions,
        tag_ttl=tag_ttl,
        gc_interval=gc_interval,
        gc_manifest_max_idle=gc_idle_days * 86400,
        gc_blob_grace=gc_blob_grace,
        gc_disk_high_percent=gc_high,
        gc_disk_low_percent=gc_low,
        gc_max_cache_bytes=int(gc_max),
        managed_sources=managed_sources,
        replication_id=replication_id,
        replication_token=replication_token,
        replication_peers=replication_peers,
        primary_url=primary_url.rstrip("/") if primary_url else None,
        push_username=push_username,
        push_password=push_password,
        upstreams=upstreams,
        helm_repos=helm_repos,
        advertised_url=advertised,
    )
