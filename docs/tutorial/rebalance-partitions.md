---
myst:
  html_meta:
    description: Rebalance Charmed Apache Kafka partitions using Cruise Control - optimize resource distribution when scaling brokers.
---

<!-- test:spread
priority: -300
kill-timeout: 90m
-->

(tutorial-rebalance-partitions)=

# 7. Rebalance and reassign partitions

This is a part of the [Charmed Apache Kafka Tutorial](index.md).

Apache Kafka does not move existing partitions by itself when you add or remove brokers. New brokers
stay underused, and removing a broker that still holds data can result in under-replicated data at
best and permanent data loss at worst.

Charmed Apache Kafka moves the partitions for you, using
[LinkedIn's Cruise Control](https://github.com/linkedin/cruise-control), which is bundled as part of
the Charmed Apache Kafka [snap](https://github.com/canonical/charmed-kafka-snap) and
[rock](https://github.com/canonical/charmed-kafka-rock).

<!-- At a high level, Cruise Control is made up of the following five components:

- **Workload Monitor** - responsible for the metrics collection from Charmed Apache Kafka
- **Analyser** - generates allocation proposals based on configured [Goals](https://github.com/linkedin/cruise-control?tab=readme-ov-file#goals)
- **Anomaly Detector** - detects failures in brokers, disks, metrics or goals and (optionally) self-heals
- **Web server** - a REST API for user operations
- **Executor** - issues re-allocation commands to Apache Kafka -->

The Charmed Apache Kafka charm has a configuration option `roles`, which takes a list of possible
values. Different roles can be configured to run on the same machine, or as separate Juju
applications.

The `balancer` role is required to run Cruise Control. It can be added to either of the Juju
applications: `kafka` with the `broker` role, or `kraft` with the `controller` role.

We recommend combining `controller` and `balancer` roles together on the `kraft` application, due to
higher performance demands of the `broker` role.

## Setup

We already deployed the `kraft` application with `roles=controller,balancer` in the
[Deploy](tutorial-deploy) part of this tutorial, so Cruise Control has been collecting metrics from
the brokers since then. Check the current roles of the `kraft` application:

```shell
juju config kraft roles
```

<!-- test:assert
juju config kraft roles | grep -qw balancer
-->

The output should list both roles:

```text
controller,balancer
```

## Adding new brokers

Let's scale-out the Charmed Apache Kafka application to four units (add one more):

`````{tab-set}
---
sync-group: substrate
---
````{tab-item} VM
:sync: vm

```shell
juju add-unit kafka
```

````

````{tab-item} K8s
:sync: k8s

On Kubernetes, set the desired total number of units instead of adding one:

```bash
juju scale-application kafka 4
```

````

`````

<!-- test:await-idle --timeout 1200 --allow-blocked opensearch -->

<!-- test:assert
test "$(juju status --format json | jq '.applications.kafka.units | length')" -eq 4
-->

Wait for the additional unit to be fully deployed and active:

<!-- test:skip -->

```shell
watch juju status --color
```

<!-- test:set-variables
command: juju show-unit kafka/0 --format json | jq -r '."kafka/0"."public-address"' | awk '{print "unit-ip: " $1}'
KAFKA_UNIT_IP: unit-ip
-->

The new unit `3` has the broker ID `103`, which is the unit number offset by `100`.

You don't need to run anything to give the new broker its share of the data. The charm rebalances
automatically:

1. The new broker joins the cluster and starts reporting its metrics to Cruise Control.
2. The `kraft` leader, which runs Cruise Control, detects a broker without any partitions. It checks
   for this periodically, every five minutes by default.
3. Once Cruise Control has collected enough metrics, it moves some of the existing partitions from
   the other brokers to the new one.

This can take several minutes. While the partitions are moving, the `juju debug-log` output shows
`Waiting for task execution to finish` messages from the `kraft` leader.

<!-- test:retry --timeout 2400 --interval 60 --description "Partitions on broker 103" -- broker_has_partitions 103 -->

Check the partitions assigned to broker `103` via the log directory assignment:

`````{tab-set}
---
sync-group: substrate
---
````{tab-item} VM
:sync: vm

```shell
juju ssh kafka/leader sudo -i charmed-kafka.log-dirs --describe \
  --bootstrap-server <unit-ip>:19093 \
  --command-config '$CONF/client.properties' \
  2>/dev/null \
  | sed -n '/^{/p' \
  | jq '.brokers[] | select(.broker == 103)'
```

````

````{tab-item} K8s
:sync: k8s

```bash
juju ssh --container kafka kafka/leader \
  "/opt/kafka/bin/kafka-log-dirs.sh --describe \
  --bootstrap-server <unit-ip>:19093 \
  --command-config /etc/kafka/client.properties" \
  2>/dev/null \
  | sed -n '/^{/p' \
  | jq '.brokers[] | select(.broker == 103)'
```

````

`````

where `<unit-ip>` is the address of any Charmed Apache Kafka broker unit.

The output should be similar to the one below, with partitions assigned to broker `103`:

```json
{
  "broker": 103,
  "logDirs": [
    {
      "partitions": [
        {
          "partition": "__KafkaCruiseControlModelTrainingSamples-10",
          "size": 0,
          "offsetLag": 0,
          "isFuture": false
        }
      ]
    }
  ]
}
```

If the `partitions` list is still empty, wait a few minutes and run the command again. Do not move
on to the next section until broker `103` has partitions.

See [File system paths](reference-file-system-paths) for the full mapping of VM snap paths to
container paths.

## Removing old brokers

To safely scale in an Apache Kafka cluster, the data on a broker must move to the remaining brokers
before its unit is removed. With the `balancer` role deployed, the charm does this for you:

1. You ask Juju to remove the unit.
2. The departing unit delays its removal for as long as its broker holds any partitions.
3. Meanwhile, the `kraft` leader asks Cruise Control to move those partitions to the remaining
   brokers.
4. Once the broker is empty, Juju removes the unit.

```{note}
As partition data is replicated across a finite number of units based on the value
of the Apache Kafka cluster's `replication.factor` property (default value is `3`)
it is imperative to remove only one broker at a time, to avoid losing all available
replicas for a given partition. Keep at least three brokers, and do not use the `--force` option,
as it can remove the unit before the data is moved.
```

Remove the broker unit `3` that we added in the previous section:

`````{tab-set}
---
sync-group: substrate
---
````{tab-item} VM
:sync: vm

```shell
juju remove-unit kafka/3 --no-prompt
```

````

````{tab-item} K8s
:sync: k8s

On Kubernetes, scale the application back down. Kubernetes removes the
highest-numbered unit, which is the broker that we added in the previous section:

```bash
juju scale-application kafka 3
```

````

`````

<!-- test:run
timeout 2400 bash -c 'until [ "$(juju status --format json | jq ".applications.kafka.units | length")" -eq 3 ]; do sleep 30; done'
-->

<!-- test:await-idle --timeout 1200 --allow-blocked opensearch -->

Moving the partitions can take several minutes. The unit stays in the `juju status` output until
this is complete. Just before it disappears, the unit may briefly report
`manual partition reassignment from replicated brokers recommended due to lost partitions on removed storage volumes`
or `application needs to be related with a KRaft controller`, and the `kraft` leader may show
`awaiting completion of rebalance task` for a few more minutes. This is expected here, and you don't
need to do anything.

Once the unit is gone, check that no data was left behind. Look for partitions that are
under-replicated or unavailable:

`````{tab-set}
---
sync-group: substrate
---
````{tab-item} VM
:sync: vm

<!-- test:skip -->
```shell
juju ssh kafka/leader sudo -i charmed-kafka.topics --describe --under-replicated-partitions \
  --bootstrap-server <unit-ip>:19093 \
  --command-config '$CONF/client.properties'

juju ssh kafka/leader sudo -i charmed-kafka.topics --describe --unavailable-partitions \
  --bootstrap-server <unit-ip>:19093 \
  --command-config '$CONF/client.properties'
```

````

````{tab-item} K8s
:sync: k8s

```bash
juju ssh --container kafka kafka/leader \
  "/opt/kafka/bin/kafka-topics.sh --describe --under-replicated-partitions \
  --bootstrap-server <unit-ip>:19093 \
  --command-config /etc/kafka/client.properties"

juju ssh --container kafka kafka/leader \
  "/opt/kafka/bin/kafka-topics.sh --describe --unavailable-partitions \
  --bootstrap-server <unit-ip>:19093 \
  --command-config /etc/kafka/client.properties"
```

````

`````

<!-- test:retry --timeout 600 --interval 30 --description "All partitions replicated and available" -- partitions_healthy -->

Neither command should list any partitions.

## Full cluster rebalancing

You don't need this step after adding or removing brokers. It is optional, and useful in some cases:
over time, an Apache Kafka cluster in production may develop an imbalance in partition allocation,
with some brokers having greater/fewer allocated than others. This can occur as topic load
fluctuates, partitions are added or removed due to reconfiguration, new topics are created or
deleted, or new storage is attached to brokers. In such cases, administrators can redistribute
partitions across the existing broker units to restore performance.

Unlike the automatic moves described above, this is a full re-shuffle of partition allocation across
all currently live broker units. For that reason, it can't be used to empty a broker before removing
it.

To achieve this, run the `rebalance` action with the `mode=full`. You can do it in the "dryrun" mode
(by default) for now:

<!-- test:retry --timeout 1200 --interval 120 --description "Cruise Control full rebalance" -- run_action kraft/leader rebalance mode=full --wait=3m -->

<!-- test:skip -->

```shell
juju run kraft/leader rebalance mode=full --wait=10m
```

```{warning}
If this action fails with a message similar to
`Cruise Control balancer service has not yet collected enough data to provide a partition
reallocation proposal`, wait for at least 20 minutes and try again.
Cruise Control needs some time to collect sufficient metrics from an Apache Kafka cluster after
the `balancer` role is enabled.
```

Looking at the bottom of the output, see the value of the `balancedness` score before and after the
proposed 'full' rebalance:

```text
summary:
  ...
  ondemandbalancednessscoreafter: "90.06926434109423"
  ondemandbalancednessscorebefore: "85.15942156660185"
  ...
```

If both scores are the same, for example `100.0` right after the automatic moves described above,
the cluster is already balanced and the proposal doesn't move any partitions.

To implement the proposed changes, run the same command but with `dryrun=false`:

<!-- test:retry --timeout 1200 --interval 120 --description "Full rebalance" -- run_action kraft/leader rebalance mode=full dryrun=false --wait=10m -->

<!-- test:skip -->

```shell
juju run kraft/leader rebalance mode=full dryrun=false --wait=10m
```

Partition rebalancing can take significant time. To monitor the progress, in a separate terminal
session, check the `juju debug-log` command output to see it in progress:

```text
unit-kraft-0: 22:18:41 INFO unit.kraft/0.juju-log Waiting for task execution to finish for user_task_id='d3e426a3-6c2e-412e-804c-8a677f2678af'...
unit-kraft-0: 22:18:51 INFO unit.kraft/0.juju-log Waiting for task execution to finish for user_task_id='d3e426a3-6c2e-412e-804c-8a677f2678af'...
unit-kraft-0: 22:19:02 INFO unit.kraft/0.juju-log Waiting for task execution to finish for user_task_id='d3e426a3-6c2e-412e-804c-8a677f2678af'...
unit-kraft-0: 22:19:12 INFO unit.kraft/0.juju-log Waiting for task execution to finish for user_task_id='d3e426a3-6c2e-412e-804c-8a677f2678af'...
...
```
