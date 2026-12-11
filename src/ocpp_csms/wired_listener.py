"""Restrict satellite OCPP sockets by ingress device, including TLS reloads."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from pathlib import Path
import socket

import websockets


class Listeners:
    def __init__(self, servers):
        self.servers = servers

    def close(self, **kwargs):
        for server in self.servers:
            server.close(**kwargs)

    async def wait_closed(self):
        await asyncio.gather(*(server.wait_closed() for server in self.servers))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.close()
        await self.wait_closed()


async def serve(handler, host, port, *, interface=None, **kwargs):
    if not interface:
        return await websockets.serve(handler, host, port, **kwargs)
    link = Path("/sys/class/net") / interface
    if (not interface or "/" in interface or interface in {"lo", "any", ".", ".."}
            or (link / "wireless").exists() or (link / "phy80211").exists()
            or (link / "type").read_text().strip() != "1"):
        raise ValueError("invalid_ocpp_wired_interface")

    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    loopback = "::1" if family == socket.AF_INET6 else "127.0.0.1"
    servers = Listeners([])
    try:
        with ExitStack() as pending:
            for device, address in ((interface, host), ("lo", loopback)):
                sock = pending.enter_context(socket.socket(family, socket.SOCK_STREAM))
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, device.encode() + b"\0")
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == socket.AF_INET6:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                sock.bind((address, port))
                port = sock.getsockname()[1]
                listener = sock.dup()
                try:
                    servers.servers.append(await websockets.serve(handler, sock=listener, **kwargs))
                except BaseException:
                    listener.close()
                    raise
            return servers
    except BaseException:
        servers.close()
        await servers.wait_closed()
        raise
