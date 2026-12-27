"""Peer-scoped sharing: a primary source shared with SOME replicas only.

node0 is the primary, node1 is "site A" (allowed), node2 is "site B" (not).
"""
import base64
import json

import httpx
import pytest

from ociproxy.config import Config, HelmRepoConfig, UpstreamConfig, parse_upstream
from ociproxy.isolation import ANY_PEER, PUBLIC, shared_repo

from .conftest import Node, free_port, wait_until

SITE_A, SITE_B = 'node1', 'node2'


@pytest.fixture
def cluster(tmp_path, fake_upstream):
    base = f'http://127.0.0.1:{fake_upstream.port}'
    fake_upstream.install_image(repo='team/app')
    fake_upstream.install_image(repo='shared/app')
    fake_upstream.add_helm_chart('teamchart', '1.0.0')
    fake_upstream.helm_auth = ('chart-robot', 'chart-robot-password')
    nodes = []
    for index in range(3):
        cfg = Config(role='primary' if index == 0 else 'replica',
                     storage_path=str(tmp_path / str(index)), listen='127.0.0.1', port=free_port(),
                     secret=f'local-admin-secret-{index}', push_username='admin',
                     push_password=f'local-admin-password-{index}',
                     replication_id=f'node{index}' if index else '',
                     replication_token=f'peer-token-{index}' if index else '',
                     primary_url=nodes[0].url if index else None)
        if index == 0:
            cfg.upstreams = [
                UpstreamConfig('docker', base, 'docker', visibility='public', sharing='public'),
                UpstreamConfig('team', base, 'team', username='robot', password='robot-password',
                               visibility='private', sharing='peers', peers=(SITE_A,)),
            ]
            cfg.helm_repos = [HelmRepoConfig('teamcharts', base + '/charts', username='chart-robot',
                                             password='chart-robot-password',
                                             sharing='peers', peers=(SITE_A,))]
        nodes.append(Node(cfg).start())
    # Peers register after the primary started: publish the catalog again.
    nodes[0].app_obj.sources.reload()
    yield nodes, base
    for node in reversed(nodes):
        node.stop()


def peer_headers(index):
    return {'Authorization': f'Bearer peer-token-{index}', 'X-OCIProxy-Peer': f'node{index}'}


def local_headers(index):
    return {'X-OCIProxy-Secret': f'local-admin-secret-{index}', 'X-OCIProxy-Acting-User': 'admin'}


def admin(index):
    return ('admin', f'local-admin-password-{index}')


async def _feed(c, primary, index):
    r = await c.get(primary.url + '/replication/v2/changelog', headers=peer_headers(index),
                    params={'wait': 0})
    assert r.status_code == 200, r.text
    return r.json()['events']


async def test_catalog_reaches_listed_peer_only(cluster):
    nodes, _ = cluster
    await wait_until(lambda: nodes[1].app_obj.config.upstream_by_prefix('team') is not None,
                     msg='site A receives the peer-scoped source')
    team = nodes[1].app_obj.config.upstream_by_prefix('team')
    assert team.sharing == 'peers' and team.storage_name == 'peers:team'
    assert team.username is None and team.password is None and team.peers == ()
    assert team.visibility == 'private' and not team.default
    assert nodes[1].app_obj.config.helm_repo('teamcharts') is not None
    await wait_until(lambda: nodes[2].app_obj.config.upstream_by_prefix('docker') is not None)
    assert nodes[2].app_obj.config.upstream_by_prefix('team') is None
    assert nodes[2].app_obj.config.helm_repo('teamcharts') is None
    async with httpx.AsyncClient(trust_env=False, timeout=20) as c:
        a = (await c.get(nodes[0].url + '/replication/v2/catalog', headers=peer_headers(1))).json()
        b = (await c.get(nodes[0].url + '/replication/v2/catalog', headers=peer_headers(2))).json()
        assert {u['name'] for u in a['upstreams']} == {'docker', 'team'}
        assert {u['name'] for u in b['upstreams']} == {'docker'}
        assert b['helm'] == []
        # Neither peer learns the allowlist (other peers) or any credential.
        for doc in (a, b):
            text = json.dumps(doc)
            assert all('peers' not in e for e in doc['upstreams'] + doc['helm'])
            assert SITE_A not in text and 'robot' not in text and 'password' not in text
        for event in await _feed(c, nodes[0], 2):
            body = base64.b64decode(event['bytes_b64']) if event.get('bytes_b64') else b''
            assert b'team' not in body and 'team' not in str(event.get('upstream'))


async def test_listed_peer_pulls_through_primary_others_cannot(cluster, fake_upstream):
    nodes, _ = cluster
    await wait_until(lambda: nodes[1].app_obj.config.upstream_by_prefix('team') is not None)
    async with httpx.AsyncClient(trust_env=False, timeout=20) as c:
        # Private on site A: sign-in required, then served via the primary.
        assert (await c.get(nodes[1].url + '/v2/team/team/app/manifests/v1')).status_code == 401
        r = await c.get(nodes[1].url + '/v2/team/team/app/manifests/v1', auth=admin(1),
                        headers={'Accept': 'application/vnd.docker.distribution.manifest.v2+json'})
        assert r.status_code == 200, r.text
        layer = r.json()['layers'][0]['digest']
        blob = await c.get(nodes[1].url + f'/v2/team/team/app/blobs/{layer}', auth=admin(1))
        assert blob.status_code == 200 and fake_upstream.blobs[layer] == blob.content
        r = await c.get(nodes[1].url + '/helm/teamcharts/index.yaml', auth=admin(1))
        assert r.status_code == 200, r.text
        chart = await c.get(nodes[1].url + '/helm/teamcharts/charts/teamchart/1.0.0/teamchart-1.0.0.tgz',
                            auth=admin(1))
        assert chart.status_code == 200, chart.text
        # Site B has no such source, and its peer credential is refused.
        assert (await c.get(nodes[2].url + '/v2/team/team/app/manifests/v1', auth=admin(2))).status_code == 404
        for endpoint in ('manifest', 'tags'):
            r = await c.get(nodes[0].url + '/replication/v2/pull/' + endpoint, headers=peer_headers(2),
                            params={'upstream': 'peers:team', 'repo': 'team/app', 'reference': 'v1'})
            assert r.status_code == 404, r.text
        r = await c.get(nodes[0].url + f'/replication/v2/pull/blob/{layer}', headers=peer_headers(2),
                        params={'upstream': 'peers:team', 'repo': 'team/app'})
        assert r.status_code == 404
        r = await c.get(nodes[0].url + '/replication/v2/pull/manifest', headers=peer_headers(2),
                        params={'upstream': 'helm/peers:teamcharts', 'repo': '_index', 'reference': 'index.yaml'})
        assert r.status_code == 404
        # Peer-scoped bytes never pass as public: not even for site A.
        for index in (1, 2):
            r = await c.get(nodes[0].url + f'/replication/v2/pull/blob/{layer}', headers=peer_headers(index),
                            params={'upstream': '@public-feed'})
            assert r.status_code == 404
        assert not nodes[0].app_obj.store.public_blob(layer)
        assert not nodes[1].app_obj.store.public_blob(layer)


async def test_primary_cache_replicates_to_listed_peer_only(cluster):
    nodes, _ = cluster
    await wait_until(lambda: nodes[1].app_obj.config.upstream_by_prefix('team') is not None)
    async with httpx.AsyncClient(trust_env=False, timeout=20) as c:
        r = await c.get(nodes[0].url + '/v2/team/team/app/manifests/v1', auth=admin(0),
                        headers={'Accept': 'application/vnd.docker.distribution.manifest.v2+json'})
        assert r.status_code == 200, r.text
        layers = [layer['digest'] for layer in r.json()['layers']]
        for digest in layers:
            assert (await c.get(nodes[0].url + f'/v2/team/team/app/blobs/{digest}', auth=admin(0))).status_code == 200
        a_events = await _feed(c, nodes[0], 1)
        assert any(e['kind'] == 'manifest' and e['upstream'] == 'peers:team' for e in a_events)
        scoped = [e for e in a_events if e['kind'] == 'blob' and e['digest'] in layers]
        assert scoped and all(e['upstream'] == 'peers:team' and e['repo'] == 'team/app' for e in scoped)
        b_events = await _feed(c, nodes[0], 2)
        assert not any(e['kind'] == 'manifest' and 'team' in e['upstream'] for e in b_events)
        assert not any(e['kind'] == 'blob' and e['digest'] in layers for e in b_events)
    store_a, store_b = nodes[1].app_obj.store, nodes[2].app_obj.store
    await wait_until(lambda: store_a.get_manifest('peers:team', 'team/app', 'v1') is not None,
                     msg='site A receives the manifest')
    await wait_until(lambda: all(store_a.has_blob_grant('peers:team', 'team/app', d) for d in layers),
                     msg='site A prefetches the layers with scoped provenance')
    await wait_until(lambda: nodes[2].app_obj.tail.caught_up_to >= nodes[0].app_obj.store.current_serial())
    assert store_b.get_manifest('peers:team', 'team/app', 'v1') is None
    assert not any(store_b.has_blob(d) for d in layers)


async def test_removing_a_peer_revokes_its_copy(cluster):
    nodes, base = cluster
    async with httpx.AsyncClient(trust_env=False, timeout=20) as c:
        r = await c.post(nodes[0].url + '/internal/sources', headers=local_headers(0), json={
            'kind': 'oci', 'name': 'ops', 'base_url': base, 'sharing': 'peers', 'peers': [SITE_A],
            'credentials': {'username': 'robot', 'password': 'robot-password'}})
        assert r.status_code == 201, r.text
        assert r.json()['peers'] == [SITE_A] and r.json()['sharing'] == 'peers'
        await wait_until(lambda: nodes[1].app_obj.config.upstream_by_prefix('ops') is not None)
        r = await c.get(nodes[1].url + '/v2/ops/shared/app/manifests/v1', auth=admin(1))
        assert r.status_code == 200, r.text
        assert nodes[1].app_obj.store.get_manifest('peers:ops', 'shared/app', 'v1') is not None
        # Move it from site A to site B.
        r = await c.put(nodes[0].url + '/internal/sources/oci/ops', headers=local_headers(0), json={
            'base_url': base, 'sharing': 'peers', 'peers': [SITE_B]})
        assert r.status_code == 200, r.text
        await wait_until(lambda: nodes[1].app_obj.config.upstream_by_prefix('ops') is None,
                         msg='site A loses the source')
        await wait_until(lambda: nodes[1].app_obj.store.get_manifest('peers:ops', 'shared/app', 'v1') is None,
                         msg='site A drops what it cached from it')
        await wait_until(lambda: nodes[2].app_obj.config.upstream_by_prefix('ops') is not None)
        assert (await c.get(nodes[1].url + '/v2/ops/shared/app/manifests/v1', auth=admin(1))).status_code == 404
        r = await c.get(nodes[0].url + '/replication/v2/pull/manifest', headers=peer_headers(1),
                        params={'upstream': 'peers:ops', 'repo': 'shared/app', 'reference': 'v1'})
        assert r.status_code == 404
        r = await c.get(nodes[2].url + '/v2/ops/shared/app/manifests/v1', auth=admin(2))
        assert r.status_code == 200, r.text


async def test_managed_peer_sources_are_validated(cluster):
    nodes, base = cluster
    async with httpx.AsyncClient(trust_env=False, timeout=20) as c:
        body = {'kind': 'oci', 'name': 'x', 'base_url': base, 'sharing': 'peers'}
        r = await c.post(nodes[0].url + '/internal/sources', headers=local_headers(0), json=body)
        assert r.status_code == 400 and 'at least one' in r.text
        r = await c.post(nodes[0].url + '/internal/sources', headers=local_headers(0),
                         json={**body, 'peers': ['nope']})
        assert r.status_code == 400 and 'unknown replication peer' in r.text
        r = await c.post(nodes[0].url + '/internal/sources', headers=local_headers(0),
                         json={**body, 'sharing': 'local', 'peers': [SITE_A]})
        assert r.status_code == 400
        r = await c.post(nodes[1].url + '/internal/sources', headers=local_headers(1),
                         json={**body, 'peers': [SITE_B]})
        assert r.status_code == 400 and 'only the primary' in r.text
        # A replica cannot publish a peer-scoped entry to the primary either.
        r = await c.post(nodes[0].url + '/replication/v2/sources', headers=peer_headers(1),
                         json={**body, 'peers': [SITE_A], 'action': 'save'})
        assert r.status_code == 400


def test_config_parsing_and_scopes():
    u = parse_upstream({'name': 'team', 'base_url': 'https://r.example', 'sharing': 'peers',
                        'peers': ['site-b', 'site-a', 'site-a'], 'username': 'u', 'password': 'p'})
    assert u.peers == ('site-a', 'site-b') and u.storage_name == 'peers:team'
    with pytest.raises(ValueError):
        parse_upstream({'name': 'x', 'base_url': 'https://r.example', 'peers': ['site-a']})
    with pytest.raises(ValueError):
        parse_upstream({'name': 'x', 'base_url': 'https://r.example', 'sharing': 'peers', 'peers': 'site-a'})
    cfg = Config(role='primary', storage_path='/nonexistent', upstreams=[u])
    assert shared_repo(cfg, 'peers:team', 'app', 'site-a')
    assert shared_repo(cfg, 'peers:team', 'app', ANY_PEER)
    assert not shared_repo(cfg, 'peers:team', 'app', 'site-c')
    assert not shared_repo(cfg, 'peers:team', 'app', PUBLIC)
    assert not shared_repo(cfg, 'peers:team', 'app')


def test_replica_config_cannot_declare_peer_sources(tmp_path):
    from ociproxy.api import App
    cfg = Config(role='replica', storage_path=str(tmp_path), secret='s', primary_url='http://p',
                 replication_id='r', replication_token='t',
                 upstreams=[UpstreamConfig('x', 'https://r.example', 'x', sharing='peers', peers=('a',))])
    with pytest.raises(ValueError, match='only valid on the primary'):
        App(cfg)
