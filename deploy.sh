#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if [ "$(id -u)" -eq 0 ]; then
    printf 'Do not run deploy.sh as root or with sudo.\n' >&2
    exit 1
fi

# The release and MCP executable must not inherit a group-writable caller umask.
# Private state below continues to use its own stricter umask.
umask 022

# Serialize all canonical owner deployments and retention operations.
# Keep the descriptor open while Ansible (or prune) runs; do not unlink the lock.
# Resolve the very same effective-account lock as the Python backup and prune
# paths. HOME may describe a caller's environment, not the lock authority.
lock_helper="$ROOT/src/ocpp_csms/owner_lock.py"
lock_path=$( (umask 077; python3 -I "$lock_helper" prepare) ) || exit 2
exec 9<>"$lock_path"
if ! flock -n 9; then
  echo "Another ocpp-csms deployment/prune holds the owner lock" >&2; exit 3
fi
python3 -I "$lock_helper" verify || exit 2


# Read-only owner release inventory. Must not invoke Ansible, refresh APT or restart CSMS.
if [ "${1:-}" = "--prune" ]; then
  shift
  mode="--dry-run"
  json=""
  seen_mode=0
  for option in "$@"; do
    case "$option" in
      --dry-run|--apply)
        [ "$seen_mode" -eq 0 ] || { echo "Duplicate prune mode" >&2; exit 2; }
        mode="$option"; seen_mode=1 ;;
      --json)
        [ -z "$json" ] || { echo "Duplicate --json" >&2; exit 2; }
        json="--json" ;;
      *)
        echo "Usage: ./deploy.sh --prune [--dry-run|--apply] [--json]" >&2
        exit 2 ;;
    esac
  done
  exec python3 "$ROOT/scripts/release_prune.py" --owner csms \
    --root "$HOME/.local/share/ocpp-csms" --cli "/usr/local/bin/ocpp-csms" "$mode" ${json:+"$json"}
fi

if ! command -v ansible-playbook >/dev/null 2>&1; then
    printf 'Missing required command: ansible-playbook\n' >&2
    exit 1
fi

# Standalone provider registration: share the canonical owner lock, but never
# enter the install/cutover or package/exposure paths.
if [ "${1:-}" = "--mcp-read-only" ]; then
    shift
    if [ "$#" -lt 3 ] || [ "$#" -gt 4 ]; then
        echo "Usage: ./deploy.sh --mcp-read-only NODE ACTIVE_REVISION PROVIDER_SHA256 [--apply]" >&2
        exit 2
    fi
    node=$1; revision=$2; digest=$3
    case "$node" in
        ''|[-]*|*[!a-z0-9-]*) echo "Invalid target node" >&2; exit 2 ;;
    esac
    case "$revision$digest" in
        *[!a-f0-9]*) echo "Invalid revision or provider digest" >&2; exit 2 ;;
    esac
    [ "${#revision}" -eq 40 ] && [ "${#digest}" -eq 64 ] || {
        echo "Expected full revision and SHA-256" >&2; exit 2;
    }
    apply=false
    case "${4:-}" in
        '') [ "$#" -eq 3 ] || exit 2 ;;
        --apply) apply=true ;;
        *) echo "Unsupported registration mode" >&2; exit 2 ;;
    esac
    exec ansible-playbook "$ROOT/ansible/playbooks/mcp-read-registration.yml" -i localhost, -c local \
        -e "{\"mcp_node\":\"$node\",\"mcp_revision\":\"$revision\",\"mcp_provider_sha256\":\"$digest\",\"mcp_apply\":$apply}"
fi

playbook="$ROOT/ansible/playbooks/install.yml"
expose=""
email=""
no_certbot=0
uninstall=0
stage_only=0
diagnostics=0
private_diag_probe=1
diagnostics_port=
diagnostics_port_seen=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --expose|--email)
            [ "$#" -ge 2 ] || { printf 'Missing value for %s.\n' "$1" >&2; exit 2; }
            if [ "$1" = --expose ]; then expose=$2; else email=$2; fi
            shift 2 ;;
        --expose=*) expose=${1#--expose=}; shift ;;
        --email=*) email=${1#--email=}; shift ;;
        --no-certbot) no_certbot=1; shift ;;
        --uninstall) uninstall=1; shift ;;
        --stage-only) stage_only=1; shift ;;
        --diagnostics) diagnostics=1; shift ;;
        --no-private-diag-probe) private_diag_probe=0; shift ;;
        --diagnostics-port)
            [ "$#" -ge 2 ] || { printf 'Missing value for --diagnostics-port.\n' >&2; exit 2; }
            [ "$diagnostics_port_seen" -eq 0 ] || { printf 'Duplicate diagnostics port.\n' >&2; exit 2; }
            diagnostics_port_seen=1
            diagnostics_port=$2; shift 2 ;;
        --diagnostics-port=*)
            [ "$diagnostics_port_seen" -eq 0 ] || { printf 'Duplicate diagnostics port.\n' >&2; exit 2; }
            diagnostics_port_seen=1
            diagnostics_port=${1#--diagnostics-port=}; shift ;;
        --) shift; break ;;
        -*) printf 'Unknown deployment option: %s\n' "$1" >&2; exit 2 ;;
        *) break ;;
    esac
done

# One-command private charger diagnostics: no CSMS upgrade, no public exposure.
# The playbook discovers exactly one charger on isolated eth0; fail closed otherwise.
if [ "$diagnostics" -eq 1 ]; then
    if [ -n "$expose" ] || [ -n "$email" ] || [ "$no_certbot" -eq 1 ] ||
       [ "$uninstall" -eq 1 ] ||
       [ "$stage_only" -eq 1 ] || [ "$private_diag_probe" -eq 0 ] || [ "$#" -ne 0 ]; then
        printf 'Use --diagnostics [--diagnostics-port PORT] (private charger-only receiver).\n' >&2
        exit 2
    fi
    case "$diagnostics_port" in
        *[!0-9]* ) printf 'Invalid diagnostics port.\n' >&2; exit 2 ;;
    esac
    if [ "$diagnostics_port_seen" -eq 1 ]; then
        [ -n "$diagnostics_port" ] && [ "$diagnostics_port" -ge 443 ] 2>/dev/null &&
        [ "$diagnostics_port" -le 65535 ] 2>/dev/null || {
            printf 'Diagnostics port must be 443..65535.\n' >&2; exit 2; }
        exec ansible-playbook "$ROOT/ansible/playbooks/private-diagnostics.yml" -i localhost, -c local -e "diag_requested_port=$diagnostics_port"
    fi
    exec ansible-playbook "$ROOT/ansible/playbooks/private-diagnostics.yml" -i localhost, -c local
fi
if [ "$diagnostics_port_seen" -eq 1 ]; then
    printf '%s\n' '--diagnostics-port requires --diagnostics.' >&2
    exit 2
fi

if [ "$uninstall" -eq 1 ]; then
    [ "$private_diag_probe" -eq 1 ] || { printf "%s\\n" "--no-private-diag-probe is invalid with --uninstall." >&2; exit 2; }
    if [ -n "$expose" ] || [ -n "$email" ] || [ "$no_certbot" -eq 1 ] || [ "$stage_only" -eq 1 ] || [ "$#" -gt 0 ]; then
        printf '%s\n' '--uninstall must be used alone.' >&2
        exit 2
    fi
    exec ansible-playbook "$ROOT/ansible/playbooks/uninstall.yml" -i localhost, -c local
fi

# Persisted configuration is authoritative; older installations fall back to
# inspecting the currently enabled managed nginx configuration.
configured_exposure() {
    config=/etc/ocpp-csms/exposure.toml
    if [ -f "$config" ]; then
        value=$(sed -n 's/^hostname[[:space:]]*=[[:space:]]*"\([^"]*\)"[[:space:]]*$/\1/p' "$config")
        case "$value" in
            *[!a-z0-9.-]*|.*|*..*|'' ) printf 'Invalid managed exposure configuration: %s\\n' "$config" >&2; return 2 ;;
            *.*) printf '%s' "$value"; return 0 ;;
            *) printf 'Invalid managed exposure hostname in %s\\n' "$config" >&2; return 2 ;;
        esac
    fi
    recover_exposure
}

# Recover an existing CSMS public hostname only from managed nginx sites.
# Refuse ambiguous installations; never guess from generic system hostnames.
recover_exposure() {
    found=""
    count=0
    for site in /etc/nginx/sites-enabled/*; do
        [ -f "$site" ] || continue
        case "$(basename "$site")" in
            *.*) ;;
            *) continue ;;
        esac
        hostname=$(basename "$site")
        if [ -L "$site" ] &&
           [ "$(readlink -f "$site")" = "/etc/nginx/sites-available/$hostname" ] &&
           grep -Fxq '# No plaintext OCPP: ACME challenge only.' "$site" 2>/dev/null &&
           grep -Fq "server_name $hostname;" "$site" 2>/dev/null &&
           grep -Fq '/var/www/ocpp-csms-acme' "$site" 2>/dev/null &&
           grep -Fq 'proxy_set_header Sec-WebSocket-Protocol' "$site" 2>/dev/null &&
           grep -Fq 'proxy_pass http://127.0.0.1:' "$site" 2>/dev/null; then
            case "$hostname" in
                *[!a-z0-9.-]*|.*|*..*) continue ;;
            esac
            if [ -f "/etc/letsencrypt/live/$hostname/fullchain.pem" ]; then
                found=$hostname
                count=$((count + 1))
            fi
        fi
    done
    if [ "$count" -gt 1 ]; then
        printf 'Multiple managed CSMS nginx sites found; specify --expose HOSTNAME.\n' >&2
        return 2
    fi
    [ "$count" -eq 1 ] && printf '%s' "$found"
    return 0
}

if [ -n "$email" ] || [ "$no_certbot" -eq 1 ]; then
    [ -n "$expose" ] || { printf '%s\n' '--email and --no-certbot require --expose.' >&2; exit 2; }
fi

# On an ordinary reinstall, refresh a previously configured public nginx
# site after the application install; do not create exposure on private hosts.
recovered_expose=""
if [ -z "$expose" ] && [ "$stage_only" -eq 0 ]; then
    recovered_expose=$(configured_exposure) || exit $?
fi

if [ -n "$expose" ]; then
    if [ "$stage_only" -eq 1 ]; then
        printf '%s\n' '--expose cannot be combined with --stage-only.' >&2; exit 2
    fi
    case "$expose" in
        *[!a-z0-9.-]*|.*|*..*|'') printf 'Invalid public DNS hostname.\n' >&2; exit 2 ;;
        *.*) ;;
        *) printf '%s\n' '--expose requires a fully qualified DNS name.' >&2; exit 2 ;;
    esac
    playbook="$ROOT/ansible/playbooks/expose.yml"
    set -- -e "ocpp_csms_expose=$expose" "$@"
    if [ -n "$email" ]; then set -- -e "ocpp_csms_certbot_email=$email" "$@"; fi
    if [ "$no_certbot" -eq 1 ]; then set -- -e ocpp_csms_no_certbot=true "$@"; fi
fi

if [ "$stage_only" -eq 1 ]; then set -- -e ocpp_csms_stage_only=true "$@"; fi
# The regular receiver still installs; only live charger probing is suppressed.
if [ "$private_diag_probe" -eq 0 ]; then set -- -e ocpp_csms_private_diag_probe=false "$@"; fi

timing_file=$(mktemp)
trap 'rm -f "$timing_file"' EXIT HUP INT TERM
started_at=$(date +%s)
if ansible-playbook "$playbook" -i localhost, -c local -e "ocpp_csms_timing_file=$timing_file" "$@"; then
    status=0
else
    status=$?
fi
duration=$(($(date +%s) - started_at))
printf 'OCPP deployment finished in %ds\n' "$duration"
if [ -s "$timing_file" ]; then
    critical_ms=$(cat "$timing_file")
    case "$critical_ms" in
        *[!0-9]*|'') printf 'OCPP critical handoff time unavailable (invalid measurement)\n' ;;
        *) printf 'OCPP critical handoff time: %d.%03ds (stop requested to verified recovery)\n' "$((critical_ms / 1000))" "$((critical_ms % 1000))" ;;
    esac
else
    printf 'OCPP critical handoff time: n/a (no verified handoff)\n'
fi
if [ "$status" -eq 0 ] && [ -n "$recovered_expose" ]; then
    printf 'Reusing existing public exposure: %s\n' "$recovered_expose"
    if ! ansible-playbook "$ROOT/ansible/playbooks/expose.yml" -i localhost, -c local \
        -e "ocpp_csms_expose=$recovered_expose" "$@"; then
        printf 'CSMS install succeeded, but nginx exposure refresh failed.\n' >&2
        status=1
    fi
fi
exit "$status"
