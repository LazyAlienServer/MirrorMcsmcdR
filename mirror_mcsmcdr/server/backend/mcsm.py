import json
from typing import Any, Optional
from urllib.parse import quote_plus, urlsplit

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

    def __init__(self, req: Response, apikey: Optional[str] = None) -> None:
        body = req.text
        excerpt = False
        try:
            error = json.loads(body)
            if isinstance(error, dict):
                error = error.get("error", error.get("data", error))
            self.detail = str(error)
        except (ValueError, RecursionError):
            # A reverse proxy may return an entire HTML page instead of JSON.
            self.detail = body
            excerpt = True
        if apikey:
            query = req.url.partition("?")[2] if req.url else ""
            if query:
                self.detail = self.detail.replace(query, "[redacted]")
            self.detail = self.detail.replace(quote_plus(apikey), "[redacted]").replace(apikey, "[redacted]")
        if excerpt:
            self.detail = " ".join(self.detail[:256].splitlines())
        self.status_code = req.status_code
        super().__init__(f"[{self.status_code}] {self.detail}")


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
        try:
            req: Response = requests.get(url=self.url + path, params=self.params, timeout=self._REQUEST_TIMEOUT)
        except requests.RequestException as error:
            # Preserve the exception class for callers, but not the URL or the underlying connection trace.
            try:
                panel = urlsplit(self.url)
                origin = f"{panel.scheme}://{panel.netloc.rsplit('@', 1)[-1]}" if panel.netloc else ""
            except ValueError:
                origin = ""
            error.args = (origin,)
            raise error from None
        if req.status_code != 200:
            raise MCSManagerProxyError(req, self.params["apikey"])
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
