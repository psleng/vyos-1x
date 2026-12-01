# Copyright (C) 2026 Perle Systems Limited
#
# This library is free software; you can redistribute it and/or
# modify it under the terms of the GNU Lesser General Public
# License as published by the Free Software Foundation; either
# version 2.1 of the License, or (at your option) any later version.
#
# This library is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
# Lesser General Public License for more details.
#
# You should have received a copy of the GNU Lesser General Public License
# along with this library.  If not, see <http://www.gnu.org/licenses/>.

"""Calls to the PerleCLOUD agent's local API on its Unix socket.

The agent (igos-cloud-proxy) serves JWKS and cloud-session status on
``/run/igos-cloud-proxy/local-api.sock`` (root and www-data only). The API
server runs as root and calls it there directly, rather than looping through
nginx over HTTPS without certificate checks.
"""

import http.client
import json
import socket

AGENT_SOCKET = '/run/igos-cloud-proxy/local-api.sock'


class AgentHTTPError(Exception):
    def __init__(self, status: int, reason: str):
        super().__init__(f'{status} {reason}')
        self.status = status


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__('localhost', timeout=timeout)
        self._path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            sock.connect(self._path)
        except OSError:
            sock.close()
            raise
        self.sock = sock


def agent_request(method: str, path: str, body=None, timeout: float = 10):
    """Return the agent's JSON reply to ``method /perlecloud<path>``.

    Raises TimeoutError, AgentHTTPError for a non-2xx reply, or OSError when
    the agent is not running.
    """
    conn = _UnixHTTPConnection(AGENT_SOCKET, timeout)
    try:
        headers = {}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
        conn.request(method, f'/perlecloud{path}', body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        if not 200 <= resp.status < 300:
            raise AgentHTTPError(resp.status, resp.reason)
        return json.loads(data)
    finally:
        conn.close()
