# Kafka Connect worker with the official ClickHouse Kafka Connect Sink installed.
#
# The connector archive is downloaded by scripts/prepare_connect_plugin.sh with a pinned version
# and checksum, then copied into the build context (the archive itself is not committed).
FROM confluentinc/cp-kafka-connect:7.6.1

COPY plugin/ /opt/clickhouse-connect/

ENV CONNECT_PLUGIN_PATH=/usr/share/java,/usr/share/confluent-hub-components,/opt/clickhouse-connect
