"""Decides which websites the browser may automate. Everything else is manual."""
from dataclasses import dataclass
from urllib.parse import urlparse

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


@dataclass
class Decision:
    supported: bool
    code: str | None = None
    reason: str | None = None
    host: str | None = None


class AutomationPolicy:
    def __init__(self, allowed_hosts: list[str], allow_local: bool = False,
                 local_hosts: set[str] | None = None):
        self.allowed = {h.strip().lower() for h in allowed_hosts if h.strip()}
        self.allow_local = allow_local
        self.local_hosts = set(local_hosts) if local_hosts is not None else set(LOCAL_HOSTS)

    def check(self, url: str) -> Decision:
        try:
            parts = urlparse(url)
            host = (parts.hostname or "").lower()
        except ValueError:
            return Decision(False, "unsupported_site", "The job link is not a valid web address.")
        if parts.scheme not in ("http", "https") or not host:
            return Decision(False, "unsupported_site", "Only http(s) links can be opened.")
        if parts.username or parts.password:
            return Decision(False, "unsupported_site", "Links with embedded credentials are never opened.", host)
        if host in self.local_hosts:
            if self.allow_local:
                return Decision(True, host=host)
            return Decision(False, "unsupported_site", "Local addresses are disabled.", host)
        if parts.scheme != "https":
            return Decision(False, "unsupported_site", "Only secure (https) sites can be automated.", host)
        if host in self.allowed:
            return Decision(True, host=host)
        return Decision(
            False, "unsupported_site",
            f"{host} is not on your list of automation-approved sites. Apply manually with the link below.",
            host,
        )

    def host_allowed(self, url: str) -> bool:
        return self.check(url).supported