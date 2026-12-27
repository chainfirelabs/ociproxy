"""Replication policy. No machine credential authorizes local administration.

Three scopes decide whether a cached repository may leave this node:

- ``PUBLIC`` (default): only explicitly public, anonymous sources. This is the
  scope for anything a client of ANY node could reach, such as reusing cached
  bytes for a public repository. A peer-scoped source never counts as public.
- a peer ID: public sources plus peer-scoped (``sharing = "peers"``) sources
  that list that peer. The primary uses it for every request of that peer.
- ``ANY_PEER``: public sources plus peer-scoped sources shared with at least
  one peer. The primary uses it to decide what enters its changelog (each peer's
  feed is filtered again when served); a replica uses it to accept peer-scoped
  sources that the primary already filtered for it.
"""
from __future__ import annotations

from .auth import AccessPolicy
from .config import PEERS_NS
from .store import ANY_PEER, HELM_NS, PUBLIC

__all__ = [
    "ANY_PEER",
    "PROTOCOL",
    "PUBLIC",
    "SCHEMA_KEY",
    "direct_source",
    "find_helm_source",
    "peer_scoped",
    "shared_repo",
]

PROTOCOL = "public-v2"
SCHEMA_KEY = "node_isolation_schema"


def _peer_allowed(config, source, peer) -> bool:
    if peer is PUBLIC or source is None or source.sharing != "peers":
        return False
    if not config.is_primary:
        # Only the primary's per-peer catalog creates these on a replica.
        return peer is ANY_PEER
    if peer is ANY_PEER:
        return bool(source.peers)
    return isinstance(peer, str) and peer in source.peers


def find_helm_source(config, storage: str):
    """The Helm repo cached under ``helm/<storage>``."""
    return next((r for r in config.helm_repos if r.storage_name == storage), None)


def shared_repo(config, upstream: str, repo: str, peer=PUBLIC) -> bool:
    policy = AccessPolicy(config)
    if upstream.startswith(HELM_NS):
        source = find_helm_source(config, upstream[len(HELM_NS):])
        if _peer_allowed(config, source, peer):
            return True
        return bool(source and source.sharing == "public" and source.visibility == "public"
                    and policy.is_public(f"helm/{source.name}"))
    source = next((u for u in config.upstreams if u.storage_name == upstream), None)
    if _peer_allowed(config, source, peer):
        return True
    return bool(source and source.sharing == "public" and source.visibility == "public"
                and policy.is_public(f"{source.prefix}/{repo}"))


def peer_scoped(upstream: str | None) -> bool:
    """Whether a cache namespace belongs to a peer-scoped source."""
    if not upstream:
        return False
    upstream = upstream.removeprefix(HELM_NS)
    return upstream.startswith(PEERS_NS)


def direct_source(config, upstream: str) -> bool:
    return config.is_primary or upstream.startswith("private:")
