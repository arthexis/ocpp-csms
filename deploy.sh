#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

usage_error() {
    printf '%s\n' "$1" >&2
    exit 2
}

diagnostics_usage() {
    usage_error 'Use --diagnostics [--diagnostics-port PORT] (private charger-only receiver).'
}

# Resolve exactly one primary operation. Repeated selections of the same mode
# are harmless; no mode can silently turn into a different operation.
select_mode() {
    if [ "$mode" = install ] || [ "$mode" = "$1" ]; then
        mode=$1
        return
    fi
    case "$mode:$1" in
        expose:stage|stage:expose) usage_error '--expose cannot be combined with --stage-only.' ;;
        diagnostics:*|*:diagnostics) diagnostics_usage ;;
        uninstall:*|*:uninstall) usage_error '--uninstall must be used alone.' ;;
    esac
    usage_error 'Incompatible deployment modes.'
}

# Return 1 for malformed hostnames, 2 for a name without a DNS suffix.
validate_hostname() {
    case "$1" in
        *[!a-z0-9.-]*|.*|*..*|'') return 1 ;;
        *.*) return 0 ;;
        *) return 2 ;;
    esac
}

parse_prune_options() {
    prune_mode=--dry-run
    prune_json=
    seen_mode=0
    for option in "$@"; do
        case "$option" in
            --dry-run|--apply)
                [ "$seen_mode" -eq 0 ] || usage_error 'Duplicate prune mode'
                prune_mode=$option; seen_mode=1 ;;
            --json)
                [ -z "$prune_json" ] || usage_error 'Duplicate --json'
                prune_json=--json ;;
            *) usage_error 'Usage: ./deploy.sh --prune [--dry-run|--apply] [--json]' ;;
        esac
    done
}

parse_mcp_options() {
    [ "$#" -ge 3 ] && [ "$#" -le 4 ] ||
        usage_error 'Usage: ./deploy.sh --mcp-read-only NODE ACTIVE_REVISION PROVIDER_SHA256 [--apply]'
    mcp_node=$1; mcp_revision=$2; mcp_digest=$3
    case "$mcp_node" in
        ''|[-]*|*[!a-z0-9-]*) usage_error 'Invalid target node' ;;
    esac
    case "$mcp_revision$mcp_digest" in
        *[!a-f0-9]*) usage_error 'Invalid revision or provider digest' ;;
    esac
    [ "${#mcp_revision}" -eq 40 ] && [ "${#mcp_digest}" -eq 64 ] ||
        usage_error 'Expected full revision and SHA-256'
    mcp_apply=false
    if [ "$#" -eq 4 ]; then
        [ "$4" = --apply ] || usage_error 'Unsupported registration mode'
        mcp_apply=true
    fi
}

validate_regular_options() {
    if [ "$mode" = diagnostics ]; then
        if [ -n "$email" ] || [ "$no_certbot" -eq 1 ] ||
           [ "$private_diag_probe" -eq 0 ] || [ "$#" -ne 0 ]; then
            diagnostics_usage
        fi
        if [ "$diagnostics_port_seen" -eq 1 ]; then
            case "$diagnostics_port" in
                *[!0-9]*) usage_error 'Invalid diagnostics port.' ;;
            esac
            [ -n "$diagnostics_port" ] && [ "$diagnostics_port" -ge 443 ] 2>/dev/null &&
                [ "$diagnostics_port" -le 65535 ] 2>/dev/null ||
                usage_error 'Diagnostics port must be 443..65535.'
        fi
        return
    fi
    [ "$diagnostics_port_seen" -eq 0 ] || usage_error '--diagnostics-port requires --diagnostics.'
    if [ "$mode" = uninstall ]; then
        [ "$private_diag_probe" -eq 1 ] || usage_error '--no-private-diag-probe is invalid with --uninstall.'
        [ -z "$email" ] && [ "$no_certbot" -eq 0 ] && [ "$#" -eq 0 ] ||
            usage_error '--uninstall must be used alone.'
        return
    fi
    if [ -n "$email" ] || [ "$no_certbot" -eq 1 ]; then
        [ "$mode" = expose ] || usage_error '--email and --no-certbot require --expose.'
    fi
    if [ "$mode" = expose ]; then
        if validate_hostname "$expose"; then
            :
        elif [ "$?" -eq 2 ]; then
            usage_error '--expose requires a fully qualified DNS name.'
        else
            usage_error 'Invalid public DNS hostname.'
        fi
    fi
}

set_option() {
    case "$1" in
        --expose)
            select_mode expose
            [ -n "$2" ] || usage_error 'Missing value for --expose.'
            expose=$2 ;;
        --email)
            [ -n "$2" ] || usage_error 'Missing value for --email.'
            email=$2 ;;
        --diagnostics-port)
            [ "$diagnostics_port_seen" -eq 0 ] || usage_error 'Duplicate diagnostics port.'
            diagnostics_port_seen=1
            diagnostics_port=$2 ;;
    esac
}

# Pure argument handling: no lock preparation, file inspection, or Ansible.
# The caller shifts only the consumed wrapper arguments, keeping the original
# remaining argv intact (including spaces, glob characters and empty values).
parse_options() {
    argc=$#
    mode=install
    case "${1:-}" in
        --prune)
            mode=prune; shift
            parse_prune_options "$@"
            consumed=$argc
            return ;;
        --mcp-read-only)
            mode=mcp; shift
            parse_mcp_options "$@"
            consumed=$argc
            return ;;
    esac

    expose=
    email=
    no_certbot=0
    private_diag_probe=1
    diagnostics_port=
    diagnostics_port_seen=0

    while [ "$#" -gt 0 ]; do
        case "$1" in
            --expose|--email|--diagnostics-port)
                [ "$#" -ge 2 ] || usage_error "Missing value for $1."
                set_option "$1" "$2"; shift 2 ;;
            --expose=*|--email=*|--diagnostics-port=*)
                set_option "${1%%=*}" "${1#*=}"; shift ;;
            --no-certbot) no_certbot=1; shift ;;
            --uninstall) select_mode uninstall; shift ;;
            --stage-only) select_mode stage; shift ;;
            --diagnostics) select_mode diagnostics; shift ;;
            --no-private-diag-probe) private_diag_probe=0; shift ;;
            --) shift; break ;;
            -*) usage_error "Unknown deployment option: $1" ;;
            *) break ;;
        esac
    done

    consumed=$((argc - $#))
    validate_regular_options "$@"
}

acquire_owner_lock() {
    # Same effective-account authority as backup and pruning. The open
    # descriptor survives every dispatch, including standalone exec modes.
    lock_helper="$ROOT/src/ocpp_csms/owner_lock.py"
    lock_path=$( (umask 077; python3 -I "$lock_helper" prepare) ) || exit 2
    exec 9<>"$lock_path"
    if ! flock -n 9; then
        printf '%s\n' 'Another ocpp-csms deployment/prune holds the owner lock' >&2
        exit 3
    fi
    python3 -I "$lock_helper" verify || exit 2
}

# Persisted configuration is authoritative; retain the legacy nginx recovery
# until the remaining fleet has been inspected (epic #428, P1.2).
configured_exposure() {
    config=/etc/ocpp-csms/exposure.toml
    if [ -f "$config" ]; then
        value=$(sed -n 's/^hostname[[:space:]]*=[[:space:]]*"\([^"]*\)"[[:space:]]*$/\1/p' "$config") || return 2
        if validate_hostname "$value"; then
            printf '%s' "$value"
            return 0
        fi
        printf 'Invalid managed exposure configuration: %s\n' "$config" >&2
        return 2
    fi
    recover_exposure
}

# Recover only a canonical managed nginx site, never a generic hostname.
recover_exposure() {
    found=
    count=0
    for site in /etc/nginx/sites-enabled/*; do
        hostname=${site##*/}
        if [ -f "$site" ] && validate_hostname "$hostname" &&
           [ -L "$site" ] &&
           [ "$(readlink -f "$site")" = "/etc/nginx/sites-available/$hostname" ] &&
           grep -Fxq '# No plaintext OCPP: ACME challenge only.' "$site" 2>/dev/null &&
           grep -Fq "server_name $hostname;" "$site" 2>/dev/null &&
           grep -Fq '/var/www/ocpp-csms-acme' "$site" 2>/dev/null &&
           grep -Fq 'proxy_set_header Sec-WebSocket-Protocol' "$site" 2>/dev/null &&
           grep -Fq 'proxy_pass http://127.0.0.1:' "$site" 2>/dev/null &&
           [ -f "/etc/letsencrypt/live/$hostname/fullchain.pem" ]; then
            found=$hostname
            count=$((count + 1))
        fi
    done
    if [ "$count" -gt 1 ]; then
        printf 'Multiple managed CSMS nginx sites found; specify --expose HOSTNAME.\n' >&2
        return 2
    fi
    printf '%s' "$found"
}

# One definition of Ansible invocation. Standalone operations replace this
# process; a normal install keeps the lock held across optional WSS refresh.
run_playbook() {
    execution=$1
    playbook_name=$2
    shift 2
    set -- ansible-playbook "$ROOT/ansible/playbooks/$playbook_name.yml" -i localhost, -c local "$@"
    if [ "$execution" = exec ]; then
        exec "$@"
    fi
    "$@"
}

report_timing() {
    duration=$(($(date +%s) - started_at))
    printf 'OCPP deployment finished in %ds\n' "$duration"
    if [ ! -s "$timing_file" ]; then
        printf 'OCPP critical handoff time: n/a (no verified handoff)\n'
        return
    fi
    critical_ms=$(cat "$timing_file") || critical_ms=
    # A broken measurement must never mask the actual playbook exit status.
    case "$critical_ms" in
        *[!0-9]*|'') ;;
        *)
            if [ "${#critical_ms}" -le 15 ]; then
                # Normalize decimal leading zeroes before shell arithmetic.
                critical_ms=${critical_ms#"${critical_ms%%[!0]*}"}
                critical_ms=${critical_ms:-0}
                printf 'OCPP critical handoff time: %d.%03ds (stop requested to verified recovery)\n' \
                    "$((critical_ms / 1000))" "$((critical_ms % 1000))"
                return
            fi ;;
    esac
    printf 'OCPP critical handoff time unavailable (invalid measurement)\n'
}

run_timed_playbook() {
    timing_file=$(mktemp) || return 1
    trap 'rm -f "$timing_file"' EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
    started_at=$(date +%s) || return 1
    playbook_status=0
    timed_playbook=$1
    shift
    run_playbook wait "$timed_playbook" -e "ocpp_csms_timing_file=$timing_file" "$@" || playbook_status=$?
    report_timing
    return "$playbook_status"
}

run_deployment() {
    recovered_expose=
    playbook=install
    case "$mode" in
        install)
            recovered_expose=$(configured_exposure) || return $? ;;
        stage)
            set -- -e ocpp_csms_stage_only=true "$@" ;;
        expose)
            playbook=expose
            set -- -e "ocpp_csms_expose=$expose" "$@"
            if [ -n "$email" ]; then set -- -e "ocpp_csms_certbot_email=$email" "$@"; fi
            if [ "$no_certbot" -eq 1 ]; then set -- -e ocpp_csms_no_certbot=true "$@"; fi ;;
    esac
    # The regular receiver still installs; only live charger probing is suppressed.
    if [ "$private_diag_probe" -eq 0 ]; then
        set -- -e ocpp_csms_private_diag_probe=false "$@"
    fi

    status=0
    run_timed_playbook "$playbook" "$@" || status=$?
    if [ "$status" -eq 0 ] && [ -n "$recovered_expose" ]; then
        printf 'Reusing existing public exposure: %s\n' "$recovered_expose"
        if ! run_playbook wait expose -e "ocpp_csms_expose=$recovered_expose" "$@"; then
            printf 'CSMS install succeeded, but nginx exposure refresh failed.\n' >&2
            status=1
        fi
    fi
    return "$status"
}

dispatch() {
    # Prune requires neither Ansible nor APT, but always the same owner lock.
    if [ "$mode" = prune ]; then
        exec python3 "$ROOT/scripts/release_prune.py" --owner csms \
            --root "${lock_path%/.local/state/ocpp-csms/deploy.lock}/.local/share/ocpp-csms" --cli /usr/local/bin/ocpp-csms \
            "$prune_mode" ${prune_json:+"$prune_json"}
    fi
    command -v ansible-playbook >/dev/null 2>&1 || {
        printf '%s\n' 'Missing required command: ansible-playbook' >&2
        exit 1
    }
    case "$mode" in
        mcp)
            run_playbook exec mcp-read-registration \
                -e "{\"mcp_node\":\"$mcp_node\",\"mcp_revision\":\"$mcp_revision\",\"mcp_provider_sha256\":\"$mcp_digest\",\"mcp_apply\":$mcp_apply}" ;;
        diagnostics)
            if [ "$diagnostics_port_seen" -eq 1 ]; then
                set -- -e "diag_requested_port=$diagnostics_port"
            fi
            run_playbook exec private-diagnostics "$@" ;;
        uninstall)
            run_playbook exec uninstall ;;
        install|stage|expose)
            run_deployment "$@" ;;
    esac
}

main() {
    if [ "$(id -u)" -eq 0 ]; then
        printf 'Do not run deploy.sh as root or with sudo.\n' >&2
        exit 1
    fi
    parse_options "$@"
    shift "$consumed"

    # Do not inherit a group-writable caller umask. Private state still uses
    # its own stricter umask. No owner lock or other mutation for rejected CLI.
    umask 022
    acquire_owner_lock
    dispatch "$@"
}

main "$@"
