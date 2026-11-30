#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import logging
import time

from jubilant_adapters import JujuFixture
from single_kernel_kafka.core.literals import ConnectStatus

from integration.connect_machine.helpers import (
    APP_NAME,
    DEFAULT_API_PORT,
    DEFAULT_CONSTRAINTS,
    KAFKA_APP,
    ZOOKEEPER_APP,
    ZOOKEEPER_CHANNEL,
    check_connect_endpoints_status,
)

logger = logging.getLogger(__name__)


KAFKA_INCOMPATIBLE_REV = 267
KAFKA_COMPATIBLE_REV = 279
KAFKA_APP_COMPAT = "kafka-coloc"
APP_NAME_COMPAT = "connect-coloc"


def test_deploy_with_incompatible_kafka(
    juju: JujuFixture,
    kafka_connect_charm,
    test_charm_revision: int | None,
    test_charm_channel: str | None,
):
    """Deploys kafka-connect charm co-located with kafka."""
    # deploy old, incompatible rev. of kafka alongside zk
    juju.ext.model.deploy(
        ZOOKEEPER_APP,
        channel=ZOOKEEPER_CHANNEL,
        application_name=ZOOKEEPER_APP,
        num_units=1,
        constraints=DEFAULT_CONSTRAINTS,
    )
    juju.ext.model.deploy(
        KAFKA_APP,
        channel="3/stable",
        revision=KAFKA_INCOMPATIBLE_REV,
        application_name=KAFKA_APP,
        num_units=1,
        constraints=DEFAULT_CONSTRAINTS,
    )

    # integrate kafka & zk, wait for active/idle
    juju.integrate(KAFKA_APP, ZOOKEEPER_APP)
    juju.ext.model.wait_for_idle(
        apps=[KAFKA_APP, ZOOKEEPER_APP], status="active", timeout=1000, idle_period=30
    )

    # get kafka machine ID
    status = juju.status()
    kafka_unit = next(iter(status.apps[KAFKA_APP].units))
    kafka_machine = status.apps[KAFKA_APP].units[kafka_unit].machine

    # deploy connect to the kafka's machine
    juju.deploy(
        kafka_connect_charm,
        to=kafka_machine,
        revision=test_charm_revision,
        channel=test_charm_channel,
    )

    time.sleep(10)
    juju.integrate(APP_NAME, KAFKA_APP)

    with juju.ext.fast_forward(fast_interval="60s"):
        juju.ext.model.wait_for_idle(apps=[APP_NAME, KAFKA_APP], idle_period=60, timeout=1000)

    app_status = juju.status().apps[APP_NAME].app_status
    assert app_status.current == "blocked"
    assert app_status.message == ConnectStatus.CANNOT_COLOCATE.value.status.message


def test_deploy_with_compatible_kafka(
    juju: JujuFixture,
    kafka_connect_charm,
    test_charm_revision: int | None,
    test_charm_channel: str | None,
):
    # deploy kafka
    juju.ext.model.deploy(
        KAFKA_APP,
        channel="3/edge/pr-624",  # FIXME: replace with 3/edge when released
        revision=KAFKA_COMPATIBLE_REV,
        application_name=KAFKA_APP_COMPAT,
        num_units=1,
        constraints=DEFAULT_CONSTRAINTS,
    )

    # integrate with zk and wait for active/idle
    juju.integrate(KAFKA_APP_COMPAT, ZOOKEEPER_APP)
    juju.ext.model.wait_for_idle(
        apps=[KAFKA_APP_COMPAT, ZOOKEEPER_APP], status="active", timeout=1000, idle_period=30
    )

    # get kafka machine ID
    status = juju.status()
    kafka_unit = next(iter(status.apps[KAFKA_APP_COMPAT].units))
    kafka_machine = status.apps[KAFKA_APP_COMPAT].units[kafka_unit].machine

    # deploy connect to the kafka's machine
    juju.deploy(
        kafka_connect_charm,
        app=APP_NAME_COMPAT,
        to=kafka_machine,
        revision=test_charm_revision,
        channel=test_charm_channel,
    )

    # integrate kafka & connect and wait for idle
    time.sleep(10)
    juju.integrate(APP_NAME_COMPAT, KAFKA_APP_COMPAT)
    with juju.ext.fast_forward(fast_interval="60s"):
        juju.ext.model.wait_for_idle(
            apps=[APP_NAME_COMPAT, KAFKA_APP], idle_period=60, timeout=1000
        )

    app_status = juju.status().apps[APP_NAME_COMPAT].app_status
    assert app_status.current == "active"

    check_connect_endpoints_status(juju, app_name=APP_NAME_COMPAT, port=DEFAULT_API_PORT)
