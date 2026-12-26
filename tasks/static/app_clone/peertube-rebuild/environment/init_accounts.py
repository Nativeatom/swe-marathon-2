"""Register and verify the local demo accounts against a running loopback service."""

import argparse
import http.client
import json
from pathlib import Path


def request(port: int, path: str, body: dict | None, token: str = "") -> tuple[int, dict]:
    """Call a local account endpoint without following redirects.

    Args:
        port: HTTP port of the running service on 127.0.0.1.
        path: Account endpoint relative to the service root.
        body: JSON fields for POST, or None for GET.
        token: Optional bearer token for the current session.

    Returns:
        HTTP status and decoded object, empty for a response without a body.
    """
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        connection.request("GET" if body is None else "POST", path,
                           None if body is None else json.dumps(body), headers)
        response = connection.getresponse()
        data = response.read()
        return response.status, json.loads(data) if data else {}
    finally:
        connection.close()


def provision(port: int, fixture: Path) -> None:
    """Initialize a running demo service and close each verification session.

    Args:
        port: Loopback HTTP port of the ready service.
        fixture: JSON account list with case-sensitive usernames and passwords.

    Raises:
        RuntimeError: Registration, login, identity verification or logout failed.
            Earlier registrations persist and can be verified on a retry.
    """
    accounts = json.loads(fixture.read_text())["accounts"]
    for account in accounts:
        name = account["username"]
        credentials = {"username": name, "password": account["password"]}
        status, _ = request(port, "/api/register", credentials)
        if status not in (201, 409):
            raise RuntimeError(f"{name}: registration returned HTTP {status}")
        login, session = request(port, "/api/login", credentials)
        if login != 200:
            raise RuntimeError(f"{name}: login returned HTTP {login}")
        token = session["access_token"]
        try:
            identity, user = request(port, "/api/me", None, token)
            if identity != 200 or user.get("username") != name:
                raise RuntimeError(f"{name}: identity check failed")
        finally:
            logout, _ = request(port, "/api/logout", {}, token)
            if logout != 204:
                raise RuntimeError(f"{name}: logout returned HTTP {logout}")
        print(f"{name}: {'created' if status == 201 else 'existing'}, login verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--accounts", type=Path,
                        default=Path(__file__).with_name("resources") / "test_accounts.json")
    options = parser.parse_args()
    provision(options.port, options.accounts)
