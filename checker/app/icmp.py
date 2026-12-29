"""Ping and traceroute, using Linux "ping sockets".

These sockets can only send ping packets, so they work without root. Linux
allows them for the groups listed in net.ipv4.ping_group_range, which the
Kubernetes files set for our pods. IPv4 only.
"""

import os
import select
import socket
import struct
import time
from dataclasses import dataclass

ECHO_REQUEST = 8
ECHO_REPLY = 0
TIME_EXCEEDED = 11
# From the Linux headers. Python has no names for these.
IP_RECVERR = 11
MSG_ERRQUEUE = 0x2000
ORIGIN_ICMP = 2


@dataclass
class Answer:
    address: str
    ms: float
    reached: bool  # True: the target itself. False: a router on the way.


def checksum(data: bytes) -> int:
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total >> 16) + (total & 0xFFFF)
    return ~(total + (total >> 16)) & 0xFFFF


def echo_request(sequence: int) -> bytes:
    payload = os.urandom(32)
    header = struct.pack("!BBHHH", ECHO_REQUEST, 0, 0, 0, sequence)
    return struct.pack("!BBHHH", ECHO_REQUEST, 0, checksum(header + payload), 0, sequence) + payload


def probe(ip: str, sequence: int = 1, ttl: int = 64, timeout: float = 1.0) -> Answer | None:
    """Send one ping. Return who answered, or None if nobody did in time.

    Every router lowers the TTL by one. The router that brings it to zero
    drops the packet and tells us so. That is how traceroute finds each hop.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, ttl)
        sock.setsockopt(socket.IPPROTO_IP, IP_RECVERR, 1)  # tell us about routers' answers
        sock.setblocking(False)
        started = time.perf_counter()
        sock.sendto(echo_request(sequence), (ip, 0))
        poller = select.poll()
        poller.register(sock, select.POLLIN)  # POLLERR is always reported too

        while (left := timeout - (time.perf_counter() - started)) > 0:
            events = poller.poll(left * 1000)
            ms = (time.perf_counter() - started) * 1000
            for _, event in events:
                if event & select.POLLERR:
                    router = read_router_answer(sock)
                    if router:
                        return Answer(router, ms, reached=False)
                elif event & select.POLLIN:
                    data, (address, _) = sock.recvfrom(1024)
                    if data[0] == ECHO_REPLY and struct.unpack("!H", data[6:8])[0] == sequence:
                        return Answer(address, ms, reached=True)
    return None


def read_router_answer(sock: socket.socket) -> str | None:
    """Read the address of the router that sent "time exceeded"."""
    _, extras, _, _ = sock.recvmsg(1024, 512, MSG_ERRQUEUE)
    for level, kind, data in extras:
        if level == socket.IPPROTO_IP and kind == IP_RECVERR:
            _, origin, icmp_type = struct.unpack("=IBB", data[:6])
            if origin == ORIGIN_ICMP and icmp_type == TIME_EXCEEDED:
                return socket.inet_ntoa(data[20:24])  # after 16 bytes of error, 4 of family and port
    return None
