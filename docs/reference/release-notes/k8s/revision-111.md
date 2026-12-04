---
myst:
  html_meta:
    description: Kubernetes revision 111 release notes for Charmed Apache Kafka K8s - Apache Kafka 4.1.1 without ZooKeeper, KRaft-only, with JBOD, multi-user authentication and Terraform module support.
---

<!--
  Review notes (not rendered).

  Sources
  - Changelog: rev82..rev111 in canonical/kafka-k8s-operator. The range has 47 PRs; the
    15 that only changed documentation or repository housekeeping are left out, as on
    the machine release notes. The remaining 32 are categorised by hand from PR titles.
  - Compatibility: revisions are the stable channels on Charmhub (all four charms were
    promoted on 2026-04-14). Rock versions and digests come from the images pinned in
    each charm's metadata.yaml at its revision tag; each rock link is the package page
    of that exact image.

  TODO before publishing
  - Confirm "Juju 3.6+" for the K8s charms. It is copied from the machine release notes
    for consistency; the requirements page at the rev111 tag says Juju 3.5+.
-->

(reference-release-notes-k8s-revision-111)=

# Revision 111

<sub>Thursday, April 2, 2026</sub>

Charmed Apache Kafka K8s has been updated from Apache Kafka 3.9 to 4.1, bringing in the latest
major-version changes. For more detail on the upstream changes, see the official Apache Kafka
[4.0 release notes](https://archive.apache.org/dist/kafka/4.0.0/RELEASE_NOTES.html) and
[4.1 release notes](https://archive.apache.org/dist/kafka/4.1.0/RELEASE_NOTES.html).

Apache ZooKeeper has been removed as a dependency. The charm now runs Apache Kafka in KRaft mode
only, with the cluster metadata managed by Kafka itself.

This release also adds JBOD storage support, multi-user authentication with ACL management,
automatic partition rebalancing, and a Terraform module for deploying the charm.

[Kafka K8s on Charmhub](https://charmhub.io/kafka-k8s) | [Deploy guide](how-to-deploy-index) |
[Upgrade instructions](how-to-upgrade) | [System requirements](reference-requirements)

```{warning}
This is a major release, and in-place upgrades of Charmed Apache Kafka K8s applications across
major versions are not supported.

To move a cluster from Apache Kafka 3.x to 4.x, migrate the data between clusters with
[MirrorMaker](how-to-cluster-migration).
```

## Features

- [DPE-7363](https://warthogs.atlassian.net/browse/DPE-7363) - feat: remove zookeeper & use Kafka 4
  rock [#188](https://github.com/canonical/kafka-k8s-operator/pull/188)
- [DPE-7147](https://warthogs.atlassian.net/browse/DPE-7147) - feat: adapt MTLS support to DA150
  spec [#187](https://github.com/canonical/kafka-k8s-operator/pull/187)
- [DPE-7284](https://warthogs.atlassian.net/browse/DPE-7284) - feat: add support for secret-based
  user management [#190](https://github.com/canonical/kafka-k8s-operator/pull/190)
- [DPE-7142](https://warthogs.atlassian.net/browse/DPE-7142) - Update configs
  [#192](https://github.com/canonical/kafka-k8s-operator/pull/192)
- [DPE-7141](https://warthogs.atlassian.net/browse/DPE-7141) - JBOD support
  [#193](https://github.com/canonical/kafka-k8s-operator/pull/193)
- [DPE-7657](https://warthogs.atlassian.net/browse/DPE-7657) - feat: add broker_active check
  [#197](https://github.com/canonical/kafka-k8s-operator/pull/197)
- [DPE-7756](https://warthogs.atlassian.net/browse/DPE-7756) - feat: sync TLS features
  [#202](https://github.com/canonical/kafka-k8s-operator/pull/202)
- [DPE-7150](https://warthogs.atlassian.net/browse/DPE-7150) - Add refresh v3
  [#200](https://github.com/canonical/kafka-k8s-operator/pull/200)
- [DPE-8310](https://warthogs.atlassian.net/browse/DPE-8310) - feat: add Terraform charm module
  [#220](https://github.com/canonical/kafka-k8s-operator/pull/220)
- [DPE-8312](https://warthogs.atlassian.net/browse/DPE-8312) - feat: auto-balance
  [#217](https://github.com/canonical/kafka-k8s-operator/pull/217)
- [DPE-8529](https://warthogs.atlassian.net/browse/DPE-8529),
  [DPE-7790](https://warthogs.atlassian.net/browse/DPE-7790),
  [DPE-7673](https://warthogs.atlassian.net/browse/DPE-7673) - feat: multi-user auth. & ACL setting
  using DI v1 [#233](https://github.com/canonical/kafka-k8s-operator/pull/233)
- Add optional flags to provides endpoints
  [#189](https://github.com/canonical/kafka-k8s-operator/pull/189)

## Bug fixes

- fix: early storage event bug [#179](https://github.com/canonical/kafka-k8s-operator/pull/179)
- [DPE-6436](https://warthogs.atlassian.net/browse/DPE-6436) - fix: use `pathops` for proper cleanup
  of TLS artifacts [#182](https://github.com/canonical/kafka-k8s-operator/pull/182)
- [DPE-4818](https://warthogs.atlassian.net/browse/DPE-4818) - fix: ExecError.stderr is None when
  combine_stderr=True [#183](https://github.com/canonical/kafka-k8s-operator/pull/183)
- [DPE-8464](https://warthogs.atlassian.net/browse/DPE-8464) - fix: Workload last_restart parse bug
  for inactive services [#223](https://github.com/canonical/kafka-k8s-operator/pull/223)
- [DPE-9607](https://warthogs.atlassian.net/browse/DPE-9607) - fix: refresh v3 stuck scenario in
  kafka-k8s [#259](https://github.com/canonical/kafka-k8s-operator/pull/259)

## Improvements

- [DPE-7616](https://warthogs.atlassian.net/browse/DPE-7616) - ci: add HA tests for controller
  [#196](https://github.com/canonical/kafka-k8s-operator/pull/196)
- Update rock with monitoring changes
  [#209](https://github.com/canonical/kafka-k8s-operator/pull/209)
- Update monitoring for kafka 4 [#210](https://github.com/canonical/kafka-k8s-operator/pull/210)
- [DPE-7138](https://warthogs.atlassian.net/browse/DPE-7138) - Switch to kafka-python
  [#211](https://github.com/canonical/kafka-k8s-operator/pull/211)
- chore: sync spaces & removal of tls-related databag flags
  [#214](https://github.com/canonical/kafka-k8s-operator/pull/214)
- [DPE-7583](https://warthogs.atlassian.net/browse/DPE-7583) - Split metadata.log.dir from log.dirs
  [#216](https://github.com/canonical/kafka-k8s-operator/pull/216)
- [DPE-7839](https://warthogs.atlassian.net/browse/DPE-7839) - Refactor config changed
  [#226](https://github.com/canonical/kafka-k8s-operator/pull/226)
- [DPE-8779](https://warthogs.atlassian.net/browse/DPE-8779) - Update loki push api lib
  [#235](https://github.com/canonical/kafka-k8s-operator/pull/235)
- Update Charmhub page description [#241](https://github.com/canonical/kafka-k8s-operator/pull/241)
- [DPE-9033](https://warthogs.atlassian.net/browse/DPE-9033) - chore: update TF provider to v1.0+
  and TLS to 1/stable [#240](https://github.com/canonical/kafka-k8s-operator/pull/240)
- ci: stabilize network cut test [#239](https://github.com/canonical/kafka-k8s-operator/pull/239)
- chore: sync OAuth changes [#249](https://github.com/canonical/kafka-k8s-operator/pull/249)
- chore: update workload to 4.1.1-ubuntu2
  [#250](https://github.com/canonical/kafka-k8s-operator/pull/250)
- build: bump rust to latest stable [#251](https://github.com/canonical/kafka-k8s-operator/pull/251)
- ci: enable cached builds, improve test_ha stability
  [#253](https://github.com/canonical/kafka-k8s-operator/pull/253)

## Compatibility

Principal charms support the latest LTS series `24.04` only.

| Charm                            | Revision                                                                         | Hardware architecture | Juju version | Artefacts                                                                                                                                                                                                                 |
| -------------------------------- | -------------------------------------------------------------------------------- | --------------------- | ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Charmed Apache Kafka K8s         | [111](https://github.com/canonical/kafka-k8s-operator/releases/tag/rev111)       | AMD64                 | Juju 3.6+    | Distribution: [4.1.1-ubuntu2](https://launchpad.net/kafka-releases/4.x/4.1.1-ubuntu2). <br> Rock: [4.1.1](https://github.com/canonical/charmed-kafka-rock/pkgs/container/charmed-kafka/677880403), digest `sha256:8582c5` |
| Charmed Apache Kafka Connect K8s | [18](https://github.com/canonical/kafka-connect-k8s-operator/releases/tag/rev18) | AMD64                 | Juju 3.6+    | Distribution: [4.1.1-ubuntu2](https://launchpad.net/kafka-releases/4.x/4.1.1-ubuntu2). <br> Rock: [4.1.1](https://github.com/canonical/charmed-kafka-rock/pkgs/container/charmed-kafka/677880403), digest `sha256:8582c5` |
| Charmed Karapace K8s             | [14](https://github.com/canonical/karapace-k8s-operator/releases/tag/rev14)      | AMD64                 | Juju 3.6+    | Rock: [5.0.0](https://github.com/canonical/charmed-karapace-rock/pkgs/container/charmed-karapace/478658519), digest `sha256:c83d9e`                                                                                       |
| Charmed Kafka UI K8s             | [8](https://github.com/canonical/kafka-ui-k8s-operator/releases/tag/rev8)        | AMD64                 | Juju 3.6+    | Rock: [1.3.0](https://github.com/canonical/charmed-kafka-ui-rock/pkgs/container/charmed-kafka-ui/470602944), digest `sha256:b67df7`                                                                                       |

Apache Kafka release notes: [4.0.0](https://archive.apache.org/dist/kafka/4.0.0/RELEASE_NOTES.html),
[4.1.0](https://archive.apache.org/dist/kafka/4.1.0/RELEASE_NOTES.html).
