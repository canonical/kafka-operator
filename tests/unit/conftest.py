#!/usr/bin/env python3
# Copyright 2024 Canonical Ltd.
# See LICENSE file for licensing details.
import json
import socket
import time
from collections import defaultdict
from unittest.mock import Mock, PropertyMock, patch

import pytest
from common.single_kernel_kafka.core.literals import (
    CONTROLLER_USER,
    INTERNAL_USERS,
    PEER_CLUSTER_RELATION,
    SNAP_NAME,
    SUBSTRATE,
)
from common.single_kernel_kafka.managers.balancer import CruiseControlClient
from ops import JujuVersion
from ops.testing import Relation
from tests.unit.helpers import (
    CLUSTER_DOMAIN,
    MODEL_NAME,
    SUBSTRATE_CLS,
    TLSArtifacts,
    generate_tls_artifacts,
)


@pytest.fixture(scope="module")
def zk_data() -> dict[str, str]:
    return {
        "username": "glorfindel",
        "password": "mellon",
        "endpoints": "10.10.10.10",
        "database": "/kafka",
        "chroot": "/kafka",
        "uris": "10.10.10.10:2181",
        "tls": "disabled",
    }


@pytest.fixture(scope="module")
def kraft_data() -> dict[str, str]:
    tls_data = generate_tls_artifacts(sans_ip=["10.10.10.11"])
    return {
        "bootstrap-controller": "10.10.10.10:9097",
        "cluster-uuid": "random-uuid",
        "internal-ca": tls_data.ca,
        "internal-ca-key": tls_data.signing_key,
    }


@pytest.fixture(scope="module")
def unit_peer_tls_data() -> dict[str, str]:
    tls_data = generate_tls_artifacts()
    return {
        "peer-ca-cert": tls_data.ca,
        "peer-certificate": tls_data.certificate,
        "peer-private-key": tls_data.private_key,
    }


@pytest.fixture(scope="module")
def peer_cluster_rel() -> Relation:
    return Relation(PEER_CLUSTER_RELATION, "peer_cluster")


@pytest.fixture(scope="module")
def passwords_data() -> dict[str, str]:
    return {f"{user}-password": "mellon" for user in INTERNAL_USERS + [CONTROLLER_USER]}


@pytest.fixture(autouse=True)
def patched_pebble_restart(mocker):
    mocker.patch("ops.model.Container.restart")


@pytest.fixture(autouse=True)
def patched_etc_environment():
    with patch("single_kernel_kafka.managers.config.ConfigManager.set_environment") as etc_env:
        yield etc_env


@pytest.fixture(autouse=True)
def patched_relation_ip():
    with patch(
        "single_kernel_kafka.core.models.RelationState.ip",
        new_callable=PropertyMock,
        return_value="10.5.5.5",
    ):
        yield


@pytest.fixture(autouse=True)
def patched_workload(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    monkeypatch.setattr("charmlibs.pathops.LocalPath.exists", lambda _: True)
    monkeypatch.setattr("charmlibs.pathops.ContainerPath.exists", lambda _: True)
    monkeypatch.setattr("charmlibs.pathops.ContainerPath.read_text", lambda _: "")
    monkeypatch.setattr(
        f"single_kernel_kafka.workload.Workload{SUBSTRATE_CLS}.active", lambda _: True
    )
    monkeypatch.setattr(
        f"single_kernel_kafka.workload.Workload{SUBSTRATE_CLS}.write",
        lambda _, content, path: None,
    )
    monkeypatch.setattr(
        f"single_kernel_kafka.workload.Workload{SUBSTRATE_CLS}.read", lambda _, path: []
    )
    monkeypatch.setattr(
        f"single_kernel_kafka.workload.Workload{SUBSTRATE_CLS}.stop", lambda _: None
    )
    monkeypatch.setattr(
        f"single_kernel_kafka.workload.Workload{SUBSTRATE_CLS}.get_service_pid", lambda _: 1314231
    )
    monkeypatch.setattr(
        f"single_kernel_kafka.workload.Workload{SUBSTRATE_CLS}.last_restart", time.time() - 100.0
    )
    monkeypatch.setattr(
        f"single_kernel_kafka.workload.Workload{SUBSTRATE_CLS}.modify_time",
        lambda _, file: time.time() - 1000.0,
    )
    monkeypatch.setattr(
        f"single_kernel_kafka.workload.Workload{SUBSTRATE_CLS}.ping", lambda _, nodes: True
    )
    monkeypatch.setattr(
        f"single_kernel_kafka.workload.Workload{SUBSTRATE_CLS}.ips", ["10.10.10.10"]
    )
    monkeypatch.setattr(
        f"single_kernel_kafka.workload.Workload{SUBSTRATE_CLS}.ensure_ownership", lambda _: None
    )


@pytest.fixture(autouse=True)
def patched_trust(monkeypatch: pytest.MonkeyPatch):
    # patch peer_trusted_certificates here,
    # we have comprehensive unit tests in test_tls_manager
    monkeypatch.setattr(
        "single_kernel_kafka.managers.tls.TLSManager.peer_trusted_certificates", {}
    )


@pytest.fixture(autouse=True)
def patched_get_users():
    # patch AuthManager.get_users here, we have unit tests in test_auth
    with patch("single_kernel_kafka.managers.auth.AuthManager.get_users", return_value=["admin"]):
        yield


@pytest.fixture(autouse=True)
def random_uuid():
    with patch(
        "single_kernel_kafka.managers.controller.ControllerManager.generate_uuid"
    ) as gen_uuid:
        gen_uuid.return_value = "some-random-uuid"
        yield


@pytest.fixture(autouse=True)
def patched_sysctl_config():
    if SUBSTRATE == "vm":
        with patch("machine.src.charm.sysctl.Config.configure") as sysctl_config:
            yield sysctl_config
    else:
        yield


@pytest.fixture(autouse=True)
def patched_exec():
    with patch(f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.exec") as patched_exec:
        yield patched_exec


@pytest.fixture(autouse=True)
def patched_broker_active():
    with patch(
        "single_kernel_kafka.managers.controller.ControllerManager.broker_active",
        return_value=True,
    ) as _broker_active:
        yield _broker_active


@pytest.fixture()
def patched_health_machine_configured():
    if SUBSTRATE == "vm":
        with patch(
            "single_kernel_kafka.health.KafkaHealth.machine_configured", return_value=True
        ) as machine_configured:
            yield machine_configured
    else:
        yield


@pytest.fixture(autouse=True)
def juju_has_secrets(mocker):
    """Using Juju3 we should always have secrets available."""
    mocker.patch.object(JujuVersion, "has_secrets", new_callable=PropertyMock).return_value = True


@pytest.fixture
def client() -> CruiseControlClient:
    return CruiseControlClient("Beren", "Luthien")


@pytest.fixture(scope="function")
def state() -> dict:
    with open("tests/unit/data/state.json") as f:
        content = f.read()

    return json.loads(content)


@pytest.fixture(scope="function")
def kafka_cluster_state() -> dict:
    with open("tests/unit/data/kafka_cluster_state.json") as f:
        content = f.read()

    return json.loads(content)


@pytest.fixture(scope="function")
def proposal() -> dict:
    with open("tests/unit/data/proposal.json") as f:
        content = f.read()

    return json.loads(content)


@pytest.fixture(scope="function")
def user_tasks() -> dict:
    with open("tests/unit/data/user_tasks.json") as f:
        content = f.read()

    return json.loads(content)


@pytest.fixture(autouse=True)
def patched_node_ip():
    if SUBSTRATE == "k8s":
        with patch(
            "single_kernel_kafka.core.models.KafkaBroker.node_ip",
            new_callable=PropertyMock,
            return_value="10.30.30.10",
        ) as patched_node_ip:
            yield patched_node_ip
    else:
        yield


@pytest.fixture(autouse=True)
def patched_node_port():
    if SUBSTRATE == "k8s":
        with patch(
            "single_kernel_kafka.managers.k8s.K8sManager.get_listener_nodeport",
            return_value=20000,
        ) as patched_node_port:
            yield patched_node_port
    else:
        yield


@pytest.fixture(autouse=True)
def patched_reconcile_services():
    if SUBSTRATE == "k8s":
        with patch(
            "single_kernel_kafka.managers.k8s.K8sManager.reconcile_services",
        ) as patched_reconcile_services:
            yield patched_reconcile_services
    else:
        yield


@pytest.fixture(autouse=True)
def patched_snap(monkeypatch):
    cache = Mock()
    snap_mock = Mock()
    snap_mock.services = defaultdict(default_factory=lambda _: {"active": True})
    cache.return_value = {SNAP_NAME: snap_mock}
    with monkeypatch.context() as m:
        m.setattr("charms.operator_libs_linux.v2.snap.SnapCache", cache)
        yield


@pytest.fixture
def tls_artifacts(request: pytest.FixtureRequest) -> TLSArtifacts:
    return generate_tls_artifacts(with_intermediate=bool(request.param))


@pytest.fixture(autouse=True)
def mock_refresh():
    """Fixture to shunt refresh logic and events."""
    refresh_mock = Mock()
    refresh_mock.in_progress = False
    refresh_mock.unit_status_higher_priority = None
    refresh_mock.unit_status_lower_priority.return_value = None
    refresh_mock.next_unit_allowed_to_refresh = True
    refresh_mock.workload_allowed_to_start = True

    versions_mock = Mock()
    versions_mock.charm = "v1/4.0.0"
    versions_mock.workload = "4.0.0"

    with (
        patch("charm_refresh.Machines", Mock(return_value=refresh_mock)),
        patch("single_kernel_kafka.events.refresh.MachinesKafkaRefresh", Mock(return_value=None)),
        patch("charm_refresh.Kubernetes", Mock(return_value=refresh_mock)),
        patch(
            "single_kernel_kafka.events.refresh.KubernetesKafkaRefresh", Mock(return_value=None)
        ),
        patch("charm_refresh._main._RefreshVersions", Mock(return_value=versions_mock)),
    ):
        yield


@pytest.fixture(autouse=True)
def patched_addrinfo():
    with patch(
        "socket.getaddrinfo",
        return_value=[
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                f"kafka-k8s-0.kafka-k8s-endpoints.{MODEL_NAME}.svc.{CLUSTER_DOMAIN}",
                ("10.1.90.155", 0),
            )
        ],
    ) as addrinfo:
        yield addrinfo


@pytest.fixture(autouse=True)
def patched_getfqdn():
    if SUBSTRATE == "k8s":
        with patch(
            "socket.getfqdn",
            return_value=f"kafka-k8s-0.kafka-k8s-endpoints.{MODEL_NAME}.svc.{CLUSTER_DOMAIN}",
        ) as getfqdn:
            yield getfqdn
    else:
        yield
