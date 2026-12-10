#!/usr/bin/env python3
# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

import copy
import dataclasses
import logging
from typing import cast
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from common.single_kernel_kafka.core.literals import (
    CONTAINER,
    PEER,
    REL_NAME,
    TLS_RELATION,
    Status,
)
from common.single_kernel_kafka.managers.auth import AuthManager
from ops.testing import Container, Context, PeerRelation, Relation, Secret, State
from tests.unit.helpers import (
    ACTIONS,
    CLUSTER_DOMAIN,
    CONFIG,
    METADATA,
    SUBSTRATE,
    SUBSTRATE_CLS,
    KafkaCharm,
    TLSArtifacts,
)

pytestmark = pytest.mark.broker


logger = logging.getLogger(__name__)


@pytest.fixture()
def base_state():
    config = {"roles": "broker,controller"}

    if SUBSTRATE == "k8s":
        state = State(
            leader=True, containers=[Container(name=CONTAINER, can_connect=True)], config=config
        )

    else:
        state = State(leader=True, config=config)

    return state


@pytest.fixture()
def ctx() -> Context:
    ctx = Context(KafkaCharm, meta=METADATA, config=CONFIG, actions=ACTIONS, unit_id=0)
    return ctx


def test_client_relation_created_adds_user(
    ctx: Context,
    base_state: State,
    kraft_data: dict[str, str],
    passwords_data: dict[str, str],
    unit_peer_tls_data: dict[str, str],
) -> None:
    # Given
    cluster_peer = PeerRelation(
        PEER, PEER, local_app_data=kraft_data | passwords_data, local_unit_data=unit_peer_tls_data
    )
    client_relation = Relation(
        REL_NAME,
        "app",
        remote_app_data={"topic": "TOPIC", "extra-user-roles": "consumer,producer"},
    )
    state_in = dataclasses.replace(base_state, relations=[cluster_peer, client_relation])

    # When
    with (
        patch(
            "single_kernel_kafka.events.broker.BrokerOperator.healthy",
            new_callable=PropertyMock,
            return_value=True,
        ),
        patch("single_kernel_kafka.managers.auth.AuthManager.add_user") as patched_add_user,
    ):
        state_out = ctx.run(ctx.on.relation_changed(client_relation), state_in)

    # Then
    secret_contents = [k for secret in state_out.secrets for k in secret.latest_content]

    patched_add_user.assert_called_once()
    assert f"relation-{client_relation.id}" in secret_contents


def test_client_relation_broken_removes_user(ctx: Context, base_state: State) -> None:
    """Checks if users are removed on clientrelationbroken hook."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER)
    client_relation = Relation(
        REL_NAME,
        "app",
        remote_app_data={"topic": "TOPIC", "extra-user-roles": "consumer,producer"},
    )
    secret = Secret(
        tracked_content={f"relation-{client_relation.id}": "password"},
        owner="app",
        label="cluster.kafka-k8s.app" if SUBSTRATE == "k8s" else "cluster.kafka.app",
    )
    state_in = dataclasses.replace(
        base_state, relations=[cluster_peer, client_relation], secrets=[secret]
    )

    # When
    with (
        patch(
            "single_kernel_kafka.events.broker.BrokerOperator.healthy",
            new_callable=PropertyMock,
            return_value=True,
        ),
        patch("single_kernel_kafka.managers.auth.AuthManager.add_user"),
        patch("single_kernel_kafka.managers.auth.AuthManager.delete_user") as patched_delete_user,
        patch(
            "single_kernel_kafka.managers.auth.AuthManager.remove_all_user_acls"
        ) as patched_remove_acls,
        patch(
            "single_kernel_kafka.managers.tls.TLSManager.trusted_certificates",
            new_callable=PropertyMock,
            return_value=[],
        ),
    ):
        state_out = ctx.run(ctx.on.relation_broken(client_relation), state_in)

    # Then
    patched_remove_acls.assert_called_once()
    patched_delete_user.assert_called_once()
    # validating username got removed, by removing the full secret
    secret_contents = [k for secret in state_out.secrets for k in secret.latest_content]
    assert f"relation-{client_relation.id}" not in secret_contents


def test_client_relation_joined_sets_necessary_relation_data(
    ctx: Context, base_state: State
) -> None:
    """Checks if all needed provider relation data is set on clientrelationjoined hook."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER)
    client_relation = Relation(
        REL_NAME,
        "app",
        remote_app_data={"topic": "TOPIC", "extra-user-roles": "consumer,producer"},
    )
    state_in = dataclasses.replace(base_state, relations=[cluster_peer, client_relation])

    # When
    with (
        patch(
            "single_kernel_kafka.events.broker.BrokerOperator.healthy",
            new_callable=PropertyMock,
            return_value=True,
        ),
        patch("single_kernel_kafka.managers.auth.AuthManager.add_user"),
        patch(f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.read"),
        patch(f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.run_bin_command"),
    ):
        state_out = ctx.run(ctx.on.relation_changed(client_relation), state_in)

    # Then
    shared_secret_contents = {
        k: v
        for secret in state_out.secrets
        for k, v in secret.latest_content.items()
        if secret.label.startswith(REL_NAME)
    }
    relation_databag = (
        state_out.get_relation(client_relation.id).local_app_data | shared_secret_contents
    )
    assert not {
        "username",
        "password",
        "endpoints",
        "data",
        "consumer-group-prefix",
        "tls",
        "topic",
    } - set(relation_databag.keys())

    assert relation_databag.get("tls", None) in ("disabled", "false")
    assert relation_databag.get("username", None) == f"relation-{client_relation.id}"
    assert relation_databag.get("consumer-group-prefix", None) == f"relation-{client_relation.id}-"


# -- MTLS tests --


def test_mtls_without_tls_relation(
    ctx: Context,
    base_state: State,
    kraft_data: dict[str, str],
    passwords_data: dict[str, str],
    unit_peer_tls_data: dict[str, str],
) -> None:
    # Given
    restart_relation = PeerRelation("restart", "rolling_op")
    client_rel_id = 11
    client_relation = Relation(
        REL_NAME,
        "app",
        id=client_rel_id,
        remote_app_data={
            "topic": "TOPIC",
            "extra-user-roles": "consumer,producer",
            "mtls-cert": "cert",
        },
    )
    cluster_peer = PeerRelation(
        PEER,
        PEER,
        local_app_data=kraft_data | passwords_data,
        local_unit_data=unit_peer_tls_data,
    )
    state_in = dataclasses.replace(
        base_state,
        relations=[cluster_peer, client_relation, restart_relation],
    )

    with (
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.read",
            return_value=["key=value"],
        ),
        patch(
            "single_kernel_kafka.events.broker.BrokerOperator.healthy",
            new_callable=PropertyMock,
            return_value=True,
        ),
        # This is for the peer relation, no client.
        patch(
            "single_kernel_kafka.managers.tls.TLSManager.get_current_sans",
            return_value={"sans_ip": ["10.10.10.10"], "sans_dns": ["dns"]},
        ),
        # Model props
        patch("single_kernel_kafka.core.models.KafkaCluster.internal_user_credentials"),
    ):
        state_out = ctx.run(ctx.on.relation_changed(client_relation), state_in)

    # Then
    assert state_out.app_status == Status.MTLS_REQUIRES_TLS.value.status


@pytest.mark.parametrize("tls_artifacts", [False, True], indirect=True)
def test_mtls_setup(
    ctx: Context,
    base_state: State,
    tls_artifacts: TLSArtifacts,
    kraft_data: dict[str, str],
    passwords_data: dict[str, str],
    unit_peer_tls_data: dict[str, str],
) -> None:
    # Given
    restart_relation = PeerRelation("restart", "rolling_op")
    client_rel_id = 21
    secret = Secret(
        tracked_content={"mtls-cert": tls_artifacts.certificate},
        label=f"kafka-client.{client_rel_id}.mtls.secret",
    )
    client_relation = Relation(
        REL_NAME,
        "app",
        id=client_rel_id,
        remote_app_data={
            "topic": "TOPIC",
            "extra-user-roles": "consumer,producer",
            "secret-mtls": secret.id,
        },
    )
    tls_relation = Relation(TLS_RELATION)
    cluster_peer = PeerRelation(
        PEER,
        PEER,
        local_app_data={f"relation-{client_relation.id}": "password"}
        | kraft_data
        | passwords_data,
        local_unit_data={"client-certificate": "cert", "client-ca-cert": "ca"}
        | unit_peer_tls_data,
    )
    state_in = dataclasses.replace(
        base_state,
        relations=[cluster_peer, client_relation, restart_relation, tls_relation],
        secrets=[secret],
    )

    with (
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.read",
            return_value=["key=value"],
        ),
        patch(
            "single_kernel_kafka.events.broker.BrokerOperator.healthy",
            new_callable=PropertyMock,
            return_value=True,
        ),
        # Model props
        patch("single_kernel_kafka.core.models.KafkaCluster.internal_user_credentials"),
        # TLSManager methods
        patch(
            "single_kernel_kafka.managers.tls.TLSManager.get_current_sans",
            return_value={"sans_ip": "ip", "sans_dns": "dns"},
        ),
        patch(
            "single_kernel_kafka.managers.tls.TLSManager.build_sans",
            return_value={"sans_ip": "ip", "sans_dns": "dns"},
        ),
        patch("single_kernel_kafka.events.tls.TLSHandler.update_truststore"),
        ctx(ctx.on.relation_changed(client_relation), state_in) as mgr,
    ):
        mock_auth_manager = MagicMock(spec=AuthManager)
        charm = cast(KafkaCharm, mgr.charm)
        charm.broker.auth_manager = mock_auth_manager
        state_out = mgr.run()

    # Then
    mock_auth_manager.update_user_acls.assert_called()
    mock_auth_manager.remove_all_user_acls.assert_called()
    assert f"relation-{client_rel_id}" in mock_auth_manager.remove_all_user_acls.call_args[0]
    assert state_out.app_status == Status.ACTIVE.value.status


def _lb_ips_by_pod(ips: dict[str, str]):
    """Patch K8sManager's `get_load_balancer_ip` using an input dict of pod -> IP mapping."""

    def _get_load_balancer_ip(self) -> str:
        return ips.get(self.pod_name, "")

    return patch(
        "single_kernel_kafka.managers.k8s.K8sManager.get_load_balancer_ip",
        autospec=True,
        side_effect=_get_load_balancer_ip,
    )


@pytest.mark.skipif(SUBSTRATE == "vm", reason="expose-external is K8s-only")
@pytest.mark.parametrize(
    "ips,expected",
    [
        pytest.param(
            {"kafka-k8s-0": "10.40.40.10", "kafka-k8s-1": "10.40.40.11"},
            {"10.40.40.10:9092", "10.40.40.11:9092"},
            id="all-provisioned",
        ),
        pytest.param(
            {"kafka-k8s-0": "10.40.40.10"},
            {"10.40.40.10:9092"},
            id="skips-pending",
        ),
        pytest.param({}, {""}, id="all-pending"),
    ],
)
def test_bootstrap_server_external_client(
    ctx: Context,
    base_state: State,
    ips: dict[str, str],
    expected: set[str],
) -> None:
    config = copy.deepcopy(CONFIG)
    config["options"]["expose-external"]["default"] = "loadbalancer"
    ctx = Context(KafkaCharm, meta=METADATA, config=config, actions=ACTIONS, unit_id=0)

    cluster_peer = PeerRelation(
        PEER,
        PEER,
        local_unit_data={"private-address": "treebeard", "cluster-domain": CLUSTER_DOMAIN},
        peers_data={1: {"private-address": "shelob", "cluster-domain": CLUSTER_DOMAIN}},
    )
    other_model_uuid = "00000000-0000-4000-8000-000000000000"
    client_rel = Relation(REL_NAME, "app", remote_model_uuid=other_model_uuid)
    state_in = dataclasses.replace(base_state, relations=[cluster_peer, client_rel])

    with _lb_ips_by_pod(ips), ctx(ctx.on.config_changed(), state_in) as manager:
        charm = cast(KafkaCharm, manager.charm)
        relation = charm.model.get_relation(REL_NAME, client_rel.id)
        assert relation
        bootstrap = charm.state.bootstrap_server_client(relation)

    assert set(bootstrap.split(",")) == expected


@pytest.mark.skipif(SUBSTRATE == "vm", reason="expose-external is K8s-only")
def test_bootstrap_server_same_model_client_is_internal(ctx: Context, base_state: State) -> None:
    client_rel = Relation(REL_NAME, "app")
    cluster_peer = PeerRelation(
        PEER,
        PEER,
        local_unit_data={
            "private-address": "treebeard",
            f"ip-{client_rel.id}": "draebeert",
            "cluster-domain": CLUSTER_DOMAIN,
        },
    )
    state_in = dataclasses.replace(base_state, relations=[cluster_peer, client_rel])

    current_lb_ip = "10.40.40.10"
    with (
        _lb_ips_by_pod({"kafka-k8s-0": current_lb_ip}),
        ctx(ctx.on.config_changed(), state_in) as manager,
    ):
        charm = cast(KafkaCharm, manager.charm)
        relation = charm.model.get_relation(REL_NAME, client_rel.id)
        assert relation
        bootstrap = charm.state.bootstrap_server_client(relation)

    assert current_lb_ip not in bootstrap
    assert (
        bootstrap
        == f"kafka-k8s-0.kafka-k8s-endpoints.{base_state.model.name}.svc.{CLUSTER_DOMAIN}:9092"
    )
