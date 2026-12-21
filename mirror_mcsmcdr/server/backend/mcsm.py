import json
from typing import Any

import requests
from requests import Response

from mirror_mcsmcdr.config.proxy_config import MCSMConfig
from mirror_mcsmcdr.server.action import Action, ActionResult
from mirror_mcsmcdr.server.backend.base import ServerBackend
from mirror_mcsmcdr.server.status import Evidence, ServerState


class MCSManagerProxyError(Exception):
    """
    An error reply from the MCSManager panel.

    ``detail`` is the panel's own message, which may reveal its setup, so it is for the console only.
    """

    def __init__(self, req: Response) -> None:
        body = req.text
        try:
            error = json.loads(body)
            if isinstance(error, dict):
                error = error.get("error", error.get("data", error))
            self.detail = str(error)
        except (ValueError, RecursionError):
            # A reverse proxy may return an entire HTML page instead of JSON.
            self.detail = " ".join(body[:256].splitlines())
        self.status_code = req.status_code
        super().__init__(f"[{self.status_code}] {self.detail}")


# Transient errors. A failed request's message contains the URL with the API key, so show it on the console only.
REQUEST_ERRORS: tuple[type[Exception], ...] = (MCSManagerProxyError, requests.RequestException, json.JSONDecodeError)


class MCSManagerProxy(ServerBackend):
    """Control the mirror through the MCSManager panel API."""

    supports = frozenset({Action.START, Action.STOP, Action.KILL})

    _PANEL_STATES = {
        -1: ServerState.UNKNOWN,
        0: ServerState.STOPPED,
        1: ServerState.STOPPING,
        2: ServerState.STARTING,
        3: ServerState.RUNNING,
    }
    _REQUEST_TIMEOUT = 10

    def __init__(self, config: MCSMConfig) -> None:
        self.url = config.url.rstrip("/")
        self.params = {"uuid": config.uuid, "remote_uuid": config.remote_uuid, "apikey": config.apikey}

    def _request(self, path: str) -> Any:
        """
        GET ``path`` from the panel and return the parsed JSON reply.

        :raises MCSManagerProxyError: The panel answered with a status other than 200.
        """
        req: Response = requests.get(url=self.url + path, params=self.params, timeout=self._REQUEST_TIMEOUT)
        if req.status_code != 200:
            raise MCSManagerProxyError(req)
        return json.loads(req.text)

    def observe(self) -> Evidence:
        return Evidence(panel_state=self._PANEL_STATES[self._request("/api/instance")["data"]["status"]])

    def _start(self, result: ActionResult) -> ActionResult:
        self._request("/api/protected_instance/open")
        return result

    def _stop(self, result: ActionResult) -> ActionResult:
        self._request("/api/protected_instance/stop")
        return result

    def _kill(self, result: ActionResult) -> ActionResult:
        self._request("/api/protected_instance/kill")
        return result
