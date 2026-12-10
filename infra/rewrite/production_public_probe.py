"""Verify the public production Mail protocol using fixed, unauthenticated GETs."""

from __future__ import annotations

from dataclasses import dataclass
from http.client import HTTPException
import json
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, OpenerDirector, ProxyHandler, Request, build_opener


ORIGIN = "https://mail.moesegfault.dev"
API_VERSION = "2"
BODY_LIMIT = 8192


@dataclass(frozen=True)
class Probe:
    name: str
    path: str
    http_status: int
    fields: dict[str, str | int]
    protocol: str | None = None


PROBES = (
    Probe("health", "/health", 200, {"status": "ok", "api_version": API_VERSION}),
    Probe("outdated client", "/v1/addresses", 426, {"status": 426, "code": "required_client_version"}, "1"),
    Probe("unauthenticated client", "/v1/addresses", 401, {"status": 401, "code": "unauthorized"}, API_VERSION),
)


class ProbeError(ValueError):
    """Report a bounded protocol failure without a server response body."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: object, code: int, msg: str, headers: object, newurl: str,
    ) -> None:
        return None


def verify_probe(opener: OpenerDirector, probe: Probe) -> None:
    url = ORIGIN + probe.path
    headers = {
        "Accept": "application/json, application/problem+json",
        "User-Agent": "amail-release-public-probe/0.5.0",
    }
    if probe.protocol is not None:
        headers["X-Amail-Api-Version"] = probe.protocol
    request = Request(url, method="GET", headers=headers)
    try:
        try:
            response = opener.open(request, timeout=15)
        except HTTPError as error:
            response = error
        with response:
            if response.geturl() != url or 300 <= response.status < 400:
                raise ProbeError(f"{probe.name}: unexpected redirect")
            if response.status != probe.http_status:
                raise ProbeError(f"{probe.name}: expected HTTP {probe.http_status}, got {response.status}")
            if response.headers.get_all("X-Amail-Api-Version") != [API_VERSION]:
                raise ProbeError(f"{probe.name}: unexpected API protocol header")
            if response.headers.get_content_type() not in ("application/json", "application/problem+json"):
                raise ProbeError(f"{probe.name}: response is not JSON")
            data = response.read(BODY_LIMIT + 1)
    except (OSError, HTTPException) as error:
        raise ProbeError(f"{probe.name}: production endpoint unavailable") from error
    if len(data) > BODY_LIMIT:
        raise ProbeError(f"{probe.name}: response exceeds the body limit")
    try:
        body = json.loads(data)
    except (ValueError, RecursionError) as error:
        raise ProbeError(f"{probe.name}: invalid JSON response") from error
    if not isinstance(body, dict) or any(body.get(key) != value for key, value in probe.fields.items()):
        raise ProbeError(f"{probe.name}: response fields differ from the expected contract")


def main() -> int:
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        for probe in PROBES:
            verify_probe(opener, probe)
    except ProbeError as error:
        print(f"Production public Mail probe failed: {error}", file=sys.stderr)
        return 1
    print("Production public Mail protocol verified: HTTP 200 health, 426 obsolete protocol, 401 anonymous access")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
