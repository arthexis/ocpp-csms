"""Build and validate the GWay v1 provider manifest without privileged execution."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import re
import socket
import stat
import subprocess
import sys
from pathlib import Path


def deployment_declaration(checkout: str, revision: str) -> dict:
    """Validate the explicitly selected local owner's gway-003 recipe."""
    if socket.gethostname().split(".", 1)[0] != "gway-003":
        raise ValueError("deployment not authorized for this host")
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("invalid deployment revision")
    expected = home / ".local/share/ocpp-csms/checkouts" / revision
    path = Path(checkout)
    if path != expected or path.resolve(strict=True) != path:
        raise ValueError("invalid deployment checkout")
    runner = path / "broker-deploy.sh"
    for item in (path, runner, *(p for p in path.parents if p == home or home in p.parents)):
        info = item.lstat()
        if item.is_symlink() or info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022:
            raise ValueError("unsafe deployment path")
    if not path.is_dir() or not runner.is_file() or not runner.stat().st_mode & 0o111:
        raise ValueError("invalid deployment runner")

    def git(*args):
        return subprocess.run(["git", "-C", str(path), *args], check=True,
                              capture_output=True, text=True, timeout=15).stdout.strip()

    if git("rev-parse", "--verify", "HEAD") != revision or git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("deployment checkout revision or cleanliness mismatch")
    if git("config", "--get", "remote.origin.url") != "https://github.com/arthexis/ocpp-csms.git":
        raise ValueError("deployment checkout origin mismatch")
    return {"schema": 1, "checkout": str(path), "runner": str(runner), "revision": revision}


def retained_declaration(previous: dict) -> dict | None:
    if type(previous) is not dict:
        raise ValueError("invalid previous registration")
    if "deployment" not in previous:
        return None
    candidate = previous["deployment"]
    if type(candidate) is not dict or set(candidate) != {"schema", "checkout", "runner", "revision"}:
        raise ValueError("invalid previous deployment declaration")
    if candidate != deployment_declaration(candidate["checkout"], candidate["revision"]):
        raise ValueError("invalid previous deployment declaration")
    return candidate


def manifest(executable: str, revision: str, data_dir: str, mode: str,
             deployment: dict | None = None) -> dict:
    path = Path(executable)
    data = Path(data_dir)
    if (not path.is_absolute() or str(path) != executable or ".." in path.parts
            or path.name != "ocpp-csms-mcp" or path.resolve(strict=True) != path
            or not data.is_absolute() or str(data) != data_dir or ".." in data.parts
            or not re.fullmatch(r"[0-9a-f]{40}", revision)
            or mode not in ("read", "execute")):
        raise ValueError("invalid provider registration")
    if path.parent.parent.parent.name not in (revision[:12], revision[:12] + "-dev"):
        raise ValueError("release revision mismatch")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022 or not info.st_mode & 0o111:
        raise ValueError("unsafe provider executable")
    argv = [executable, "--data-dir", data_dir]
    if mode == "execute":
        argv.append("--enable-execute")
    result = {"source_id": "ocpp", "revision": revision, "executable": executable, "argv": argv}
    if deployment is not None:
        if mode != "read":
            raise ValueError("deployment declaration requires read-only provider")
        result["deployment"] = deployment
    if len(json.dumps(result).encode()) > 8192:
        raise ValueError("oversized provider manifest")
    return result


def read_registration(executable: str, revision: str, data_dir: str) -> dict:
    """Render the installed read-only provider declaration for GWay Remote."""
    manifest(executable, revision, data_dir, "read")
    path = Path(executable)
    root = path.parents[4]
    stable = root / "current/venv/bin/ocpp-csms-mcp"
    if stable.resolve(strict=True) != path:
        raise ValueError("provider does not match active release")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    from ocpp_csms.mcp_provider import tools
    return {"schema_version": 1, "source_id": "ocpp", "revision": revision,
            "transport": {"type": "stdio", "executable": str(stable),
                          "argv": [str(stable), "--data-dir", data_dir],
                          "executable_sha256": digest.hexdigest()},
            "tools": tools(enable_execute=False)}


def check_previous(previous: dict, current: Path, data_dir: str, max_mode: str = "execute") -> None:
    if type(previous) is not dict or not current.is_symlink():
        raise ValueError("no previous registration")
    exe = str(current.resolve(strict=True) / "venv/bin/ocpp-csms-mcp")
    revision = previous.get("revision")
    if not isinstance(revision, str) or current.resolve().name not in (revision[:12], revision[:12] + "-dev"):
        raise ValueError("previous revision mismatch")
    mode = "execute" if previous.get("argv", [])[-1:] == ["--enable-execute"] else "read"
    if mode == "execute" and max_mode != "execute":
        raise ValueError("previous execution exceeds requested policy")
    if previous != manifest(exe, revision, data_dir, mode, retained_declaration(previous)):
        raise ValueError("previous provider does not match writer")


def verify_writer(service: str, executable: Path) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9_.@-]+\.service", service):
        raise ValueError("invalid service")
    def show(key):
        return subprocess.run(["systemctl", "show", service, "-p", key, "--value"],
                              check=True, capture_output=True, text=True, timeout=3).stdout.strip()
    unit = show("ExecStart")
    expected = str(executable.parent / "ocpp-csms")
    # systemctl's structured path= field must point to the immutable release.
    if not re.search(r"(?:^|[ {])path=" + re.escape(expected) + r"(?=[ ;}]|$)", unit):
        raise ValueError("writer release mismatch")
    import pwd
    if show("User") != pwd.getpwuid(os.geteuid()).pw_name:
        raise ValueError("writer identity mismatch")


def probe(data_dir: Path, mode: str) -> None:
    from ocpp_csms.mcp_provider import _evidence
    with _evidence(data_dir) as db:
        db.execute("SELECT 1").fetchone()
    if mode == "execute":
        path = data_dir / "control.sock"
        info = path.lstat()
        if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o660 or not os.access(path, os.W_OK)):
            raise ValueError("control socket does not match service identity")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    render = subs.add_parser("render")
    render.add_argument("--executable", required=True)
    render.add_argument("--revision", required=True)
    render.add_argument("--data-dir", required=True)
    render.add_argument("--mode", choices=("read", "execute"), required=True)
    render.add_argument("--deployment-checkout")
    render.add_argument("--deployment-revision")
    render.add_argument("--retain-deployment", action="store_true")
    declaration = subs.add_parser("render-registration")
    declaration.add_argument("--executable", required=True)
    declaration.add_argument("--revision", required=True)
    declaration.add_argument("--data-dir", required=True)
    prior = subs.add_parser("check-previous")
    prior.add_argument("--current", type=Path, required=True)
    prior.add_argument("--data-dir", required=True)
    prior.add_argument("--service", required=True)
    prior.add_argument("--max-mode", choices=("read", "execute"), default="execute")
    verify = subs.add_parser("probe")
    verify.add_argument("--data-dir", type=Path, required=True)
    verify.add_argument("--service", required=True)
    verify.add_argument("--executable", type=Path, required=True)
    verify.add_argument("--mode", choices=("read", "execute"), required=True)
    args = parser.parse_args()
    try:
        if args.command == "render":
            if bool(args.deployment_checkout) != bool(args.deployment_revision):
                raise ValueError("deployment checkout and revision must be supplied together")
            declaration = None
            if args.deployment_checkout:
                declaration = deployment_declaration(args.deployment_checkout, args.deployment_revision)
            elif args.retain_deployment:
                raw = sys.stdin.read(8193)
                if len(raw) > 8192:
                    raise ValueError("oversized provider manifest")
                declaration = retained_declaration(json.loads(raw))
            print(json.dumps(manifest(args.executable, args.revision, args.data_dir, args.mode, declaration), sort_keys=True))
        elif args.command == "render-registration":
            print(json.dumps(read_registration(args.executable, args.revision, args.data_dir), sort_keys=True))
        elif args.command == "check-previous":
            raw = sys.stdin.read(8193)
            if len(raw) > 8192:
                raise ValueError("oversized provider manifest")
            check_previous(json.loads(raw), args.current, args.data_dir, args.max_mode)
            verify_writer(args.service, args.current.resolve(strict=True) / "venv/bin/ocpp-csms-mcp")
        else:
            verify_writer(args.service, args.executable)
            probe(args.data_dir, args.mode)
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        # Emit fixed diagnostics only, never arbitrary exception text or paths.
        reasons = {
            "unsafe provider executable": "unsafe_provider_executable",
            "unsafe deployment path": "unsafe_deployment_path",
            "deployment checkout revision or cleanliness mismatch": "deployment_checkout_mismatch",
            "deployment checkout origin mismatch": "deployment_origin_mismatch",
            "deployment not authorized for this host": "deployment_host_denied",
            "release revision mismatch": "release_revision_mismatch",
        }
        reason = reasons.get(str(exc), "provider_validation_failed") if type(exc) is ValueError else "provider_validation_failed"
        print(reason, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
