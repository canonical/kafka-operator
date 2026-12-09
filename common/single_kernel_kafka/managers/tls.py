#!/usr/bin/env python3
# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""Manager for handling Kafka TLS configuration."""

import logging
import re
import socket
import subprocess
from dataclasses import dataclass
from datetime import timedelta

from charms.tls_certificates_interface.v4.tls_certificates import (
    PrivateKey,
    generate_ca,
    generate_certificate,
    generate_csr,
    generate_private_key,
)
from cryptography import x509
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes
from ops.pebble import ExecError

from ..core.cluster import KafkaContext
from ..core.connect_models import ConnectContext
from ..core.literals import GROUP, USER_NAME, Substrates
from ..core.models import (
    GeneratedCa,
    Sans,
    SansBuilderBase,
    SelfSignedCertificate,
    TLSContextBase,
    TLSManagerSettings,
    TLSScope,
)
from ..core.structured_config import CharmConfig
from ..core.workload import WorkloadBase

logger = logging.getLogger(__name__)


class UnknownScopeError(Exception):
    """Exception raised when TLS scope is undefined or not implemented."""


@dataclass
class TLSPaths:
    """TLS paths data model."""

    keystore: str
    truststore: str


class KafkaSansBuilder(SansBuilderBase):
    """SANs builder for Kafka charm."""

    def __init__(
        self,
        state: KafkaContext,
        workload: WorkloadBase,
        substrate: Substrates,
        config: CharmConfig,
    ):
        self.state = state
        self.workload = workload
        self.substrate = substrate
        self.config = config

    def _build_extra_sans(self) -> list[str]:
        """Parse the certificate_extra_sans config option."""
        extra_sans = self.config.extra_listeners or self.config.certificate_extra_sans or []
        clean_sans = [san.split(":")[0] for san in extra_sans]
        parsed_sans = [
            san.replace("{unit}", str(self.state.unit_broker.unit_id)) for san in clean_sans
        ]

        return parsed_sans

    def build_sans(self) -> Sans:
        """Builds a SAN dict of DNS names and IPs for the unit."""
        if self.substrate == "vm":
            return {
                "sans_ip": self.workload.ips,
                "sans_dns": [self.state.unit_broker.unit.name, socket.getfqdn()]
                + self._build_extra_sans(),
            }
        else:
            return {
                "sans_ip": sorted(
                    ip
                    for ip in [
                        str(self.state.bind_address),
                        self.state.unit_broker.node_ip,
                        # only query the K8s API for the LB when it's actually in use
                        (
                            self.state.unit_broker.load_balancer_ip
                            if self.config.expose_external == "loadbalancer"
                            else ""
                        ),
                    ]
                    if ip
                ),
                "sans_dns": sorted(
                    [
                        self.state.unit_broker.internal_address.split(".")[0],
                        self.state.unit_broker.internal_address,
                        self.state.unit_broker.client_address,
                    ]
                    + self._build_extra_sans()
                ),
            }


class ConnectSansBuilder(SansBuilderBase):
    """SANs builder for Connect charms."""

    def __init__(
        self,
        context: ConnectContext,
        workload: WorkloadBase,
        substrate: Substrates,
    ):
        self.context = context
        self.unit_context = context.worker_unit
        self.workload = workload
        self.substrate = substrate

    def build_sans(
        self,
    ) -> Sans:
        """Builds a SAN dict of DNS names and IPs for the unit."""
        if self.substrate == "vm":
            return {
                "sans_ip": [self.unit_context.internal_address],
                "sans_dns": [self.unit_context.unit.name, socket.getfqdn()],
            }
        else:
            return {
                "sans_ip": sorted(
                    [
                        str(self.context.bind_address),
                        # self.unit_context.node_ip,
                    ]
                ),
                "sans_dns": sorted(
                    [
                        self.unit_context.internal_address.split(".")[0],
                        self.unit_context.internal_address,
                        self.unit_context.client_address,
                    ]
                ),
            }


class TLSManager:
    """Manager for building necessary files for Java TLS auth."""

    DEFAULT_HASH_ALGORITHM: hashes.HashAlgorithm = hashes.SHA256()
    SCOPES = (TLSScope.PEER, TLSScope.CLIENT)
    OLD_PREFIX = "old-"
    NEW_PREFIX = "new-"
    PEER_CLUSTER_ALIAS = "cluster-tls"

    def __init__(
        self,
        settings: TLSManagerSettings,
        workload: WorkloadBase,
        substrate: Substrates,
        sans_builder: SansBuilderBase,
        conf_path: str,
    ):
        self.settings = settings
        self.workload = workload
        self.substrate = substrate
        self.sans_builder = sans_builder
        self.conf_path = conf_path

        self.keytool = "charmed-kafka.keytool" if self.substrate == "vm" else "keytool"

        self.paths = {
            TLSScope.PEER: TLSPaths(
                keystore=workload.paths.peer_keystore, truststore=workload.paths.peer_truststore
            ),
            TLSScope.CLIENT: TLSPaths(
                keystore=workload.paths.keystore, truststore=workload.paths.truststore
            ),
            TLSScope.CONNECT: TLSPaths(
                keystore=workload.connect_paths.keystore,
                truststore=workload.connect_paths.truststore,
            ),
        }

    def build_sans(self) -> Sans:
        """Build SANs using the SANs builder."""
        return self.sans_builder.build_sans()

    def get_state(self, scope: TLSScope) -> TLSContextBase:
        """Returns the TLSState object for the given scope."""
        if scope not in self.settings.scopes:
            raise UnknownScopeError(f"Unknown scope: {scope}")

        return self.settings.scopes[scope]

    def get_truststore_path(self, scope: TLSScope) -> str:
        """Returns the truststore path for the given scope."""
        if scope not in self.settings.scopes:
            raise UnknownScopeError(f"Unknown scope: {scope}")

        return self.paths[scope].truststore

    def get_keystore_path(self, scope: TLSScope) -> str:
        """Returns the keystore path for the given scope."""
        if scope not in self.settings.scopes:
            raise UnknownScopeError(f"Unknown scope: {scope}")

        return self.paths[scope].keystore

    def generate_internal_ca(self) -> GeneratedCa:
        """Set up internal CA to issue self-signed certificates for internal communications."""
        ca_key = generate_private_key()
        ca = generate_ca(
            private_key=ca_key,
            validity=timedelta(days=3650),
            common_name=f"{self.settings.app_name}",
            organization=TLSScope.PEER.value,
        )
        self.settings.internal_ca = ca
        self.settings.internal_ca_key = ca_key

        return GeneratedCa(ca=ca.raw, ca_key=ca_key.raw)

    def generate_self_signed_certificate(self) -> SelfSignedCertificate | None:
        """Generate self-signed certificate for the unit to be used for internal communications."""
        state = self.get_state(TLSScope.PEER)

        if not self.settings.internal_ca:
            logger.error("Internal CA is not set up yet.")
            return

        if state.ready:
            logger.debug("No need to set up internal credentials...")
            return

        ca_key, ca = self.settings.internal_ca_key, self.settings.internal_ca
        if ca is None or ca_key is None:
            logger.error("Internal CA is not setup yet.")
            return

        private_key = (
            PrivateKey(state.private_key) if state.private_key else generate_private_key()
        )

        # Generate CSR & cert
        sans = self.build_sans()
        csr = generate_csr(
            private_key=private_key,
            common_name=f"{self.settings.unit_name}",
            sans_ip=frozenset(sans["sans_ip"]),
            sans_dns=frozenset(sans["sans_dns"]),
        )
        certificate = generate_certificate(
            csr=csr, ca=ca, ca_private_key=ca_key, validity=timedelta(days=3650)
        )

        return SelfSignedCertificate(
            ca=ca.raw, csr=csr.raw, certificate=certificate.raw, private_key=private_key.raw
        )

    def set_server_key(self) -> None:
        """Sets the unit private-key."""
        for scope in self.settings.scopes:
            state = self.get_state(scope)

            if not state.private_key:
                logger.debug("Can't set private-key to unit, missing private-key in relation data")
                continue

            self.workload.write(
                content=state.private_key,
                path=f"{self.conf_path}/{scope.value}-server.key",
            )

    def set_ca(self) -> None:
        """Sets the unit ca."""
        for scope in self.settings.scopes:
            state = self.get_state(scope)

            if not state.ca:
                logger.debug("Can't set CA to unit, missing CA in relation data")
                continue

            self.workload.write(content=state.ca, path=f"{self.conf_path}/{scope.value}-ca.pem")

    def set_certificate(self) -> None:
        """Sets the unit certificate."""
        for scope in self.settings.scopes:
            state = self.get_state(scope)

            if not state.certificate:
                logger.debug("Can't set certificate to unit, missing certificate in relation data")
                continue

            self.workload.write(
                content=state.certificate,
                path=f"{self.conf_path}/{scope.value}-server.pem",
            )

    def set_bundle(self) -> None:
        """Sets the unit cert bundle."""
        for scope in self.settings.scopes:
            state = self.get_state(scope)

            if not state.certificate or not state.ca:
                logger.debug(
                    "Can't set cert bundle to unit, missing certificate or CA in relation data"
                )
                continue

            self.workload.write(
                content="\n".join(state.bundle),
                path=f"{self.conf_path}/{scope.value}-bundle.pem",
            )

    def set_chain(self) -> None:
        """Sets the unit chain."""
        for scope in self.settings.scopes:
            state = self.get_state(scope)

            if not state.bundle:
                logger.debug("Can't set chain to unit, missing chain in relation data")
                continue

            # setting each individual cert in the chain for trusting
            for i, chain_cert in enumerate(state.bundle):
                self.workload.write(
                    content=chain_cert,
                    path=f"{self.conf_path}/{scope.value}-bundle{i}.pem",
                )

    def set_truststore(self) -> None:
        """Adds bundle to JKS truststore."""
        for scope in self.settings.scopes:
            state = self.get_state(scope)
            self.import_bundle(bundle=state.bundle, scope=scope)

            # Exit early if the bundle was empty and no truststore file is created.
            if not (self.workload.root / self.get_truststore_path(scope)).exists():
                continue

            self.workload.exec(
                f"chown {USER_NAME}:{GROUP} {self.get_truststore_path(scope)}".split()
            )
            self.workload.exec(f"chmod 770 {self.get_truststore_path(scope)}".split())

    def set_keystore(self) -> None:
        """Creates and adds unit cert and private-key to the keystore."""
        for scope in self.settings.scopes:
            state = self.get_state(scope)

            if not all([state.private_key, state.certificate, state.ca]):
                logger.debug("Can't set keystore, missing TLS artifacts.")
                continue

            command = [
                "openssl",
                "pkcs12",
                "-export",
                "-in",
                f"{scope.value}-bundle.pem",
                "-inkey",
                f"{scope.value}-server.key",
                "-passin",
                f"pass:{self.settings.keystore_password}",
                "-certfile",
                f"{scope.value}-server.pem",
                "-out",
                f"{scope.value}-keystore.p12",
                "-password",
                f"pass:{self.settings.keystore_password}",
            ]

            try:
                self.workload.exec(command=command, working_dir=self.conf_path)
                self.workload.exec(
                    f"chown {USER_NAME}:{GROUP} {self.get_keystore_path(scope)}".split()
                )
                self.workload.exec(f"chmod 770 {self.get_keystore_path(scope)}".split())
            except (subprocess.CalledProcessError, ExecError) as e:
                logger.error(e.stdout)
                raise e

    def update_peer_cluster_trust(self) -> None:
        """Updates peer truststore with current state of peer-cluster certificate chain."""
        bundle = self.settings.peer_cluster_ca

        if not bundle:
            return

        trusted_certs = self.peer_trusted_certificates
        for i, cert in enumerate(bundle):
            if self.certificate_fingerprint(cert) in trusted_certs.values():
                continue

            alias = f"{self.PEER_CLUSTER_ALIAS}{i}"

            if alias in trusted_certs:
                # we should use the `new-` prefix to keep old and new bundles
                alias = f"{self.NEW_PREFIX}{alias}"

            self.update_cert(alias=alias, cert=cert, scope=TLSScope.PEER)

    def configure(self) -> None:
        """Write all TLS artifacts including certs, keys, and keystores/truststores to the disk."""
        self.set_server_key()
        self.set_ca()
        self.set_chain()
        self.set_certificate()
        self.set_bundle()
        self.set_truststore()
        self.set_keystore()
        self.update_peer_cluster_trust()

    def import_cert(
        self,
        alias: str,
        filename: str,
        scope: TLSScope = TLSScope.CLIENT,
        cert_content: str | None = None,
    ) -> None:
        """Add a certificate to the truststore."""
        if cert_content:
            self.workload.write(content=cert_content, path=f"{self.conf_path}/{filename}")

        command = [
            self.keytool,
            "-import",
            "-v",
            "-alias",
            alias,
            "-file",
            filename,
            "-keystore",
            f"{scope.value}-truststore.jks",
            "-storepass",
            f"{self.settings.truststore_password}",
            "-noprompt",
        ]
        try:
            self.workload.exec(command=command, working_dir=self.conf_path, log_on_error=False)
        except (subprocess.CalledProcessError, ExecError) as e:
            # in case this reruns and fails
            if e.stdout and "already exists" in e.stdout:
                logger.debug(e.stdout)
                return
            logger.error(e.stdout)
            raise e

    def import_bundle(self, bundle: list[str], scope: TLSScope, alias_prefix: str = "") -> None:
        """Add a list (bundle) of certificates to the truststore.

        Args:
            bundle (list[str]): certificate bundle to import
            scope (TLSScope): TLS scope to use
            alias_prefix (str, optional): an optional prefix to be prepended to the imported aliases. Defaults to "".
        """
        for i, certificate in enumerate(bundle):
            alias = f"{alias_prefix}bundle{i}"
            filename = f"{scope.value}-{alias}.pem"
            file_path = self.workload.root / self.conf_path / filename

            if not file_path.exists():
                self.workload.write(content=certificate, path=f"{file_path}")

            self.import_cert(alias=alias, filename=filename, scope=scope)

    def remove_cert(self, alias: str, scope: TLSScope = TLSScope.CLIENT) -> None:
        """Remove a cert from the truststore."""
        try:
            command = [
                self.keytool,
                "-delete",
                "-v",
                "-alias",
                alias,
                "-keystore",
                f"{scope.value}-truststore.jks",
                "-storepass",
                f"{self.settings.truststore_password}",
                "-noprompt",
            ]
            self.workload.exec(command=command, working_dir=self.conf_path, log_on_error=False)
            self.workload.exec(
                f"rm -f {scope.value}-{alias}.pem".split(),
                working_dir=self.conf_path,
            )
        except (subprocess.CalledProcessError, ExecError) as e:
            if e.stdout and "does not exist" in e.stdout:
                logger.debug(e.stdout)
                return
            logger.error(e.stdout)
            raise e

    def update_cert(self, alias: str, cert: str, scope: TLSScope = TLSScope.CLIENT) -> None:
        """Update a certificate in the truststore."""
        # we should remove the previous cert first. If it doesn't exist, it will not raise an error.
        self.remove_cert(alias=alias, scope=scope)
        filename = f"{scope.value}-{alias}.pem"
        self.workload.write(content=cert, path=f"{self.conf_path}/{filename}")
        self.import_cert(alias=alias, filename=filename, scope=scope)

    def alias_needs_update(self, alias: str, cert: str) -> bool:
        """Checks whether an alias in the truststore requires update based on the provided certificate."""
        if not cert:
            return False

        return self.certificate_fingerprint(cert) != self.trusted_certificates.get(alias, b"")

    def get_current_sans(self, scope: TLSScope = TLSScope.CLIENT) -> Sans | None:
        """Gets the current SANs for the unit cert."""
        state = self.get_state(scope)
        if (
            not state.certificate
            or not (self.workload.root / self.conf_path / f"{scope.value}-server.pem").exists()
        ):
            return

        command = [
            "openssl",
            "x509",
            "-noout",
            "-ext",
            "subjectAltName",
            "-in",
            f"{scope.value}-server.pem",
        ]

        try:
            sans_lines = self.workload.exec(
                command=command, working_dir=self.conf_path
            ).splitlines()
        except (subprocess.CalledProcessError, ExecError) as e:
            logger.error(e.stdout)
            raise e

        if not sans_lines:
            return

        for line in sans_lines:
            if "DNS" in line and "IP" in line:
                break

        sans_ip = []
        sans_dns = []
        for item in line.split(", "):
            san_type, san_value = item.split(":")

            if san_type.strip() == "DNS":
                sans_dns.append(san_value)
            if san_type.strip() == "IP Address":
                sans_ip.append(san_value)

        return {"sans_ip": sorted(sans_ip), "sans_dns": sorted(sans_dns)}

    def remove_stores(self, scope: TLSScope = TLSScope.CLIENT) -> None:
        """Cleans up all keys/certs/stores on a unit."""
        for pattern in ["*.pem", "*.key", "*.p12", "*.jks"]:
            for path in (self.workload.root / self.conf_path).glob(f"{scope.value}-{pattern}"):
                logger.debug(f"Removing {path}")
                path.unlink()

    def alias_common_name(self, alias: str) -> str:
        """Returns the common name for a loaded certificate alias."""
        if alias not in self.trusted_certificates:
            raise Exception(f"{alias=} can't be found in the truststore.")

        cert = "\n".join(
            self.workload.read(f"{self.conf_path}/{TLSScope.CLIENT.value}-{alias}.pem")
        )
        if not cert:
            raise FileNotFoundError(f"Can't find the certificate for {alias=}")

        return self.certificate_distinguished_name(cert)

    def get_trusted_certificates(self, truststore_path: str) -> dict[str, bytes]:
        """Returns a mapping of alias to certificate fingerprint (hash) for all the certificates loaded in the given truststore."""
        if not (self.workload.root / truststore_path).exists():
            return {}

        command = [
            self.keytool,
            "-list",
            "-keystore",
            truststore_path,
            "-storepass",
            self.settings.truststore_password,
            "-noprompt",
        ]
        raw = self.workload.exec(command=command, working_dir=self.conf_path)

        # each record in the truststore has the following format:
        #
        # May DD, YYYY, trustedCertEntry,
        # Certificate fingerprint (SHA-256): E5:2E:...:EB:F3
        #
        # SHA-256 is 32 bytes, so the hash would be 64 hex chars + 31 colons = 95 chars
        return {
            match[0]: self.keytool_hash_to_bytes(match[1])
            for match in re.findall("(.+?),.+?trustedCertEntry.*?\n.+?([0-9a-fA-F:]{95})\n", raw)
        }

    def rebuild_truststore(self) -> None:
        """Destroys and rebuilds peer (internal) truststore."""
        try:
            (self.workload.root / self.workload.paths.peer_truststore).unlink()
        except FileNotFoundError:
            pass
        self.set_truststore()
        self.update_peer_cluster_trust()

    @staticmethod
    def is_valid_leaf_certificate(cert: str) -> bool:
        """Validates if `cert` is a valid leaf certificate (not a CA)."""
        # split the certificates by the end of the certificate marker and keep the marker in the cert
        raw_cas = cert.split("-----END CERTIFICATE-----")
        # add the marker back to the certificate
        leaf_cert = raw_cas[0].strip() + "\n-----END CERTIFICATE-----"
        certificate = x509.load_pem_x509_certificate(data=leaf_cert.encode())
        # check if the certificate is a CA
        try:
            basic_constraints = certificate.extensions.get_extension_for_class(
                x509.BasicConstraints
            ).value
        except x509.ExtensionNotFound:
            return True
        # check if the certificate can sign other certificates
        try:
            key_usage = certificate.extensions.get_extension_for_class(x509.KeyUsage).value
        except x509.ExtensionNotFound:
            return not basic_constraints.ca

        return not (key_usage.key_cert_sign or key_usage.crl_sign or basic_constraints.ca)

    @staticmethod
    def certificate_distinguished_name(cert: str) -> str:
        """Returns the certificate distinguished name."""
        cert_obj = x509.load_pem_x509_certificate(cert.encode("utf-8"), default_backend())
        return cert_obj.subject.rfc4514_string()

    @staticmethod
    def certificate_fingerprint(cert: str):
        """Returns the certificate fingerprint using SHA-256 algorithm."""
        cert_obj = x509.load_pem_x509_certificate(cert.encode("utf-8"), default_backend())
        hash_algorithm = cert_obj.signature_hash_algorithm or TLSManager.DEFAULT_HASH_ALGORITHM
        return cert_obj.fingerprint(hash_algorithm)

    @staticmethod
    def keytool_hash_to_bytes(hash: str) -> bytes:
        """Converts a hash in the keytool format (AB:CD:0F:...) to a bytes object."""
        return bytes([int(s, 16) for s in hash.split(":")])

    @staticmethod
    def bytes_to_keytool_hash(hash_bytes: bytes, sep: str = "") -> str:
        """Converts a bytes object to keytool hash format (AB:CD:0F:...), with customizable separator."""
        return sep.join(hex(b)[2:] for b in hash_bytes).upper()

    @property
    def trusted_certificates(self) -> dict[str, bytes]:
        """Returns a mapping of alias to certificate fingerprint (hash) for all the certificates loaded in the CLIENT truststore."""
        return self.get_trusted_certificates(self.workload.paths.truststore)

    @property
    def peer_trusted_certificates(self) -> dict[str, bytes]:
        """Returns a mapping of alias to certificate fingerprint (hash) for all the certificates loaded in the PEER truststore."""
        return self.get_trusted_certificates(self.workload.paths.peer_truststore)

    @property
    def peer_truststore_has_temporary_aliases(self) -> bool:
        """Returns True if any temporary/TLS rotation-related cert is loaded into the peer (internal) truststore."""
        for alias in self.peer_trusted_certificates:
            if alias.startswith(self.OLD_PREFIX) or alias.startswith(self.NEW_PREFIX):
                return True

        return False

    def sans_changed(self, scope: TLSScope) -> bool:
        """Check if a diff is detected between the unit's certificate SANs and current IPs/hostnames of the unit."""
        if not (current_sans := self.get_current_sans(scope)):
            return False

        current_sans_ip = set(current_sans["sans_ip"]) if current_sans else set()
        expected_sans_ip = set(self.build_sans()["sans_ip"]) if current_sans else set()
        sans_ip_changed = current_sans_ip ^ expected_sans_ip

        current_sans_dns = set(current_sans["sans_dns"]) if current_sans else set()
        expected_sans_dns = set(self.build_sans()["sans_dns"]) if current_sans else set()

        sans_dns_changed = (current_sans_dns ^ expected_sans_dns) - {
            # we omit 'kafka/{unit_id}' and 'kafka' here to avoid a bug with Digicert not supporting '/' characters in SANs
            # Digicert truncates the 'kafka/{unit_id}' to just 'kafka'
            # i.e don't assume we need new certs if 'diff' includes those value, as these SANs aren't typically used anyway
            self.settings.unit_name,
            self.settings.app_name,
        }

        if sans_ip_changed or sans_dns_changed:
            logger.info(
                (
                    f"Certificate SANs changed - "
                    f"OLD SANs IP = {current_sans_ip - expected_sans_ip}, "
                    f"NEW SANs IP = {expected_sans_ip - current_sans_ip}, "
                    f"OLD SANs DNS = {current_sans_dns - expected_sans_dns}, "
                    f"NEW SANs DNS = {expected_sans_dns - current_sans_dns}"
                )
            )
            return True

        return False

    # Methods coupled with KafkaContext, these should be refactored

    def both_apps_trust_new_bundle(self, state: KafkaContext) -> bool:
        """During a TLS rotation, checks whether new bundle is added to the truststore and a restart is done."""
        common_truststore = state.trusted_by_our_app & state.trusted_by_peer_cluster_app
        bundles = state.unit_broker.peer_certs.bundle + state.peer_cluster_ca

        for certificate in bundles:
            if self.is_valid_leaf_certificate(certificate):
                # peer-cluster app does not need to trust leaf certificates,
                # only chain & CA certs should be trusted.
                continue

            hash_bytes = self.certificate_fingerprint(certificate)
            if self.bytes_to_keytool_hash(hash_bytes) not in common_truststore:
                return False

        return True

    def peer_cluster_app_trusts_new_bundle(self, state: KafkaContext) -> bool:
        """Checks whether the peer-cluster (remote) app has loaded this (local) app's cert bundle or not."""
        if state.runs_broker and state.runs_controller:
            # Not applicable for KRaft single mode
            return True

        for certificate in state.unit_broker.peer_certs.bundle:
            if self.is_valid_leaf_certificate(certificate):
                # peer-cluster app does not need to trust leaf certificates,
                # only chain & CA certs should be trusted.
                continue

            hash_bytes = self.certificate_fingerprint(certificate)
            if self.bytes_to_keytool_hash(hash_bytes) not in state.trusted_by_peer_cluster_app:
                return False

        return True

    def reload_truststore(self, state: KafkaContext) -> None:
        """Reloads the truststore using `kafka-configs` utility without restarting the broker."""
        if not (
            all(
                [
                    (self.workload.root / self.workload.paths.truststore).exists(),
                    (self.workload.root / self.workload.paths.client_properties).exists(),
                    self.workload.ping(state.bootstrap_server_internal),
                ]
            )
        ):
            return

        bin_args = [
            f"--command-config {self.workload.paths.client_properties}",
            f"--bootstrap-server {state.bootstrap_server_internal}",
            "--entity-type brokers",
            f"--entity-name {state.unit_broker.broker_id}",
            "--alter",
            f"--add-config listener.name.CLIENT_SSL_SSL.ssl.truststore.location={self.workload.paths.truststore}",
        ]

        logger.info("Reloading truststore")
        self.workload.run_bin_command(
            bin_keyword="configs",
            bin_args=bin_args,
        )
