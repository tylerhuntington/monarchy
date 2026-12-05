"""Bounded read-only client for a host-managed evidence socket.

The wire request names only an event. The host must independently identify the
coordinator's authorized action and read the native launch / delegated run.
There is deliberately no command to install a server or submit an attestation.
"""
import json
import os
from pathlib import Path
import socket
import stat
import time

from .config import ConfigError, _unique_object

SOCKET_PATH = Path('/var/run/monarchy/t3-readback.sock')
LIMIT = 32768


def _invalid_number(_):
    raise ValueError('nonfinite readback value')


def read_event(event):
    try:
        directory = SOCKET_PATH.parent.lstat()
        endpoint = SOCKET_PATH.lstat()
        if (directory.st_uid or directory.st_mode & 0o022 or not stat.S_ISDIR(directory.st_mode)
                or endpoint.st_uid or not stat.S_ISSOCK(endpoint.st_mode)):
            raise ConfigError('T3 host readback requires a protected host-owned socket')
        deadline = time.monotonic() + 2
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(2)
            channel.connect(os.fspath(SOCKET_PATH))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            channel.settimeout(remaining)
            channel.sendall(json.dumps({'version': 1, 'read_event': event}).encode() + b'\n')
            channel.shutdown(socket.SHUT_WR)
            raw = bytearray()
            while len(raw) <= LIMIT:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                channel.settimeout(remaining)
                chunk = channel.recv(min(4096, LIMIT + 1 - len(raw)))
                if not chunk:
                    value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_number)
                    if type(value) is dict:
                        return value
                    break
                raw.extend(chunk)
    except (ValueError, OSError, RecursionError) as exc:
        raise ConfigError('authoritative T3 host evidence unavailable; hold this event') from exc
    raise ConfigError('invalid or oversized T3 host readback')
