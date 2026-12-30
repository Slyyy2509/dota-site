import os
import sys

import requests

DEFAULT_API_URL = "http://127.0.0.1:8000"


class CliError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.message = message
        self.code = code


def api_request(base_url, method, path, payload=None, http=None):
    url = base_url.rstrip("/") + path
    requester = http or requests
    try:
        resp = requester.request(method, url, json=payload, timeout=10)
    except requests.RequestException as exc:
        raise CliError(
            f"Cannot reach backend at {base_url}. Start it with: python -m backend.app"
        ) from exc
    try:
        data = resp.json() if resp.content else {}
    except ValueError:
        data = {}
    if resp.status_code >= 400:
        message = data.get("error") if isinstance(data, dict) else None
        raise CliError(message or f"Backend error: HTTP {resp.status_code}", data.get("code") if isinstance(data, dict) else None)
    return data


def main():
    base_url = os.environ.get("DOTA_API_URL", DEFAULT_API_URL)
    http = requests.Session()
    print("Dota 2 Steam profile verification")
    print()
    link = input("Steam profile link: ").strip()
    if not link:
        print("No link provided.")
        return 1

    try:
        started = api_request(
            base_url, "POST", "/api/verify/start", {"link": link}, http=http
        )
    except CliError as exc:
        print(f"Error: {exc.message}")
        return 1

    print(f"SteamID64:        {started['steam_id']}")
    print(f"Confirmation code: {started['code']}")
    print()
    print("Paste this code anywhere in your Steam profile description (Summary).")
    print(f"The code is valid until {started['expires_at']} UTC.")
    print()

    while True:
        answer = input("Enter 1 to confirm you pasted the code, 0 to cancel: ").strip()
        if answer == "0":
            print("Cancelled.")
            return 0
        if answer == "1":
            break
        print("Please enter 1 or 0.")

    while True:
        try:
            profile = api_request(
                base_url,
                "POST",
                "/api/verify/confirm",
                {"code": started["code"]},
                http=http,
            )
            break
        except CliError as exc:
            print(f"Verification failed: {exc.message}")
            if exc.code not in ("CODE_NOT_IN_PROFILE", "PROFILE_PRIVATE"):
                return 1
            retry = input("Fix the profile on Steam (it must be public and contain the code), press 1 to check again, 0 to exit: ").strip()
            if retry != "1":
                return 1

    print()
    print("Profile verified.")
    print(f"  Nickname:    {profile['name']}")
    print(f"  Steam ID:    {profile['steam_id']}")
    print(f"  Dota rank:   {profile['rank_label']}")
    print(f"  Politeness:  {profile['politeness_rating']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
