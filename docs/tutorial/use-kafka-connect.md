---
myst:
  html_meta:
    description: Use Kafka Connect for ETL workloads - move data between PostgreSQL and OpenSearch using charmed Apache Kafka.
---

<!-- test:spread
priority: -200
kill-timeout: 60m
-->

(tutorial-kafka-connect)=

# 6. Use Kafka Connect for ETL

This is a part of the [Charmed Apache Kafka Tutorial](index.md).

```{note}
This chapter covers **VM deployments only**. It uses the Charmed
OpenSearch operator, which is published for machine clouds only, and sets
VM-specific kernel parameters through `cloudinit-userdata`.

If you are following the tutorial on Kubernetes, you can skip ahead to
[Rebalance and reassign partitions](tutorial-rebalance-partitions), and read
[How to use Kafka Connect](how-to-use-kafka-connect-for-etl-workloads) for the
substrate-independent Kafka Connect workflow.
```

In this part of the tutorial, we are going to use
[Kafka Connect](https://kafka.apache.org/41/kafka-connect/overview/), an ETL framework on top of
Apache Kafka, to seamlessly move data between different charmed database technologies.

We will follow a step-by-step process for moving data between
[Canonical Data Platform charms](https://canonical.com/data) using Kafka Connect. Specifically, we
will showcase a particular use-case of loading data from a relational database, (PostgreSQL), to a
document store and search engine (OpenSearch), entirely using charmed solutions.

By the end, you should be able to use Kafka Connect integrator and Kafka Connect charms to
streamline data ETL tasks on Canonical Data Platform charmed solutions.

## Prerequisites

We will be deploying different charmed data solutions including PostgreSQL and OpenSearch. If you
require more information or face issues deploying any of the mentioned products, you should consult
the respective documentations:

- For PostgreSQL, refer to
  [Charmed PostgreSQL tutorial](https://canonical-charmed-postgresql.readthedocs-hosted.com/14/tutorial/).
- For OpenSearch, refer to
  [Charmed OpenSearch tutorial](https://canonical-charmed-opensearch.readthedocs-hosted.com/2/tutorial/).

## Check current deployment

Up to this point, we should have three units of Charmed Apache Kafka application. Check the current
status of the Juju model:

```shell
juju status
```

<details> <summary> Output example</summary>

```text
Model     Controller  Cloud/Region         Version  SLA          Timestamp
tutorial  overlord    localhost/localhost  3.6.20   unsupported  18:27:29Z

App                       Version  Status  Scale  Charm                     Channel        Rev  Exposed  Message
data-integrator                    active      1  data-integrator           latest/stable  362  no       
kafka                     4.1.1    active      3  kafka                     4/stable       248  no       
kraft                     4.1.1    active      3  kafka                     4/stable       248  no       
self-signed-certificates           active      1  self-signed-certificates  1/stable       317  no       

Unit                         Workload  Agent  Machine  Public address  Ports           Message
data-integrator/0*           active    idle   6        10.157.174.36                   
kafka/0*                     active    idle   0        10.157.174.225  9093,19093/tcp  
kafka/1                      active    idle   1        10.157.174.62   9093,19093/tcp  
kafka/2                      active    idle   2        10.157.174.59   9093,19093/tcp  
kraft/0*                     active    idle   3        10.157.174.228  9098/tcp        
kraft/1                      active    idle   4        10.157.174.127  9098/tcp        
kraft/2                      active    idle   5        10.157.174.24   9098/tcp        
self-signed-certificates/0*  active    idle   8        10.157.174.248                  

Machine  State    Address         Inst id        Base          AZ          Message
0        started  10.157.174.225  juju-29b29f-0  ubuntu@24.04  kafka-test  Running
1        started  10.157.174.62   juju-29b29f-1  ubuntu@24.04  kafka-test  Running
2        started  10.157.174.59   juju-29b29f-2  ubuntu@24.04  kafka-test  Running
3        started  10.157.174.228  juju-29b29f-3  ubuntu@24.04  kafka-test  Running
4        started  10.157.174.127  juju-29b29f-4  ubuntu@24.04  kafka-test  Running
5        started  10.157.174.24   juju-29b29f-5  ubuntu@24.04  kafka-test  Running
6        started  10.157.174.36   juju-29b29f-6  ubuntu@24.04  kafka-test  Running
8        started  10.157.174.248  juju-29b29f-8  ubuntu@24.04  kafka-test  Running
```

</details>

## Set the necessary kernel properties for OpenSearch

Since we will be deploying the OpenSearch charm, we need to make necessary kernel configurations
required for OpenSearch charm to function properly,
[described in detail here](https://canonical-charmed-opensearch.readthedocs-hosted.com/2/tutorial/1-set-up-the-environment/#set-kernel-parameters).
This basically means running the following commands on the host, and setting the same parameters for
the machines Juju creates through `cloudinit-userdata`:

```shell
sudo tee -a /etc/sysctl.conf > /dev/null <<EOT
vm.max_map_count=262144
vm.swappiness=0
net.ipv4.tcp_retries2=5
fs.file-max=1048576
EOT

sudo sysctl -p
```

Next, we should set the required model parameters using the `juju model-config` command:

```shell
cat <<EOF > $HOME/cloudinit-userdata.yaml
cloudinit-userdata: |
  postruncmd:
    - [ 'sh', '-c', 'echo vm.max_map_count=262144 >> /etc/sysctl.conf' ]
    - [ 'sh', '-c', 'echo vm.swappiness=0 >> /etc/sysctl.conf' ]
    - [ 'sh', '-c', 'echo net.ipv4.tcp_retries2=5 >> /etc/sysctl.conf' ]
    - [ 'sh', '-c', 'echo fs.file-max=1048576 >> /etc/sysctl.conf' ]
    - [ 'sysctl', '-p' ]
EOF

juju model-config --file=$HOME/cloudinit-userdata.yaml
```

## Deploy the databases and Kafka Connect charms

Deploy the PostgreSQL, OpenSearch, and Kafka Connect charms:

```shell
juju deploy kafka-connect --channel edge
juju deploy postgresql --channel 14/stable
juju deploy opensearch --channel 2/stable --config profile=testing
```

<!-- test:await-idle --timeout 1200 --allow-blocked opensearch,kafka-connect -->

OpenSearch charm requires a TLS relation to become active. We will use the
[`self-signed-certificates` charm](https://charmhub.io/self-signed-certificates) that was deployed
earlier in the [Enable Encryption](tutorial-enable-encryption) part of this Tutorial.

## Enable TLS

Using the `juju status` command, you should see that the Kafka Connect and OpenSearch applications
are in `blocked` state. In order to activate them, we need to set up necessary integrations.

First, activate the OpenSearch application by integrating it with the TLS operator:

```shell
juju integrate opensearch:certificates self-signed-certificates
```

Then, activate the Kafka Connect application by integrating it with the Apache Kafka application:

```shell
juju integrate kafka kafka-connect
```

<!-- test:wait --seconds 10 -->

Wait 10 seconds for the `kafka-connect` application to settle. Then, since we will be using TLS on
the Kafka Connect interface, integrate the Kafka Connect application with the TLS operator:

```shell
juju integrate kafka-connect self-signed-certificates
```

<!-- test:await-idle --timeout 1200 --allow-blocked opensearch,kafka-connect -->

Use the `watch juju status --color` command to continuously probe your model's status. After a
couple of minutes, all the applications should be in `active`/`idle` state.

<details> <summary> Output example</summary>

```text
Model     Controller  Cloud/Region         Version  SLA          Timestamp
tutorial  overlord    localhost/localhost  3.6.20   unsupported  18:51:59Z

App                       Version  Status  Scale  Charm                     Channel        Rev  Exposed  Message
data-integrator                    active      1  data-integrator           latest/stable  362  no       
kafka                     4.1.1    active      3  kafka                     4/stable       248  no       
kafka-connect                      active      1  kafka-connect             latest/edge     30  no       
kraft                     4.1.1    active      3  kafka                     4/stable       248  no       
opensearch                         active      1  opensearch                2/stable       314  no       
postgresql                14.20    active      1  postgresql                14/stable      987  no       
self-signed-certificates           active      1  self-signed-certificates  1/stable       317  no       

Unit                         Workload  Agent  Machine  Public address  Ports           Message
data-integrator/0*           active    idle   6        10.157.174.36                   
kafka-connect/0*             active    idle   10       10.157.174.69   8083/tcp        
kafka/0*                     active    idle   0        10.157.174.225  9092,19093/tcp  
kafka/1                      active    idle   1        10.157.174.62   9092,19093/tcp  
kafka/2                      active    idle   2        10.157.174.59   9092,19093/tcp  
kraft/0*                     active    idle   3        10.157.174.228  9098/tcp        
kraft/1                      active    idle   4        10.157.174.127  9098/tcp        
kraft/2                      active    idle   5        10.157.174.24   9098/tcp        
opensearch/0*                active    idle   12       10.157.174.204  9200/tcp        
postgresql/0*                active    idle   11       10.157.174.208  5432/tcp        Primary
self-signed-certificates/0*  active    idle   8        10.157.174.248                  

Machine  State    Address         Inst id         Base          AZ          Message
0        started  10.157.174.225  juju-29b29f-0   ubuntu@24.04  kafka-test  Running
1        started  10.157.174.62   juju-29b29f-1   ubuntu@24.04  kafka-test  Running
2        started  10.157.174.59   juju-29b29f-2   ubuntu@24.04  kafka-test  Running
3        started  10.157.174.228  juju-29b29f-3   ubuntu@24.04  kafka-test  Running
4        started  10.157.174.127  juju-29b29f-4   ubuntu@24.04  kafka-test  Running
5        started  10.157.174.24   juju-29b29f-5   ubuntu@24.04  kafka-test  Running
6        started  10.157.174.36   juju-29b29f-6   ubuntu@24.04  kafka-test  Running
8        started  10.157.174.248  juju-29b29f-8   ubuntu@24.04  kafka-test  Running
10       started  10.157.174.69   juju-29b29f-10  ubuntu@22.04  kafka-test  Running
11       started  10.157.174.208  juju-29b29f-11  ubuntu@22.04  kafka-test  Running
12       started  10.157.174.204  juju-29b29f-12  ubuntu@24.04  kafka-test  Running
```

</details>

## Load test data

In a real-world scenario, an application would typically write data to a PostgreSQL database.
However, for the purposes of this tutorial, we’ll generate test data using a simple SQL script and
load it into a PostgreSQL database using the `psql` command-line tool included with the PostgreSQL
charm.

```{note}
For more information on how to access a PostgreSQL database in the PostgreSQL charm,
refer to [Access PostgreSQL](https://charmhub.io/postgresql/docs/t-access) page
of the Charmed PostgreSQL tutorial.
```

First, create a SQL script by running the following command:

```shell
cat <<EOF > ~/populate.sql
CREATE TABLE posts (
  id serial not null primary key,
  content text not null,
  likes int default null,
  created_at timestamp with time zone not null default now()
);

INSERT INTO posts (content, likes) 
VALUES 
  (
    'Charmed Apache Kafka is an open-source operator that makes it easier to manage Apache Kafka, with built-in support for enterprise features.', 
    150
  ), 
  (
    'Apache Kafka is a free, open-source software project by the Apache Software Foundation. Users can find out more at the Apache Kafka project page.', 
    200
  ), 
  (
    'Charmed Apache Kafka is built on top of Juju and reliably simplifies the deployment, scaling, design, and management of Apache Kafka in production', 
    100
  ), 
  (
    'Charmed Apache Kafka is a solution designed and developed to help ops teams and administrators automate Apache Kafka operations from Day 0 to Day 2, across multiple cloud environments and platforms.', 
    1000
  ), 
  (
    'Charmed Apache Kafka is developed and supported by Canonical, as part of its commitment to provide open-source, self-driving solutions, seamlessly integrated using the Operator Framework Juju. Please refer to Charmhub, for more charmed operators that can be integrated by Juju.', 
    60
  );
EOF
```

Next, copy the `populate.sql` script to the PostgreSQL unit using the `juju scp` command:

```shell
juju scp ~/populate.sql postgresql/0:/home/ubuntu/populate.sql
```

Then, retrieve the password for the `operator` user on the PostgreSQL database using the
`get-password` action:

```shell
juju run postgresql/leader get-password
```

<!-- test:set-variables
command: juju run postgresql/leader get-password
PG_PASSWORD: password
-->

See [PostgreSQL tutorial](https://charmhub.io/postgresql/docs/t-access) for more guidance if needed.

<details> <summary> Output example</summary>

As a result, you should see output with the password:

```text
...
password: bQOUgw8ZZgUyPA6n
```

</details>

Make note of the password, and use `juju ssh` to connect to the PostgreSQL unit:

<!-- test:skip -->

```bash
juju ssh postgresql/leader
```

Once connected to the unit, use the `psql` command line tool with the `operator` user credentials,
to create the database named `tutorial`:

<!-- test:skip -->

```bash
psql --host $(hostname -i) --username operator --password --dbname postgres \
    -c "CREATE DATABASE tutorial"
```

You will be prompted for the password, which you have obtained previously.

Now, we can use the `populate.sql` script copied earlier into the PostgreSQL unit, to create a table
named `posts` with some test data:

<!-- test:skip -->

```bash
cat populate.sql | \
    psql --host $(hostname -i) --username operator --password --dbname tutorial
```

To ensure that the test data is loaded successfully into the `posts` table:

<!-- test:skip -->

```bash
psql --host $(hostname -i) --username operator --password --dbname tutorial \
    -c 'SELECT COUNT(*) FROM posts'
```

<!-- test:run
juju ssh postgresql/leader "PGPASSWORD=${PG_PASSWORD} psql --host \$(hostname -i) --username operator --dbname postgres -c 'CREATE DATABASE tutorial'"
juju ssh postgresql/leader "cat /home/ubuntu/populate.sql | PGPASSWORD=${PG_PASSWORD} psql --host \$(hostname -i) --username operator --dbname tutorial"
juju ssh postgresql/leader "PGPASSWORD=${PG_PASSWORD} psql --host \$(hostname -i) --username operator --dbname tutorial -c 'SELECT COUNT(*) FROM posts'"
-->

The output should indicate that the `posts` table has five rows now:

```text
 count 
-------
     5
(1 row)
```

Log out from the PostgreSQL unit using `exit` command or the `Ctrl+D` keyboard shortcut.

## Deploy and integrate the `postgresql-connect-integrator` charm

Now that you have sample data loaded into PostgreSQL, it is time to deploy the
`postgresql-connect-integrator` charm to enable integration of PostgreSQL and Kafka Connect
applications.

First, deploy the charm in `source` mode using the `juju deploy` command and provide the minimum
necessary configurations:

```shell
juju deploy postgresql-connect-integrator \
    --channel edge \
    --config mode=source \
    --config db_name=tutorial \
    --config topic_prefix=etl_
```

Each Kafka Connect integrator application needs at least two relations:

- with the Kafka Connect
- with a Database charm (e.g. MySQL, PostgreSQL, OpenSearch, etc.)

Integrate both Kafka Connect and PostgreSQL with the `postgresql-connect-integrator` charm:

<!-- test:run
juju wait-for unit postgresql-connect-integrator/0 --query='workload-status == "blocked"' --timeout 5m
-->

```shell
juju integrate postgresql-connect-integrator postgresql
```

<!-- test:wait --seconds 10 -->

Wait until `juju status` shows the `postgresql-connect-integrator` unit as `blocked` with the
`Integrator not ready to start` message, then integrate it with Kafka Connect:

```shell
juju integrate postgresql-connect-integrator kafka-connect
```

<!-- test:await-idle --timeout 1200 --allow-blocked opensearch -->

After a couple of minutes, `juju status` command should show the `postgresql-connect-integrator` in
`active`/`idle` state, with a message indicating that the ETL task is running:

```text
...
postgresql-connect-integrator           active      1  postgresql-connect-integrator  latest/edge     13  no       Task Status: RUNNING
...
```

```{note}
Before the status changes to `Task Status: RUNNING`, the `postgresql-connect-integrator` might
show `Task Status: UNASSIGNED` for a few minutes. This is expected while Kafka Connect assigns
the task to a worker. Wait a few more minutes and check `juju status` again.
```

This means that the integrator application is actively copying data from the source database (named
`tutorial`) into Apache Kafka topics prefixed with `etl_`. For example, rows in the `posts` table
will be published into the Apache Kafka topic named `etl_posts`.

## Deploy and integrate the `opensearch-connect-integrator` charm

You are almost done with the ETL task, the only remaining part is to move data from Apache Kafka to
OpenSearch. To do that, deploy another Kafka Connect integrator named
`opensearch-connect-integrator` in the `sink` mode:

```shell
juju deploy opensearch-connect-integrator \
    --channel edge \
    --config mode=sink \
    --config topics="etl_posts"
```

The above command deploys an integrator application to move messages from the `etl_posts` topic to
the index in OpenSearch named `etl_posts`. And the `etl_posts` topic is filled by the
`postgresql-connect-integrator` charm we deployed earlier.

To activate the `opensearch-connect-integrator`, make the necessary integrations:

<!-- test:run
juju wait-for unit opensearch-connect-integrator/0 --query='workload-status == "blocked"' --timeout 5m
-->

```shell
juju integrate opensearch-connect-integrator opensearch
```

<!-- test:wait --seconds 10 -->

Wait until `juju status` shows the `opensearch-connect-integrator` unit as `blocked` with the
`Integrator not ready to start` message, then integrate it with Kafka Connect:

```shell
juju integrate opensearch-connect-integrator kafka-connect
```

<!-- test:await-idle --timeout 1200 --allow-blocked opensearch -->

<!-- test:run
retry_until_success --timeout 600 --interval 30 --description "Kafka Connect ETL tasks RUNNING" -- \
  bash -c 'juju status --format json | jq -e "[.applications[\"opensearch-connect-integrator\",\"postgresql-connect-integrator\"].units[][\"workload-status\"].message] | all(test(\"RUNNING\"))" > /dev/null'
-->

Wait a couple of minutes and run `juju status`, now both `opensearch-connect-integrator` and
`postgresql-connect-integrator` applications should be in `active`/`idle` state, showing a message
indicating that the ETL task is running:

```text
...
opensearch                              blocked      1  opensearch                     2/stable        435  no       1 or more 'replica' shards are unassigned, consider scaling up your application.
...
opensearch-connect-integrator/0*  active    idle   14       10.157.174.70   8080/tcp        Task Status: RUNNING    
postgresql-connect-integrator/0*  active    idle   13       10.157.174.173  8080/tcp        Task Status: RUNNING
...
```

```{note}
The `opensearch` application is now `blocked` with the message
`1 or more 'replica' shards are unassigned, consider scaling up your application.`
By default, OpenSearch stores a replica of every index shard on a different unit from the
original. With a single unit, it can't place these replicas after the integrator creates its
index. The data is still written and can be searched, so this status is expected in this
tutorial. For production deployments, use at least three OpenSearch units.
```

## Verify data transfer

Now it's time to verify that the data is being copied from the PostgreSQL database to the OpenSearch
index. We can use the OpenSearch REST API for that purpose.

First, retrieve the admin user credentials for OpenSearch using `get-password` action:

<!-- test:skip -->

```shell
juju run opensearch/leader get-password
```

<!-- test:set-variables
command: juju run opensearch/leader get-password --wait=5m
OS_PASSWORD: password
-->

As a result, you should see output similar to the following:

```text
...
password: HTLPVZTzZPYhdrXyH3u8jvw42H9pWN4H
username: admin
```

Then, retrieve the OpenSearch unit IP and save it into an environment variable:

```shell
OPENSEARCH_IP=$(juju ssh opensearch/0 'hostname -i' | tr -d '\r\n')
```

**Using the password obtained above**, send a request to the topic's `_search` endpoint, either
using your browser or `curl`:

<!-- test:skip -->

```shell
curl -u admin:<admin-password> -k -sS "https://${OPENSEARCH_IP}:9200/etl_posts/_search?pretty=true"
```

<!-- test:wait --seconds 60 -->

<!-- test:run
export OS_PASSWORD OPENSEARCH_IP
retry_until_success --timeout 300 --interval 15 --description "ETL data in OpenSearch" -- \
  bash -c 'curl -u admin:${OS_PASSWORD} -k -sS "https://${OPENSEARCH_IP}:9200/etl_posts/_search" 2>/dev/null | jq -e ".hits.total.value >= 5" > /dev/null 2>&1'
-->

<!-- test:run
curl -u admin:${OS_PASSWORD} -k -sS "https://${OPENSEARCH_IP}:9200/etl_posts/_search?pretty=true"
-->

<!-- test:assert
curl -u admin:${OS_PASSWORD} -k -sS "https://${OPENSEARCH_IP}:9200/etl_posts/_search" | jq -e '.hits.total.value >= 5'
-->

<!-- test:assert
juju status opensearch --format json | jq -e '.applications.opensearch["application-status"] | .current == "active" or (.current == "blocked" and (.message | test("replica. shards are (not assigned|unassigned)")))'
-->

As a result you get a JSON response containing the search results, which should have five documents.
The `hits.total` value should be `5`, as shown in the output example below:

```text
{
  "took" : 1,
  "timed_out" : false,
  "_shards" : {
    "total" : 1,
    "successful" : 1,
    "skipped" : 0,
    "failed" : 0
  },
  "hits" : {
    "total" : {
      "value" : 5,
      "relation" : "eq"
    },
    "max_score" : 1.0,
    "hits" : [
      ...
    ]
  }
}

```

Now let's insert a new post into the PostgreSQL database.

Get the password for the `operator` built-in user again:

<!-- test:skip -->

```shell
juju run postgresql/leader get-password
```

SSH to the PostgreSQL leader unit:

<!-- test:skip -->

```bash
juju ssh postgresql/leader
```

Then, insert a new post using following command and the password for the `operator` user on the
PostgreSQL:

<!-- test:skip -->

```bash
psql --host $(hostname -i) --username operator --password --dbname tutorial -c \
    "INSERT INTO posts (content, likes) VALUES ('my new post', 1)"
```

Log out from the PostgreSQL unit using `exit` command or the `Ctrl+D` keyboard shortcut.

<!-- test:run
juju ssh postgresql/leader "PGPASSWORD=${PG_PASSWORD} psql --host \$(hostname -i) --username operator --dbname tutorial -c \"INSERT INTO posts (content, likes) VALUES ('my new post', 1)\""
-->

Then, check that the data is automatically copied to the OpenSearch index:

<!-- test:skip -->

```shell
curl -u admin:<admin-password> -k -sS "https://${OPENSEARCH_IP}:9200/etl_posts/_search?pretty=true"
```

<!-- test:run
retry_until_success --timeout 300 --interval 15 --description "New post in OpenSearch" -- \
  bash -c 'curl -u admin:${OS_PASSWORD} -k -sS "https://${OPENSEARCH_IP}:9200/etl_posts/_search" 2>/dev/null | jq -e ".hits.total.value >= 6" > /dev/null 2>&1'
curl -u admin:${OS_PASSWORD} -k -sS "https://${OPENSEARCH_IP}:9200/etl_posts/_search?pretty=true"
-->

<!-- test:assert
curl -u admin:${OS_PASSWORD} -k -sS "https://${OPENSEARCH_IP}:9200/etl_posts/_search" | jq -e '.hits.total.value >= 6'
-->

Which now should have six hits (output is truncated):

```text
{
...
  "hits" : {
    "total" : {
      "value" : 6,
      "relation" : "eq"
    }
  }
...
}
```

Congratulations! You have successfully completed an ETL job that continuously moves data from
PostgreSQL to OpenSearch, using entirely charmed solutions.
