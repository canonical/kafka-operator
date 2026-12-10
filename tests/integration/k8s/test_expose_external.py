#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Integration tests for the `expose-external` config option."""

import logging
import uuid
from pathlib import Path
from subprocess import check_output

import jubilant
import pytest
from kafka.admin import NewTopic
from single_kernel_kafka.core.literals import SECURITY_PROTOCOL_PORTS, TLS_RELATION
from single_kernel_kafka.lib.v0.client import KafkaClient
from tenacity import retry, stop_after_attempt, wait_fixed

from integration.k8s.helpers import (
    APP_NAME,
    DEFAULT_CONSTRAINTS,
    TLS_CHANNEL,
    TLS_NAME,
    get_juju_models,
    get_services,
)
from integration.k8s.helpers.jubilant import all_active_idle, deploy_cluster

logger = logging.getLogger(__name__)


# --- module-specific constants & helpers ---

INTEGRATOR_APP = "data-integrator"
NUM_BROKERS = 3
SASL_SSL_PORTS = SECURITY_PROTOCOL_PORTS["SASL_SSL", "SCRAM-SHA-512"]
BOOTSTRAP_SERVICE = f"{APP_NAME}-bootstrap"
NODEPORT_SERVICES = {
    f"{APP_NAME}-{unit_id}-{suffix}"
    for unit_id in range(NUM_BROKERS)
    for suffix in [
        "sasl-plaintext-scram",
        "sasl-ssl-scram",
        "ssl-ssl",
        "sasl-ssl-oauth",
    ]
} | {BOOTSTRAP_SERVICE}
LB_SERVICES = {f"{APP_NAME}-{unit_id}-load-balancer" for unit_id in range(NUM_BROKERS)}
MODEL_TWO = "other"


def get_credentials(juju: jubilant.Juju, app_name=INTEGRATOR_APP) -> dict[str, str]:
    """Returns the Kafka credentials from data-integrator."""
    result = juju.run(f"{app_name}/leader", "get-credentials")
    return result.results["kafka"]


@retry(wait=wait_fixed(15), stop=stop_after_attempt(20), reraise=True)
def produce_and_consume(servers: list[str], credentials: dict[str, str], cafile: Path) -> None:
    """Produces and consumes a message using an external client from the test runner."""
    topic = f"expose-external-{uuid.uuid4().hex[:8]}"
    client = KafkaClient(
        servers=servers,
        username=credentials["username"],
        password=credentials["password"],
        security_protocol="SASL_SSL",
        cafile_path=str(cafile),
        replication_factor=NUM_BROKERS,
    )
    try:
        client.create_topic(
            NewTopic(name=topic, num_partitions=NUM_BROKERS, replication_factor=NUM_BROKERS)
        )
        client.produce_message(topic_name=topic, message_content="hello")
        client.subscribe_to_topic(topic_name=topic)
        messages = [msg.value.decode() for msg in client.messages()]
    finally:
        client.close()

    assert "Message #hello" in messages, f"message not consumed from {servers}"


def assert_internal_endpoints(juju: jubilant.Juju, credentials: dict[str, str]) -> None:
    """Same-model clients must always get internal K8s DNS endpoints."""
    endpoints = credentials["endpoints"].split(",")
    assert len(endpoints) == NUM_BROKERS, endpoints
    for endpoint in endpoints:
        host, port = endpoint.rsplit(":", 1)
        assert f".{juju.model}.svc." in host, f"{endpoint} is not an internal address"
        assert int(port) == SASL_SSL_PORTS.client


def assert_external_endpoints(
    juju: jubilant.Juju, credentials: dict[str, str], mode: str | None
) -> None:
    """Remote-model clients should get external endpoints if expose-external != false."""
    if mode in ("false", "", None):
        assert_internal_endpoints(juju, credentials)
        return

    endpoints = credentials["endpoints"].split(",")
    for endpoint in endpoints:
        host, port = endpoint.rsplit(":", 1)
        assert f".{juju.model}.svc." not in host, f"{endpoint} is an internal address"
        if mode == "nodeport":
            assert int(port) != SASL_SSL_PORTS.client
        else:
            assert int(port) == SASL_SSL_PORTS.client


def set_expose_external(juju: jubilant.Juju, kafka_apps: list[str], value: str) -> None:
    """Set the `expose-external` config option to the desired `value` and wait for active|idle."""
    juju.config(APP_NAME, {"expose-external": value})
    juju.wait(
        lambda status: all_active_idle(status, *kafka_apps, TLS_NAME, INTEGRATOR_APP),
        delay=3,
        successes=10,
        timeout=1800,
    )


# --- module-specific fixtures ---


@pytest.fixture(scope="module")
def cafile(juju: jubilant.Juju, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Write `tls-ca` to a tmp file and return its path."""
    path = tmp_path_factory.mktemp("expose-external") / "ca.pem"
    path.write_text(get_credentials(juju)["tls-ca"])
    return path


@pytest.fixture(scope="module")
def juju_two():
    """Juju object for the second model."""
    models = get_juju_models()
    if MODEL_TWO not in models:
        check_output(f"juju add-model --no-switch {MODEL_TWO}", shell=True)

    return jubilant.Juju(model=MODEL_TWO)


# --- tests ---


@pytest.mark.abort_on_fail
def test_deploy(
    juju: jubilant.Juju,
    kafka_charm,
    kraft_mode,
    kafka_apps,
    test_charm_revision: int | None,
    test_charm_channel: str | None,
):
    juju.deploy(
        TLS_NAME,
        channel=TLS_CHANNEL,
        config={"ca-common-name": "kafka"},
        trust=True,
        constraints=DEFAULT_CONSTRAINTS,
    )
    juju.deploy(
        INTEGRATOR_APP,
        app=INTEGRATOR_APP,
        config={"topic-name": "__test-one", "extra-user-roles": "admin"},
        constraints=DEFAULT_CONSTRAINTS,
    )
    deploy_cluster(
        juju=juju,
        charm=kafka_charm,
        kraft_mode=kraft_mode,
        num_broker=NUM_BROKERS,
        config_broker={"expose-external": "false"},
        revision=test_charm_revision,
        channel=test_charm_channel,
    )

    juju.integrate(f"{APP_NAME}:{TLS_RELATION}", TLS_NAME)
    juju.integrate(INTEGRATOR_APP, APP_NAME)

    juju.wait(
        lambda status: all_active_idle(status, *kafka_apps, TLS_NAME, INTEGRATOR_APP),
        delay=3,
        successes=10,
        timeout=1000,
    )

    juju.offer(APP_NAME, endpoint="kafka-client")

    status = juju.status()
    assert len(status.apps[APP_NAME].units) == NUM_BROKERS


def test_deploy_data_integrator_other_model(
    juju: jubilant.Juju, juju_two: jubilant.Juju, kafka_apps
):
    juju_two.deploy(
        INTEGRATOR_APP,
        app=INTEGRATOR_APP,
        config={"topic-name": "__test-two", "extra-user-roles": "admin"},
        constraints=DEFAULT_CONSTRAINTS,
    )

    offer_name = f"admin/{juju.model}.{APP_NAME}"
    juju_two.consume(offer_name)
    juju_two.integrate(INTEGRATOR_APP, offer_name)

    juju.wait(
        lambda status: all_active_idle(status, *kafka_apps),
        delay=3,
        successes=10,
        timeout=1000,
    )


def test_no_external_services_by_default(juju: jubilant.Juju):
    services = set(get_services(model=juju.model))

    assert not services & NODEPORT_SERVICES
    assert not services & LB_SERVICES

    credentials = get_credentials(juju)
    assert credentials["tls-ca"]
    assert_internal_endpoints(juju, credentials)


def test_expose_nodeport(juju: jubilant.Juju, juju_two: jubilant.Juju, kafka_apps, cafile: Path):
    set_expose_external(juju, kafka_apps, "nodeport")

    juju.wait(
        lambda status: all_active_idle(status, *kafka_apps, INTEGRATOR_APP),
        delay=3,
        successes=20,
        timeout=1800,
    )

    services = get_services(model=juju.model)
    assert BOOTSTRAP_SERVICE in services
    for unit_id in range(NUM_BROKERS):
        assert f"{APP_NAME}-{unit_id}-sasl-ssl-scram" in services
    assert not set(services) & LB_SERVICES

    # same-model client is still served internal endpoints
    credentials = get_credentials(juju)
    assert_internal_endpoints(juju, credentials)

    # remote-model client should get nodeport endpoints
    credentials_remote = get_credentials(juju_two)
    assert_external_endpoints(juju_two, credentials_remote, mode="nodeport")

    produce_and_consume(
        servers=credentials_remote["endpoints"].split(","),
        credentials=credentials_remote,
        cafile=cafile,
    )


def test_expose_loadbalancer(
    juju: jubilant.Juju, juju_two: jubilant.Juju, kafka_apps, cafile: Path
):
    set_expose_external(juju, kafka_apps, "loadbalancer")

    juju.wait(
        lambda status: all_active_idle(status, *kafka_apps, INTEGRATOR_APP),
        delay=3,
        successes=20,
        timeout=1200,
    )

    services = get_services(model=juju.model)
    assert not set(services) & NODEPORT_SERVICES, "NodePort services were not cleaned up"
    for name in LB_SERVICES:
        svc = services[name]
        assert svc["spec"]["type"] == "LoadBalancer"
        # no owner, so the LB (and its IP) survives Pod re-creation
        assert not svc["metadata"].get("ownerReferences")
        assert {(p["port"], p["targetPort"]) for p in svc["spec"]["ports"]} >= {
            (SASL_SSL_PORTS.client, SASL_SSL_PORTS.external)
        }

    # same-model client is still served internal endpoints
    credentials = get_credentials(juju)
    assert_internal_endpoints(juju, credentials)

    # remote-model client should get load balancer endpoints
    credentials_remote = get_credentials(juju_two)
    assert_external_endpoints(juju_two, credentials_remote, mode="loadbalancer")

    for ip in credentials_remote["endpoints"].split(","):
        produce_and_consume(
            servers=[f"{ip}:{SASL_SSL_PORTS.client}"],
            credentials=credentials_remote,
            cafile=cafile,
        )


def test_disable_expose_external(juju: jubilant.Juju, kafka_apps):
    set_expose_external(juju, kafka_apps, "false")

    juju.wait(
        lambda status: all_active_idle(status, *kafka_apps, INTEGRATOR_APP),
        delay=3,
        successes=20,
        timeout=1000,
    )

    services = set(get_services(model=juju.model))
    assert not services & LB_SERVICES, "LoadBalancer services were not cleaned up"
    assert not services & NODEPORT_SERVICES

    credentials = get_credentials(juju)
    assert_internal_endpoints(juju, credentials)
