#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for K8sManager.

#TODO: current tests focus on LoadBalancer and reconciliation, there is room to improve
coverage for the existing NodePort implementation.
"""

import dataclasses
import json
from typing import cast
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from httpx import Request, Response
from lightkube.core.exceptions import ApiError
from lightkube.models.core_v1 import (
    LoadBalancerIngress,
    LoadBalancerStatus,
    ServiceStatus,
)
from lightkube.models.meta_v1 import ObjectMeta
from lightkube.resources.core_v1 import Service
from ops.testing import Container, Context, Model, PeerRelation, State
from single_kernel_kafka.core.literals import (
    CONTAINER,
    PEER,
    SECURITY_PROTOCOL_PORTS,
    AuthMap,
)
from single_kernel_kafka.managers.config import Listener
from single_kernel_kafka.managers.k8s import K8sManager
from tests.unit.helpers import (
    ACTIONS,
    CLUSTER_DOMAIN,
    CONFIG,
    METADATA,
    MODEL_NAME,
    SUBSTRATE,
    KafkaCharm,
)

pytestmark = [
    pytest.mark.broker,
    pytest.mark.skipif(SUBSTRATE == "vm", reason="LoadBalancer is K8s-only"),
]

# captured at import, before conftest's autouse `patched_reconcile_services` replaces it
RECONCILE_SERVICES = K8sManager.reconcile_services

SCRAM = AuthMap("SASL_PLAINTEXT", "SCRAM-SHA-512")
SCRAM_SSL = AuthMap("SASL_SSL", "SCRAM-SHA-512")
MTLS = AuthMap("SSL", "SSL")
POD_NAME = "kafka-k8s-0"
LB_IP = "10.40.40.10"


def _api_error(code: int) -> ApiError:
    return ApiError(
        request=Request("GET", "https://k8s"),
        response=Response(code, content=json.dumps({"code": code, "message": "error"})),
    )


def _lb_service(ingress: list[LoadBalancerIngress] | None, with_status: bool = True) -> Service:
    return Service(
        metadata=ObjectMeta(name=f"{POD_NAME}-load-balancer"),
        status=(
            ServiceStatus(loadBalancer=LoadBalancerStatus(ingress=ingress))
            if with_status
            else None
        ),
    )


@pytest.fixture()
def k8s_manager() -> K8sManager:
    return K8sManager(pod_name=POD_NAME, namespace=MODEL_NAME)


@pytest.fixture()
def lb_configuration() -> dict:
    config = json.loads(json.dumps(CONFIG))
    config["options"]["expose-external"]["default"] = "loadbalancer"
    return config


@pytest.fixture()
def ctx(lb_configuration: dict) -> Context:
    return Context(KafkaCharm, meta=METADATA, config=lb_configuration, actions=ACTIONS, unit_id=0)


@pytest.fixture()
def base_state() -> State:
    return State(
        leader=True,
        containers=[Container(name=CONTAINER, can_connect=True)],
        model=Model(name=MODEL_NAME),
    )


@pytest.fixture()
def cluster_peer() -> PeerRelation:
    return PeerRelation(
        PEER,
        PEER,
        local_unit_data={"private-address": "treebeard", "cluster-domain": CLUSTER_DOMAIN},
        peers_data={1: {"private-address": "shelob", "cluster-domain": CLUSTER_DOMAIN}},
    )


# --- K8sManager.get_load_balancer_ip ---


@pytest.mark.parametrize(
    "service,expected",
    [
        pytest.param(_lb_service([LoadBalancerIngress(ip=LB_IP)]), LB_IP, id="provisioned"),
        pytest.param(_lb_service(None), "", id="pending-no-ingress"),
        pytest.param(_lb_service([]), "", id="pending-empty-ingress"),
        pytest.param(_lb_service(None, with_status=False), "", id="no-status"),
        pytest.param(
            _lb_service([LoadBalancerIngress(hostname="lb.example.com")]),
            "",
            id="hostname-only",
        ),
        pytest.param(None, "", id="no-service"),
    ],
)
def test_get_load_balancer_ip(
    k8s_manager: K8sManager, service: Service | None, expected: str
) -> None:
    with patch.object(K8sManager, "get_service", return_value=service):
        assert k8s_manager.get_load_balancer_ip() == expected


def test_get_load_balancer_ip_api_error(k8s_manager: K8sManager) -> None:
    with patch.object(K8sManager, "get_service", side_effect=_api_error(404)):
        assert k8s_manager.get_load_balancer_ip() == ""


# --- K8sManager.build_load_balancer_service ---


def test_build_load_balancer_service(k8s_manager: K8sManager) -> None:
    with patch.object(K8sManager, "get_pod") as patched_get_pod:
        service = k8s_manager.build_load_balancer_service(auth_maps=[SCRAM, MTLS])

    assert service.metadata and service.spec
    assert service.metadata.name == f"{POD_NAME}-load-balancer"
    assert not service.metadata.ownerReferences
    patched_get_pod.assert_not_called()

    assert service.spec.type == "LoadBalancer"
    assert service.spec.selector == {"statefulset.kubernetes.io/pod-name": POD_NAME}
    # LB exposes CLIENT ports, forwarded to the pod's EXTERNAL listeners
    assert {(p.port, p.targetPort) for p in service.spec.ports or []} == {
        (SECURITY_PROTOCOL_PORTS[SCRAM].client, SECURITY_PROTOCOL_PORTS[SCRAM].external),
        (SECURITY_PROTOCOL_PORTS[MTLS].client, SECURITY_PROTOCOL_PORTS[MTLS].external),
    }
    # port names must be unique within a Service
    assert len({p.name for p in service.spec.ports or []}) == 2


# --- K8sManager.reconcile_services ---

APP_PODS = ["kafka-k8s-0", "kafka-k8s-1"]
ALL_AUTH = list(SECURITY_PROTOCOL_PORTS)
LISTENER_SUFFIXES = [
    "sasl-plaintext-scram",
    "sasl-ssl-scram",
    "ssl-ssl",
    "sasl-ssl-oauth",
]
BOOTSTRAP = "kafka-k8s-bootstrap"


def _listener_services(pods: list[str], suffixes: list[str] = LISTENER_SUFFIXES) -> set[str]:
    return {f"{pod}-{suffix}" for pod in pods for suffix in suffixes}


def _lb_services(pods: list[str]) -> set[str]:
    return {f"{pod}-load-balancer" for pod in pods}


UNRELATED_SERVICES = {
    "kafka-k8s-endpoints",
    "kafka-k8s-0-sasl-ssl-scram-custom",  # not an exact match
    "other-app-0-load-balancer",
    "some-other-app",
}


def _reconcile(
    k8s_manager: K8sManager,
    existing: set[str],
    mode: str | None,
    pod_names: list[str] = APP_PODS,
    auth_maps: list[AuthMap] = ALL_AUTH,
) -> set[str]:
    """Runs the real `reconcile_services`, returning the set of deleted Service names."""
    client = MagicMock()
    client.list.return_value = [Service(metadata=ObjectMeta(name=name)) for name in existing]

    with patch.object(K8sManager, "client", new_callable=PropertyMock, return_value=client):
        RECONCILE_SERVICES(k8s_manager, mode=mode, pod_names=pod_names, auth_maps=auth_maps)

    return {c.kwargs["name"] for c in client.delete.call_args_list}


@pytest.mark.parametrize(
    "mode,expected_deleted",
    [
        pytest.param(
            "loadbalancer", _listener_services(APP_PODS) | {BOOTSTRAP}, id="loadbalancer"
        ),
        pytest.param("nodeport", _lb_services(APP_PODS), id="nodeport"),
        pytest.param(
            None,
            _listener_services(APP_PODS) | _lb_services(APP_PODS) | {BOOTSTRAP},
            id="disabled",
        ),
    ],
)
def test_reconcile_services_mode_switch(
    k8s_manager: K8sManager, mode: str | None, expected_deleted: set[str]
) -> None:
    existing = (
        _listener_services(APP_PODS) | _lb_services(APP_PODS) | {BOOTSTRAP} | UNRELATED_SERVICES
    )

    deleted = _reconcile(k8s_manager, existing, mode=mode)

    assert deleted == expected_deleted
    assert not deleted & UNRELATED_SERVICES


@pytest.mark.parametrize("mode", [None, "loadbalancer"])
def test_reconcile_services_without_enabled_auth(k8s_manager: K8sManager, mode) -> None:
    """Cleanup must still happen once all client relations are gone."""
    existing = _lb_services(APP_PODS) | _listener_services(APP_PODS) | {BOOTSTRAP}

    deleted = _reconcile(k8s_manager, existing, mode=mode, auth_maps=[])

    expected = existing if mode is None else _listener_services(APP_PODS) | {BOOTSTRAP}
    assert deleted == expected


def test_reconcile_services_nodeport_removes_disabled_auth(k8s_manager: K8sManager) -> None:
    """Includes mTLS and plaintext OAuth listener services."""
    existing = _listener_services(APP_PODS) | {BOOTSTRAP}

    deleted = _reconcile(k8s_manager, existing, mode="nodeport", auth_maps=[SCRAM])

    assert deleted == _listener_services(APP_PODS, ["sasl-ssl-scram", "ssl-ssl", "sasl-ssl-oauth"])


def test_reconcile_services_scale_down(k8s_manager: K8sManager) -> None:
    """Services of a unit which left the peer relation are removed."""
    existing = _lb_services(["kafka-k8s-0", "kafka-k8s-1", "kafka-k8s-2"])

    deleted = _reconcile(
        k8s_manager,
        existing,
        mode="loadbalancer",
        pod_names=APP_PODS,
    )

    assert deleted == {"kafka-k8s-2-load-balancer"}


def test_reconcile_services_list_error(k8s_manager: K8sManager) -> None:
    client = MagicMock()
    client.list.side_effect = _api_error(403)

    with patch.object(K8sManager, "client", new_callable=PropertyMock, return_value=client):
        RECONCILE_SERVICES(k8s_manager, mode=None, pod_names=APP_PODS, auth_maps=ALL_AUTH)

    client.delete.assert_not_called()


def test_advertised_listener_external_load_balancer() -> None:
    listener = Listener(auth_map=SCRAM_SSL, scope="EXTERNAL", host=LB_IP)

    assert listener.listener == "EXTERNAL_SASL_SSL_SCRAM_SHA_512://0.0.0.0:29093"
    assert listener.advertised_listener == f"EXTERNAL_SASL_SSL_SCRAM_SHA_512://{LB_IP}:9093"


def test_advertised_listener_external_nodeport() -> None:
    listener = Listener(auth_map=SCRAM, scope="EXTERNAL", host="10.30.30.10", node_port=31000)

    assert (
        listener.advertised_listener == "EXTERNAL_SASL_PLAINTEXT_SCRAM_SHA_512://10.30.30.10:31000"
    )


# --- TLS SANs ---


@pytest.mark.parametrize("lb_ip", [LB_IP, ""], ids=["provisioned", "pending"])
def test_load_balancer_ip_in_sans(
    ctx: Context, base_state: State, cluster_peer: PeerRelation, lb_ip: str
) -> None:
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    with (
        patch(
            "single_kernel_kafka.core.models.KafkaBroker.load_balancer_ip",
            new_callable=PropertyMock,
            return_value=lb_ip,
        ),
        ctx(ctx.on.config_changed(), state_in) as manager,
    ):
        charm = cast(KafkaCharm, manager.charm)
        sans_ip = charm.broker.tls_manager.build_sans()["sans_ip"]

    if lb_ip:
        assert lb_ip in sans_ip
    assert "" not in sans_ip


@pytest.mark.parametrize("mode", ["false", "nodeport"])
def test_load_balancer_not_queried_outside_lb_mode(
    base_state: State, cluster_peer: PeerRelation, mode: str
) -> None:
    """Every hook builds SANs, so other modes must not hit the K8s API for an LB."""
    config = json.loads(json.dumps(CONFIG))
    config["options"]["expose-external"]["default"] = mode
    ctx = Context(KafkaCharm, meta=METADATA, config=config, actions=ACTIONS, unit_id=0)
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    with (
        patch.object(K8sManager, "get_load_balancer_ip") as patched_get_lb_ip,
        patch.object(K8sManager, "get_service"),
        ctx(ctx.on.config_changed(), state_in) as manager,
    ):
        charm = cast(KafkaCharm, manager.charm)
        charm.broker.tls_manager.build_sans()
        _ = charm.broker.config_manager.load_balancer_listeners

    patched_get_lb_ip.assert_not_called()
