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
    CHARM_KEY,
    CONTAINER,
    JMX_EXPORTER_PORT,
    PEER,
    REL_NAME,
    TLS_RELATION,
    Status,
)
from ops.testing import Container, Context, PeerRelation, Relation, State, Storage
from tests.unit.helpers import (
    ACTIONS,
    CLUSTER_DOMAIN,
    CONFIG,
    METADATA,
    SUBSTRATE,
    SUBSTRATE_CLS,
    KafkaCharm,
)

if SUBSTRATE == "vm":
    from charms.operator_libs_linux.v0.sysctl import ApplyError
    from charms.operator_libs_linux.v2.snap import SnapError
    from common.single_kernel_kafka.core.literals import OS_REQUIREMENTS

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


@pytest.mark.skipif(SUBSTRATE == "k8s", reason="sysctl config not used on K8s")
def test_install_blocks_snap_install_failure(ctx: Context, base_state: State) -> None:
    """Checks unit goes to BlockedStatus after snap failure on install hook."""
    # Given
    state_in = base_state

    # When
    with (
        patch("single_kernel_kafka.workload.WorkloadMachine.install", return_value=False),
        patch("single_kernel_kafka.workload.WorkloadMachine.write"),
    ):
        state_out = ctx.run(ctx.on.install(), state_in)

    # Then
    assert state_out.unit_status == Status.SNAP_NOT_INSTALLED.value.status


def test_install_sets_env_vars(ctx: Context, base_state: State, patched_etc_environment) -> None:
    """Checks KAFKA_OPTS and other vars are written to /etc/environment on install hook."""
    # Given
    state_in = base_state

    # When
    with patch(f"single_kernel_kafka.workload.Workload{SUBSTRATE_CLS}.install"):
        _ = ctx.run(ctx.on.install(), state_in)

    # Then
    patched_etc_environment.assert_called_once()


@pytest.mark.skipif(SUBSTRATE == "k8s", reason="sysctl config not used on K8s")
def test_install_configures_os(ctx: Context, base_state: State, patched_sysctl_config) -> None:
    # Given
    state_in = base_state

    # When
    with patch("single_kernel_kafka.workload.WorkloadMachine.install"):
        _ = ctx.run(ctx.on.install(), state_in)

    # Then
    patched_sysctl_config.assert_called_once_with(OS_REQUIREMENTS)


@pytest.mark.skipif(SUBSTRATE == "k8s", reason="sysctl config not used on K8s")
def test_install_sets_status_if_os_config_fails(
    ctx: Context, base_state: State, patched_sysctl_config
) -> None:
    # Given
    state_in = base_state

    # When
    with patch("single_kernel_kafka.workload.WorkloadMachine.install"):
        patched_sysctl_config.side_effect = ApplyError("Error setting values")
        state_out = ctx.run(ctx.on.install(), state_in)

    # Then
    assert state_out.unit_status == Status.SYSCONF_NOT_POSSIBLE.value.status


def test_ready_to_start_maintenance_no_peer_relation(ctx: Context, base_state: State) -> None:
    # Given
    state_in = base_state

    # When
    state_out = ctx.run(ctx.on.start(), state_in)

    # Then
    assert state_out.unit_status == Status.NO_PEER_RELATION.value.status


def test_ready_to_start_blocks_no_controller_relation(ctx: Context, base_state: State) -> None:
    # Given
    cluster_peer = PeerRelation(PEER, PEER)
    state_in = dataclasses.replace(
        base_state, relations=[cluster_peer], config={"roles": "broker"}
    )

    # When
    state_out = ctx.run(ctx.on.start(), state_in)

    # Then
    assert state_out.unit_status == Status.MISSING_MODE.value.status


def test_ready_to_start_waits_no_broker_data(
    ctx: Context, base_state: State, peer_cluster_rel: Relation
) -> None:
    # Given
    cluster_peer = PeerRelation(PEER, PEER)
    state_in = dataclasses.replace(
        base_state, relations=[cluster_peer, peer_cluster_rel], config={"roles": "controller"}
    )

    # When
    state_out = ctx.run(ctx.on.start(), state_in)

    # Then
    assert state_out.unit_status == Status.NO_PEER_CLUSTER_CA.value.status


def test_ready_to_start_succeeds(
    ctx: Context, base_state: State, passwords_data: dict[str, str]
) -> None:
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=passwords_data)
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    # When
    with (
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.active", return_value=True
        ),
        patch(f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.write"),
        patch(f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.start") as patched_start,
        patch("single_kernel_kafka.events.broker.BrokerOperator._on_update_status", autospec=True),
    ):
        ctx.run(ctx.on.start(), state_in)

    # Then
    assert patched_start.call_count


def test_healthy_fails_if_not_ready_to_start(
    ctx: Context, base_state: State, passwords_data: dict[str, str]
) -> None:
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=passwords_data | {"tls": "enabled"})
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    # When
    with ctx(ctx.on.start(), state_in) as manager:
        charm = cast(KafkaCharm, manager.charm)
        assert not charm.broker.healthy


def test_healthy_fails_if_snap_not_active(
    ctx: Context, base_state: State, passwords_data: dict[str, str], kraft_data: dict[str, str]
) -> None:
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=passwords_data | kraft_data)
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    # When
    with (
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.active", return_value=False
        ) as patched_snap_active,
        patch(f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.start"),
        ctx(ctx.on.start(), state_in) as manager,
    ):
        charm = cast(KafkaCharm, manager.charm)
        assert not charm.broker.healthy
        state_out = manager.run()

    # Then
    assert patched_snap_active.call_count
    assert state_out.unit_status == Status.SERVICE_NOT_RUNNING.value.status


def test_healthy_succeeds(ctx: Context, base_state: State, passwords_data: dict[str, str]):
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=passwords_data)
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    with (
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.active", return_value=True
        ),
        ctx(ctx.on.start(), state_in) as manager,
    ):
        charm = cast(KafkaCharm, manager.charm)
        _ = manager.run()
        assert charm.broker.healthy


def test_start_sets_necessary_config(
    ctx: Context, base_state: State, passwords_data: dict[str, str]
) -> None:
    """Checks event writes all needed config to unit on start hook."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=passwords_data)
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    # When
    with (
        # NOTE: Patching `active` cuts the hook short, as we are only testing properties being set.
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.active", return_value=False
        ),
        patch("single_kernel_kafka.managers.auth.AuthManager.add_user"),
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.set_server_properties"
        ) as patched_server_properties,
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.set_client_properties"
        ) as patched_client_properties,
        patch(f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.start"),
    ):
        ctx.run(ctx.on.start(), state_in)

    # Then
    patched_server_properties.assert_called()
    patched_client_properties.assert_called()


@pytest.mark.skipif(SUBSTRATE == "vm", reason="cluster-domain only set on Kubernetes")
def test_start_sets_cluster_domain(
    ctx: Context, base_state: State, passwords_data: dict[str, str]
) -> None:
    """Checks the K8s cluster-domain is cached to the unit databag on start."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=passwords_data)
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    # When
    with (
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.active", return_value=False
        ),
        patch(f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.start"),
    ):
        state_out = ctx.run(ctx.on.start(), state_in)

    # Then
    assert (
        state_out.get_relation(cluster_peer.id).local_unit_data.get("cluster-domain")
        == CLUSTER_DOMAIN
    )


@pytest.mark.skipif(SUBSTRATE == "vm", reason="pebble layer not used on vm")
def test_start_sets_pebble_layer(
    ctx: Context, base_state: State, zk_data: dict[str, str], passwords_data: dict[str, str]
) -> None:
    """Checks layer is the expected at start."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=passwords_data)
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    # When
    with (
        # NOTE: Patching `active` cuts the hook short, as we are only testing layer being set.
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.active", return_value=False
        ),
        patch("single_kernel_kafka.managers.auth.AuthManager.add_user"),
        patch("single_kernel_kafka.managers.config.ConfigManager.set_server_properties"),
        patch("single_kernel_kafka.managers.config.ConfigManager.set_client_properties"),
        patch(f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.start"),
        ctx(ctx.on.start(), state_in) as manager,
    ):
        charm = cast(KafkaCharm, manager.charm)
        extra_opts = [
            f"-javaagent:{charm.workload.paths.jmx_prometheus_javaagent}={JMX_EXPORTER_PORT}:{charm.workload.paths.jmx_prometheus_config}",
        ]
        command = f"{charm.workload.paths.binaries_path}/bin/kafka-server-start.sh {charm.workload.paths.server_properties}"
        expected_plan = {
            "description": "Pebble config layer for kafka",
            "services": {
                CONTAINER: {
                    "override": "merge",
                    "summary": "kafka",
                    "command": command,
                    "startup": "enabled",
                    "user": "kafka",
                    "group": "kafka",
                    "environment": {
                        "KAFKA_OPTS": " ".join(extra_opts),
                        "JAVA_HOME": "/usr/lib/jvm/java-21-openjdk-amd64",
                        "LOG_DIR": charm.workload.paths.logs_path,
                    },
                },
                "python-exporter": {
                    "command": "python3 -c 'import ckp; ckp.main()'",
                    "environment": {
                        "CONFIG_FILE": charm.workload.paths.client_properties,
                        "PYTHONPATH": "/opt/python-exporter/lib/python3.12/site-packages/",
                        "SUBSTRATE": "k8s",
                    },
                    "override": "merge",
                    "startup": "enabled",
                    "summary": "Python exporter service",
                },
            },
            "summary": "kafka layer",
        }
        found_plan = charm.broker.workload.layer.to_dict()

    # Then
    assert expected_plan == found_plan


def test_start_does_not_start_if_not_ready(ctx: Context, base_state: State) -> None:
    """Checks snap service does not start before ready on start hook."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER)
    state_in = dataclasses.replace(
        base_state, relations=[cluster_peer], config={"roles": "controller"}
    )

    # When
    with (
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.start"
        ) as patched_start_snap_service,
        patch("ops.framework.EventBase.defer") as patched_defer,
    ):
        _ = ctx.run(ctx.on.start(), state_in)

    # Then
    patched_start_snap_service.assert_not_called()
    patched_defer.assert_called()


def test_start_does_not_start_if_leader_has_not_set_creds(ctx: Context, base_state: State) -> None:
    """Checks snap service does not start without inter-broker creds on start hook."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data={"sync-password": "mellon"})
    state_in = dataclasses.replace(base_state, relations=[cluster_peer], leader=False)

    # When
    with (
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.start"
        ) as patched_start_snap_service,
    ):
        state_out = ctx.run(ctx.on.start(), state_in)

    # Then
    patched_start_snap_service.assert_not_called()
    assert state_out.unit_status == Status.NO_INTERNAL_TLS.value.status


def test_update_status_blocks_if_broker_not_active(
    ctx: Context,
    base_state: State,
    kraft_data: dict[str, str],
    passwords_data: dict[str, str],
    unit_peer_tls_data: dict[str, str],
):
    # Given
    cluster_peer = PeerRelation(
        PEER, PEER, local_unit_data=unit_peer_tls_data, local_app_data=kraft_data | passwords_data
    )
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    # When
    with (
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.active", return_value=True
        ),
        patch(
            "single_kernel_kafka.managers.controller.ControllerManager.broker_active",
            return_value=False,
        ) as patched_broker_active,
    ):
        state_out = ctx.run(ctx.on.update_status(), state_in)

    # Then
    patched_broker_active.assert_called()
    assert state_out.unit_status == Status.BROKER_NOT_CONNECTED.value.status


@pytest.mark.skipif(SUBSTRATE == "k8s", reason="machine health checks not used on K8s")
def test_update_status_blocks_if_machine_not_configured(
    ctx: Context, base_state: State, passwords_data: dict[str, str]
) -> None:
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=passwords_data)
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    # When

    with (
        patch(
            "single_kernel_kafka.health.KafkaHealth.machine_configured", side_effect=SnapError()
        ),
        patch("single_kernel_kafka.events.broker.BrokerOperator.healthy", return_value=True),
    ):
        state_out = ctx.run(ctx.on.update_status(), state_in)

    # Then
    assert state_out.unit_status == Status.SERVICE_NOT_RUNNING.value.status


@pytest.mark.skipif(SUBSTRATE == "k8s", reason="sysctl config not used on K8s")
def test_update_status_sets_sysconf_warning(
    ctx: Context,
    base_state: State,
    passwords_data: dict[str, str],
    kraft_data: dict[str, str],
    unit_peer_tls_data: dict[str, str],
) -> None:
    # Given
    cluster_peer = PeerRelation(
        PEER, PEER, local_unit_data=unit_peer_tls_data, local_app_data=passwords_data | kraft_data
    )
    state_in = dataclasses.replace(base_state, relations=[cluster_peer], config=base_state.config)

    # When
    with (
        patch("single_kernel_kafka.workload.KafkaWorkloadMachine.active", return_value=True),
        patch("single_kernel_kafka.health.KafkaHealth.machine_configured", return_value=False),
    ):
        state_out = ctx.run(ctx.on.update_status(), state_in)

    # Then
    assert state_out.unit_status == Status.SYSCONF_NOT_OPTIMAL.value.status


def test_update_status_sets_active(
    ctx: Context,
    base_state: State,
    passwords_data: dict[str, str],
    kraft_data: dict[str, str],
    unit_peer_tls_data: dict[str, str],
    patched_health_machine_configured,
) -> None:
    # Given
    cluster_peer = PeerRelation(
        PEER, PEER, local_unit_data=unit_peer_tls_data, local_app_data=passwords_data | kraft_data
    )
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    # When
    with patch(
        f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.active", return_value=True
    ):
        state_out = ctx.run(ctx.on.update_status(), state_in)

    # Then
    assert state_out.unit_status == Status.ACTIVE.value.status


@pytest.mark.skipif(SUBSTRATE == "k8s", reason="multiple storage not supported in K8s")
def test_storage_add_does_nothing_if_snap_not_active(
    ctx: Context, base_state: State, passwords_data: dict[str, str]
) -> None:
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=passwords_data)
    storage = Storage("data")
    state_in = dataclasses.replace(base_state, relations=[cluster_peer], storages=[storage])

    # When
    with (
        patch("single_kernel_kafka.workload.KafkaWorkloadMachine.active", return_value=False),
        patch("charm.KafkaCharm._disable_enable_restart_broker") as patched_restart,
    ):
        ctx.run(ctx.on.storage_attached(storage), state_in)

    # Then
    assert patched_restart.call_count == 0


@pytest.mark.skipif(SUBSTRATE == "k8s", reason="multiple storage not supported in K8s")
def test_storage_add_when_service_not_healthy(
    ctx: Context, base_state: State, kraft_data: dict[str, str], passwords_data: dict[str, str]
) -> None:
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=passwords_data | kraft_data)
    storage = Storage("data")
    state_in = dataclasses.replace(base_state, relations=[cluster_peer], storages=[storage])

    # When
    with (
        patch("single_kernel_kafka.workload.KafkaWorkloadMachine.active", return_value=True),
        patch("single_kernel_kafka.events.broker.BrokerOperator.healthy", return_value=False),
        patch("charm.KafkaCharm._disable_enable_restart_broker") as patched_restart,
    ):
        ctx.run(ctx.on.storage_attached(storage), state_in)

    # Then
    assert patched_restart.call_count == 0


@pytest.mark.skipif(SUBSTRATE == "k8s", reason="multiple storage not supported in K8s")
def test_storage_add(
    ctx: Context, base_state: State, kraft_data: dict[str, str], passwords_data: dict[str, str]
) -> None:
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=passwords_data | kraft_data)
    restart_peer = PeerRelation("restart", "restart")
    storage = Storage("data")
    state_in = dataclasses.replace(
        base_state, relations=[cluster_peer, restart_peer], storages=[storage]
    )

    # When
    with (
        patch("single_kernel_kafka.workload.KafkaWorkloadMachine.active", return_value=True),
        patch("single_kernel_kafka.events.broker.BrokerOperator.healthy", return_value=True),
        patch("single_kernel_kafka.managers.config.ConfigManager.set_server_properties"),
        patch("single_kernel_kafka.managers.config.ConfigManager.set_client_properties"),
        patch("single_kernel_kafka.managers.config.ConfigManager.set_environment"),
        patch(
            "single_kernel_kafka.managers.controller.ControllerManager.format_storages"
        ) as patched_format_storages,
        patch(
            "single_kernel_kafka.workload.KafkaWorkloadMachine.read", return_value=["gandalf=grey"]
        ),
        patch(
            "single_kernel_kafka.workload.KafkaWorkloadMachine.disable_enable"
        ) as patched_disable_enable,
        patch("single_kernel_kafka.workload.KafkaWorkloadMachine.start") as patched_start,
        patch("ops.framework.EventBase.defer") as patched_defer,
    ):
        ctx.run(ctx.on.storage_attached(storage), state_in)

    # Then
    assert patched_format_storages.call_count == 1
    assert patched_disable_enable.call_count == 1
    assert patched_start.call_count == 1
    assert patched_defer.call_count == 0


def test_config_changed_updates_server_properties(ctx: Context, base_state: State) -> None:
    """Checks that new charm/unit config writes server config to unit on config changed hook."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER)
    restart_peer = PeerRelation("restart", "rolling_op")
    state_in = dataclasses.replace(
        base_state,
        relations=[cluster_peer, restart_peer],
    )

    # When
    with (
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.server_properties",
            new_callable=PropertyMock,
            return_value=["gandalf=white"],
        ),
        patch("single_kernel_kafka.events.broker.BrokerOperator.healthy", return_value=True),
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.read",
            return_value=["gandalf=grey"],
        ),
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.set_server_properties"
        ) as set_server_properties,
        patch("single_kernel_kafka.managers.config.ConfigManager.set_client_properties"),
        patch(
            "charms.rolling_ops.v0.rollingops.RollingOpsManager._on_run_with_lock", autospec=True
        ),
    ):
        ctx.run(ctx.on.config_changed(), state_in)

    # Then
    set_server_properties.assert_called_once()


def test_config_changed_requests_new_certificate(
    ctx: Context, base_state: State, kraft_data: dict[str, str], passwords_data: dict[str, str]
) -> None:
    """Checks that if there is a diff in SANs, that a new certificate is requested."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=kraft_data | passwords_data)
    restart_peer = PeerRelation("restart", "rolling_op")
    client_tls_rel = Relation(TLS_RELATION, "tls-certificates")
    state_in = dataclasses.replace(
        base_state,
        relations=[cluster_peer, restart_peer, client_tls_rel],
    )

    # When
    with (
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.server_properties",
            new_callable=PropertyMock,
            return_value=["gandalf=white"],
        ),
        patch("single_kernel_kafka.events.broker.BrokerOperator.healthy", return_value=True),
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.read",
            return_value=["gandalf=grey"],
        ),
        patch("single_kernel_kafka.managers.config.ConfigManager.set_client_properties"),
        patch(
            "single_kernel_kafka.managers.tls.TLSManager.get_current_sans",
            return_value={"sans_ip": ["10.10.10.11"], "sans_dns": ["denethor"]},
        ),
        patch(
            "single_kernel_kafka.managers.tls.TLSManager.build_sans",
            return_value={"sans_ip": ["10.10.10.11"], "sans_dns": ["aragorn"]},
        ),
        patch(
            "charms.rolling_ops.v0.rollingops.RollingOpsManager._on_run_with_lock", autospec=True
        ),
    ):
        state_out = ctx.run(ctx.on.config_changed(), state_in)

    # Then
    # A new CSR should have been created and saved in unit databag, since TLS requirer mode is UNIT
    assert (
        "certificate_signing_requests" in state_out.get_relation(client_tls_rel.id).local_unit_data
    )


# @pytest.mark.skip
def test_config_changed_does_not_request_new_certificate_for_slashes(
    ctx: Context, base_state: State, kraft_data: dict[str, str], passwords_data: dict[str, str]
) -> None:
    """Checks that if there is a diff in SANs, that a new certificate is not requested if the SAN was the unit|app name."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER, local_app_data=kraft_data | passwords_data)
    restart_peer = PeerRelation("restart", "rolling_op")
    client_tls_rel = Relation(TLS_RELATION, "tls-certificates")
    state_in = dataclasses.replace(
        base_state,
        relations=[cluster_peer, restart_peer, client_tls_rel],
    )

    # When
    with (
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.server_properties",
            new_callable=PropertyMock,
            return_value=["gandalf=white"],
        ),
        patch("single_kernel_kafka.events.broker.BrokerOperator.healthy", return_value=True),
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.read",
            return_value=["gandalf=grey"],
        ),
        patch("single_kernel_kafka.managers.config.ConfigManager.set_client_properties"),
        patch(
            "single_kernel_kafka.managers.tls.TLSManager.get_current_sans",
            return_value={"sans_ip": ["10.10.10.11"], "sans_dns": [CHARM_KEY]},
        ),
        patch(
            "single_kernel_kafka.managers.tls.TLSManager.build_sans",
            return_value={"sans_ip": ["10.10.10.11"], "sans_dns": [f"{CHARM_KEY}/0"]},
        ),
        patch(
            "charms.rolling_ops.v0.rollingops.RollingOpsManager._on_run_with_lock", autospec=True
        ),
    ):
        state_out = ctx.run(ctx.on.config_changed(), state_in)

    # Then
    # No CSR is expected here
    assert (
        "certificate_signing_requests"
        not in state_out.get_relation(client_tls_rel.id).local_unit_data
    )


def test_config_changed_updates_client_properties(ctx: Context, base_state: State) -> None:
    """Checks that new charm/unit config writes client config to unit on config changed hook."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER)
    restart_peer = PeerRelation("restart", "rolling_op")
    state_in = dataclasses.replace(base_state, relations=[cluster_peer, restart_peer])

    # When
    with (
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.client_properties",
            new_callable=PropertyMock,
            return_value=["gandalf=white"],
        ),
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.server_properties",
            new_callable=PropertyMock,
            return_value=["sauron=bad"],
        ),
        patch("single_kernel_kafka.events.broker.BrokerOperator.healthy", return_value=True),
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.read",
            return_value=["gandalf=grey"],
        ),
        patch("single_kernel_kafka.managers.config.ConfigManager.set_server_properties"),
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.set_client_properties"
        ) as set_client_properties,
        patch(
            "charms.rolling_ops.v0.rollingops.RollingOpsManager._on_run_with_lock", autospec=True
        ),
    ):
        ctx.run(ctx.on.config_changed(), state_in)

    # Then
    set_client_properties.assert_called()


def test_config_changed_updates_client_data(ctx: Context, base_state: State) -> None:
    """Checks that provided relation data updates on config changed hook."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER)
    restart_peer = PeerRelation("restart", "rolling_op")
    client = Relation(REL_NAME, REL_NAME)
    state_in = dataclasses.replace(base_state, relations=[cluster_peer, restart_peer, client])

    # When
    with (
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.server_properties",
            new_callable=PropertyMock,
            return_value=["gandalf=white"],
        ),
        patch("single_kernel_kafka.events.broker.BrokerOperator.healthy", return_value=True),
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.read",
            return_value=["gandalf=white"],
        ),
        patch("single_kernel_kafka.events.provider.KafkaProvider.reconcile") as patched_reconcile,
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.set_client_properties"
        ) as patched_set_client_properties,
        patch(
            "charms.rolling_ops.v0.rollingops.RollingOpsManager._on_run_with_lock", autospec=True
        ),
    ):
        ctx.run(ctx.on.config_changed(), state_in)

    # Then
    patched_set_client_properties.assert_called()
    patched_reconcile.assert_called()


def test_config_changed_restarts(ctx: Context, base_state: State) -> None:
    """Checks units rolling-restat on config changed hook."""
    # Given
    cluster_peer = PeerRelation(PEER, PEER)
    restart_peer = PeerRelation("restart", "rolling_op")
    state_in = dataclasses.replace(base_state, relations=[cluster_peer, restart_peer])

    with (
        patch(
            "single_kernel_kafka.managers.config.ConfigManager.server_properties",
            new_callable=PropertyMock,
            return_value=["gandalf=grey"],
        ),
        patch("single_kernel_kafka.events.broker.BrokerOperator.healthy", return_value=True),
        patch(
            f"single_kernel_kafka.workload.KafkaWorkload{SUBSTRATE_CLS}.read",
            return_value=["gandalf=white"],
        ),
        patch("single_kernel_kafka.managers.auth.AuthManager.add_user"),
        patch("single_kernel_kafka.managers.config.ConfigManager.set_server_properties"),
        patch(
            "charms.rolling_ops.v0.rollingops.RollingOpsManager._on_run_with_lock", autospec=True
        ) as patched_restart_lib,
    ):

        ctx.run(ctx.on.config_changed(), state_in)
        patched_restart_lib.assert_called_once()
        pass


@pytest.mark.skipif(SUBSTRATE == "k8s", reason="sysctl config not used on K8s")
def test_on_remove_sysctl_is_deleted(ctx: Context, base_state: State):
    # Given
    cluster_peer = PeerRelation(PEER, PEER)
    state_in = dataclasses.replace(base_state, relations=[cluster_peer])

    # When
    with patch("charm.sysctl.Config.remove") as patched_sysctl_remove:
        ctx.run(ctx.on.remove(), state_in)

    # Then
    patched_sysctl_remove.assert_called_once()


# K8s update external services


@pytest.mark.skipif(SUBSTRATE == "vm", reason="LoadBalancer is K8s-only")
def test_update_external_services_no_auth_skips_apply(
    ctx: Context, base_state: State, patched_reconcile_services: MagicMock
) -> None:
    """Without client relations there are no ports, and K8s rejects port-less Services."""
    config = copy.deepcopy(CONFIG)
    config["options"]["expose-external"]["default"] = "loadbalancer"
    ctx = Context(KafkaCharm, meta=METADATA, config=config, actions=ACTIONS, unit_id=0)
    with (
        patch("single_kernel_kafka.managers.k8s.K8sManager.get_load_balancer_ip", return_value=""),
        patch("single_kernel_kafka.managers.k8s.K8sManager.apply_service") as patched_apply,
        ctx(ctx.on.config_changed(), base_state) as manager,
    ):
        charm = cast(KafkaCharm, manager.charm)
        charm.broker.update_external_services()

    patched_apply.assert_not_called()
    # cleanup still happens
    patched_reconcile_services.assert_called_with(
        mode="loadbalancer", pod_names=["kafka-k8s-0"], auth_maps=[]
    )


@pytest.mark.skipif(SUBSTRATE == "vm", reason="LoadBalancer is K8s-only")
def test_update_external_services_applies_load_balancer(
    ctx: Context,
    base_state: State,
    patched_reconcile_services: MagicMock,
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
    state_in = dataclasses.replace(base_state, relations=[cluster_peer, Relation(REL_NAME, "app")])

    with (
        patch("single_kernel_kafka.managers.k8s.K8sManager.get_load_balancer_ip", return_value=""),
        patch("single_kernel_kafka.managers.k8s.K8sManager.apply_service") as patched_apply,
        ctx(ctx.on.config_changed(), state_in) as manager,
    ):
        charm = cast(KafkaCharm, manager.charm)
        charm.broker.update_external_services()

    reconcile_kwargs = patched_reconcile_services.call_args.kwargs
    assert reconcile_kwargs["mode"] == "loadbalancer"
    assert sorted(reconcile_kwargs["pod_names"]) == ["kafka-k8s-0", "kafka-k8s-1"]
    patched_apply.assert_called()
    service = patched_apply.call_args.kwargs["service"]
    assert service.spec.type == "LoadBalancer"
    assert service.metadata.name == "kafka-k8s-0-load-balancer"


@pytest.mark.skipif(SUBSTRATE == "vm", reason="LoadBalancer is K8s-only")
def test_update_external_services_non_leader_skips_reconcile(
    ctx: Context,
    base_state: State,
    patched_reconcile_services: MagicMock,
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
    state_in = dataclasses.replace(
        base_state, leader=False, relations=[cluster_peer, Relation(REL_NAME, "app")]
    )

    with (
        patch("single_kernel_kafka.managers.k8s.K8sManager.get_load_balancer_ip", return_value=""),
        patch("single_kernel_kafka.managers.k8s.K8sManager.apply_service") as patched_apply,
        ctx(ctx.on.config_changed(), state_in) as manager,
    ):
        charm = cast(KafkaCharm, manager.charm)
        patched_reconcile_services.reset_mock()
        charm.broker.update_external_services()

    patched_reconcile_services.assert_not_called()
    # non-leaders still create their own LB
    patched_apply.assert_called_once()
