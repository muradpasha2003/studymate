#!/usr/bin/env bash
# Study Mate: broker + backend only (hardware day). No simulators.
set -e
cd "$(dirname "$0")"
python3 -m pip install -q -r requirements.txt
IP=$(hostname -I 2>/dev/null | awk '{print $1}')
echo "============================================================"
echo " Study Mate: MQTT broker + backend"
echo " broker : ${IP:-<this-host>}:1883"
echo " api    : http://${IP:-127.0.0.1}:8080/docs"
echo " dash   : http://127.0.0.1:8080/"
echo "============================================================"
python3 tools/run_broker.py &
BROKER=$!
sleep 2
trap 'kill $BROKER 2>/dev/null' EXIT
python3 -m studymate
