#!/usr/bin/env bash
# Only run on the fresh GitHub VM. No field configuration or network peers.
set -euo pipefail
test "$GITHUB_ACTIONS" = true && test "$RUNNER_ENVIRONMENT" = github-hosted || exit 2
root=/run/ocpp-shadow-arm
unit=ocpp-blood-shadow
for path in "$root" /opt/$unit /etc/$unit /run/$unit /run/systemd/system/$unit.{path,service}; do
  test ! -e "$path"
done
sudo groupadd --system ocpp-shadow-feed
sudo useradd -r -M -g ocpp-shadow-feed -s /usr/sbin/nologin ocpp-shadow
sudo install -d -m 700 -o "$(id -un)" "$root"
sudo install -d -m 700 /etc/$unit
sudo install -d -m 755 /opt/$unit
sudo install -m 755 "$1" /opt/$unit/ocpp-shadow
printf 'TEST,Example,true\nDENY,Other,false\n' | sudo install -m 400 /dev/stdin /etc/$unit/rfid.csv
sudo install -m 644 "$2" /run/systemd/system/$unit.service
sudo install -m 644 docs/$unit.path /run/systemd/system/$unit.path
sudo systemctl daemon-reload
sudo systemd-analyze verify /run/systemd/system/$unit.{service,path}
trap 'sudo systemctl stop ocpp-blood-shadow.path ocpp-blood-shadow.service' EXIT
exercise() {
  local test_case=$1 count=$2
  sudo systemctl start "$unit.path"
  systemctl is-active "$unit.path"
  test "$(systemctl show "$unit.service" -p ActiveState --value)" = inactive
  sudo systemd-run --quiet --wait --collect --pipe --uid="$(id -un)" --working-directory="$PWD" \
    --property=SupplementaryGroups=ocpp-shadow-feed --property=NoNewPrivileges=yes \
    --setenv=TRIAL_LIVE=1 --setenv=HOME="$HOME" "$(command -v python)" -m pytest -sv \
    "tests/session/test_transaction_shadow.py::$test_case"
  for i in {1..100}; do
    if ! systemctl is-active --quiet "$unit.service"; then break; fi
    sleep .1
  done
  test "$(systemctl show "$unit.service" -p ActiveState --value)" = inactive
  test "$(systemctl show "$unit.service" -p Result --value)" = success
  sudo journalctl -b -u "$unit.service" --no-pager -o cat |
    grep -F '{"seen":'"$count"',"matched":'"$count"',"different":0,"unmapped":0,"unsupported":0,"meter_checks":1,'
  test ! -e "$root/ready"
  sudo test ! -e /run/$unit/in
  sudo systemctl stop "$unit.path"
}

exercise 'test_connected_station[True]' 4
# A separate synthetic trial with a fresh arm directory and no credential.
sudo mv "$root" "$root.csv"
sudo install -d -m 700 -o "$(id -un)" "$root"
sed -e '/^LoadCredential=/d' -e 's/ --live$/ --live-absent-v1/' "$2" |
  sudo install -m 644 /dev/stdin /run/systemd/system/$unit.service
sudo systemctl daemon-reload
sudo systemd-analyze verify /run/systemd/system/$unit.{service,path}
exercise test_direct_start 3
