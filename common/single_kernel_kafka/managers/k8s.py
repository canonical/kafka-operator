#!/usr/bin/env python3
# Copyright 2024 Canonical Ltd.
# See LICENSE file for licensing details.

"""Manager for handling Kafka Kubernetes resources for a single Kafka pod."""

import json
import logging
import math
import re
import socket
import time
from collections.abc import Iterable
from functools import cache

from lightkube.core.client import Client
from lightkube.core.exceptions import ApiError
from lightkube.models.core_v1 import ServicePort, ServiceSpec
from lightkube.models.meta_v1 import ObjectMeta, OwnerReference
from lightkube.resources.core_v1 import Node, Pod, Service

from ..core.literals import SECURITY_PROTOCOL_PORTS, AuthMap, AuthMechanism

# default logging from lightkube httpx requests is very noisy
logging.getLogger("lightkube").setLevel(logging.CRITICAL)
logging.getLogger("httpx").setLevel(logging.CRITICAL)
logging.getLogger("httpcore").setLevel(logging.CRITICAL)

logger = logging.getLogger(__name__)


class K8sManager:
    """Manager for handling Kafka Kubernetes resources for a single Kafka pod."""

    def __init__(
        self,
        pod_name: str,
        namespace: str,
    ):
        self.pod_name = pod_name
        self.app_name = "-".join(pod_name.split("-")[:-1])
        self.namespace = namespace
        self.bootstrap_service_name = f"{self.app_name}-bootstrap"
        self.short_auth_mechanism_mapping: dict[AuthMechanism, str] = {
            "SCRAM-SHA-512": "scram",
            "OAUTHBEARER": "oauth",
            "SSL": "ssl",
        }

    def __eq__(self, other: object) -> bool:
        """__eq__ dunder.

        Needed to get an cache hit on calls on the same method from different instances of K8sManager
        as `self` is passed to methods.
        """
        return isinstance(other, K8sManager) and self.__dict__ == other.__dict__

    def __hash__(self) -> int:
        """__hash__ dunder.

        K8sManager needs to be hashable so that `self` can be passed to the 'dict-like' cache.
        """
        return hash(json.dumps(self.__dict__, sort_keys=True))

    @property
    def client(self) -> Client:
        """The Lightkube client."""
        return Client(  # pyright: ignore[reportArgumentType]
            field_manager=self.pod_name,
            namespace=self.namespace,
        )

    @property
    def cluster_domain(self) -> str:
        """The DNS domain of the K8s cluster, e.g `cluster.local`.

        Taken from this Pod's own FQDN, as the domain is cluster-configurable.
        """
        try:
            addrinfo_domain = socket.getaddrinfo(
                self.pod_name,
                None,
                family=socket.AF_UNSPEC,
                flags=socket.AI_CANONNAME,
                type=socket.SOCK_STREAM,
            )
            addrinfo_domain = addrinfo_domain[0][3].split(".svc.")[1]
        except socket.gaierror:
            logger.exception("Unable to getaddrinfo, possibly coredns not up")
            addrinfo_domain = ""  # fallback to getfqdn

        getfqdn_domain = socket.getfqdn().split(".svc.")[1]

        return addrinfo_domain or getfqdn_domain

    def build_fqdn(self, hostname: str, cluster_domain: str = "") -> str:
        """Builds the fully-qualified DNS name of a Service-backed hostname.

        Args:
            hostname: the namespace-relative name, e.g `kafka-k8s-0.kafka-k8s-endpoints`
            cluster_domain: the cluster domain to use, if already known.
                Defaults to resolving it, which costs a DNS lookup.
        """
        return f"{hostname}.{self.namespace}.svc.{cluster_domain or self.cluster_domain}"

    @staticmethod
    def get_ttl_hash(seconds=60 * 2) -> int:
        """Gets a unique time hash for the cache, expiring after 2 minutes.

        When 2m has passed, a new value will be created, ensuring an cache miss
        and a re-loading of that K8s API call.
        """
        return math.floor(time.time() / seconds)

    # --- GETTERS ---

    def get_pod(self, pod_name: str = "") -> Pod:
        """Gets the Pod via the K8s API."""
        return self._get_pod(pod_name, self.get_ttl_hash())

    def get_node(self, pod_name: str) -> Node:
        """Gets the Node the Pod is running on via the K8s API."""
        return self._get_node(pod_name, self.get_ttl_hash())

    def get_node_ip(self, pod_name: str) -> str:
        """Gets the IP Address of the Node of a given Pod via the K8s API."""
        return self._get_node_ip(pod_name, self.get_ttl_hash())

    def get_service(self, service_name: str) -> Service | None:
        """Gets the Service via the K8s API."""
        return self._get_service(service_name, self.get_ttl_hash())

    # SERVICE BUILDERS

    def get_node_port(
        self,
        service: Service,
        auth_map: AuthMap,
    ) -> int:
        """Gets the NodePort number for the service via the K8s API."""
        if not service.spec or not service.spec.ports:
            raise Exception("Could not find Service spec or ports")

        for port in service.spec.ports:
            if (
                auth_map.protocol.lower().replace("_", "-") in port.name
                and self.short_auth_mechanism_mapping[auth_map.mechanism] in port.name
            ):
                return port.nodePort

        raise Exception(
            f"Unable to find NodePort using {auth_map.protocol} and {auth_map.mechanism} for the {service} service"
        )

    def get_load_balancer_ip(self) -> str:
        """Get the LoadBalancer IP for this pod."""
        svc_name = self.build_load_balancer_service_name()
        try:
            lb_service = self.get_service(svc_name)
        except ApiError:
            lb_service = None

        if not (
            lb_service
            and lb_service.status
            and lb_service.status.loadBalancer
            and lb_service.status.loadBalancer.ingress
        ):
            # LoadBalancer not provisioned yet
            return ""

        return lb_service.status.loadBalancer.ingress[0].ip or ""

    def build_load_balancer_service_name(self, pod_name: str | None = None) -> str:
        """Builds the LoadBalancer service name for a given unit ID.

        Each auth protocol has dedicated port on this service.
        """
        _pod_name = pod_name if pod_name else self.pod_name
        return f"{_pod_name}-load-balancer"

    def build_listener_service_name(self, auth_map: AuthMap, pod_name: str | None = None):
        """Builds the Service name for a given auth.protocol and auth.mechanism.

        Returns:
            String of listener service name
                e.g `kafka-0-sasl-plaintext-scram`, `kafka-12-sasl-ssl-oauth`
        """
        _pod_name = pod_name if pod_name else self.pod_name
        return f"{_pod_name}-{auth_map.protocol.lower().replace('_', '-')}-{self.short_auth_mechanism_mapping[auth_map.mechanism]}"

    def get_listener_nodeport(self, auth_map: AuthMap) -> int:
        """Gets the current NodePort for the desired auth.protocol and auth.mechanism service."""
        service_name = self.build_listener_service_name(auth_map)
        if not (service := self.get_service(service_name)):
            raise Exception(
                f"Unable to find Service using {auth_map.protocol} and {auth_map.mechanism}"
            )

        return self.get_node_port(service, auth_map)

    def get_bootstrap_nodeport(self, auth_map: AuthMap) -> int:
        """Gets the current NodePort for the desired bootstrap auth.protocol and auth.mechanism service."""
        if not (service := self.get_service(self.bootstrap_service_name)):
            raise Exception("Unable to find bootstrap Service")

        return self.get_node_port(service, auth_map)

    def build_bootstrap_services(self) -> Service:
        """Builds a ClusterIP service for initial client connection."""
        pod = self.get_pod(self.pod_name)
        if not pod.metadata:
            raise Exception(f"Could not find metadata for {pod}")

        ports = []
        for (auth_protocol, auth_mechanism), port in SECURITY_PROTOCOL_PORTS.items():
            ports.append(
                ServicePort(
                    protocol="TCP",
                    port=port.external,
                    targetPort=port.external,
                    name=f"{auth_protocol.lower().replace('_', '-')}-{self.short_auth_mechanism_mapping[auth_mechanism]}-bootstrap-port",
                )
            )

        return Service(
            metadata=ObjectMeta(
                name=self.bootstrap_service_name,
                namespace=self.namespace,
                # owned by the StatefulSet
                ownerReferences=pod.metadata.ownerReferences,
            ),
            spec=ServiceSpec(
                externalTrafficPolicy="Local",
                type="NodePort",
                selector={"app.kubernetes.io/name": self.app_name},
                ports=ports,
            ),
        )

    def build_listener_service(self, auth_map: AuthMap) -> Service:
        """Builds a NodePort service for individual brokers and auth.protocols + auth.mechanisms.

        In order to discover all Kafka brokers, a client application must know the location of at least 1
        active broker, `bootstrap-server`. From there, the broker returns the `advertised.listeners`
        to the client application, here specified as <NODE-IP>:<NODE-PORT>.

        K8s-external requests hit <NODE-IP>:<NODE-PORT>, and are redirected to the corresponding
        statefulset.kubernetes.io/pod-name from the selector, and port matching the auth mechanism.

        If a pod was rescheduled to a new node, the node-ip defined in the `advertised.listeners`
        will be updated during the normal charm `config-changed` reconciliation.
        """
        pod = self.get_pod(pod_name=self.pod_name)
        if not pod.metadata:
            raise Exception(f"Could not find metadata for {pod}")

        service_name = self.build_listener_service_name(auth_map)
        svc_port = SECURITY_PROTOCOL_PORTS[auth_map].external

        return Service(
            metadata=ObjectMeta(
                name=service_name,
                namespace=self.namespace,
                ownerReferences=[
                    OwnerReference(
                        apiVersion=pod.apiVersion,
                        kind=pod.kind,
                        name=self.pod_name,
                        uid=pod.metadata.uid,
                        blockOwnerDeletion=False,
                    )
                ],
            ),
            spec=ServiceSpec(
                externalTrafficPolicy="Local",
                type="NodePort",
                selector={"statefulset.kubernetes.io/pod-name": self.pod_name},
                ports=[
                    ServicePort(
                        protocol="TCP",
                        port=svc_port,
                        targetPort=svc_port,
                        name=f"{service_name}-port",
                    ),
                ],
            ),
        )

    def build_load_balancer_service(self, auth_maps: Iterable[AuthMap]) -> Service:
        """Builds a LoadBalancer service definition for this unit (pod).

        Each unit gets a dedicated LoadBalancer IP, where the CLIENT ports
        on the LoadBalancer are forwarded to the pod's EXTERNAL listeners.

        e.g. LB:9092 -> kafka:29092, LB:9093 -> kafka: 29093 and so on.
        """
        service_name = self.build_load_balancer_service_name()
        ports = [
            ServicePort(
                protocol="TCP",
                port=SECURITY_PROTOCOL_PORTS[auth_map].client,
                targetPort=SECURITY_PROTOCOL_PORTS[auth_map].external,
                name=f"{service_name}-{self.short_auth_mechanism_mapping[auth_map.mechanism]}-port",
            )
            for auth_map in auth_maps
        ]

        return Service(
            # NOTE: deliberately no ownerReferences. If the Pod owned this Service, every
            # Pod deletion (refresh, reschedule, eviction) would garbage-collect it, and
            # most cloud providers assign a new IP to the re-created LoadBalancer.
            # The Service is instead cleaned up by the charm via `reconcile_services`.
            metadata=ObjectMeta(
                name=service_name,
                namespace=self.namespace,
            ),
            spec=ServiceSpec(
                externalTrafficPolicy="Local",
                type="LoadBalancer",
                selector={"statefulset.kubernetes.io/pod-name": self.pod_name},
                ports=ports,
            ),
        )

    def apply_service(self, service: Service) -> None:
        """Applies a given Service."""
        try:
            self.client.apply(service)
        except ApiError as e:
            if e.status.code == 403:
                logger.error("Could not apply service, application needs `juju trust`")
                return
            if e.status.code == 422 and "port is already allocated" in e.status.message:
                logger.error(e.status.message)
                return
            else:
                raise

    def delete_service(self, service_name: str) -> None:
        """Deletes a given service by name."""
        logger.info(f"Removing k8s service {service_name}...")
        try:
            self.client.delete(Service, name=service_name, namespace=self.namespace)
        except ApiError as e:
            logger.error(f"Could not delete k8s service {service_name}: {e.status.message}")

    def reconcile_services(
        self, mode: str | None, pod_names: list[str], auth_maps: Iterable[AuthMap]
    ) -> None:
        """Deletes any previously created external services which don't match the current state.

        This method does not create any services, and only performs cleanup if required.
        Each unit should create its own services when needed.

        Args:
            mode: the current `expose-external` mode.
            pod_names: list of pod names in the app, as known from the peer relation.
            auth_maps: list of currently enabled AuthMaps, used to determine which
                NodePort listener services should exist.
        """
        try:
            services = [
                svc.metadata.name
                for svc in self.client.list(Service, namespace=self.namespace)
                if svc.metadata and svc.metadata.name
            ]
        except ApiError:
            return

        # Create a list of all service suffixes which the charm manages.
        suffixes = [
            name.removeprefix(self.pod_name)
            for name in [self.build_load_balancer_service_name()]
            + [
                self.build_listener_service_name(auth_map=auth_map)
                for auth_map in SECURITY_PROTOCOL_PORTS
            ]
        ]
        unit_service_pattern = re.compile(
            rf"{re.escape(self.app_name)}-[0-9]+"
            rf"({'|'.join(re.escape(suffix) for suffix in suffixes)})"
        )

        # Find services created by the charm
        current = {
            svc
            for svc in services
            if unit_service_pattern.fullmatch(svc) or svc == self.bootstrap_service_name
        }

        # Extract desired list of services, based on expose mode. Could be [] if mode is None.
        desired: set[str] = set()
        if mode == "loadbalancer":
            desired |= {self.build_load_balancer_service_name(pod_name=pod) for pod in pod_names}
        elif mode == "nodeport":
            desired |= {
                self.build_listener_service_name(auth_map=auth_map, pod_name=pod)
                for auth_map in auth_maps
                for pod in pod_names
            }
            desired.add(self.bootstrap_service_name)

        if not (to_remove := current - desired):
            return

        logger.info(f"Reconciling k8s services, removing: {sorted(to_remove)}")
        for service in to_remove:
            self.delete_service(service)

    # PRIVATE METHODS

    @cache
    def _get_pod(self, pod_name: str = "", *_) -> Pod:
        # Allows us to get pods from other peer units
        pod_name = pod_name or self.pod_name

        return self.client.get(
            res=Pod,
            name=pod_name,
        )

    @cache
    def _get_node(self, pod_name: str, *_) -> Node:
        pod = self.get_pod(pod_name)
        if not pod.spec or not pod.spec.nodeName:
            raise Exception("Could not find podSpec or nodeName")

        return self.client.get(
            Node,
            name=pod.spec.nodeName,
        )

    @cache
    def _get_node_ip(self, pod_name: str, *_) -> str:
        # all these redundant checks are because Lightkube's typing is awful
        node = self.get_node(pod_name)
        if not node.status or not node.status.addresses:
            raise Exception(f"No status found for {node}")

        for addresses in node.status.addresses:
            if addresses.type in ["ExternalIP", "InternalIP", "Hostname"]:
                return addresses.address

        return ""

    @cache
    def _get_service(self, service_name: str, *_) -> Service | None:
        return self.client.get(
            res=Service,
            name=service_name,
        )
