#!/bin/sh
set -eu
umask 077
: "${MQTT_BOOTSTRAP_B64:?Broker secrets have not been configured}"
mkdir -p /tmp/tracker-mqtt
printf '%s' "$MQTT_BOOTSTRAP_B64" | base64 -d > /tmp/tracker-mqtt/bootstrap.tgz
tar -xzf /tmp/tracker-mqtt/bootstrap.tgz -C /tmp/tracker-mqtt
rm -f /tmp/tracker-mqtt/bootstrap.tgz
mosquitto_passwd -U /tmp/tracker-mqtt/passwords
chown -R mosquitto:mosquitto /tmp/tracker-mqtt
unset MQTT_BOOTSTRAP_B64
exec mosquitto -c /tracker/mosquitto.conf
