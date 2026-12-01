import sys
from getpass import getpass

import requests

from app import API, application_token


def main():
    if not sys.stdin.isatty():
        print("Run this command in an interactive terminal.")
        return 1
    client_id = getpass("Production App ID (Client ID, hidden): ").strip()
    client_secret = getpass("Production Cert ID (Client Secret, hidden): ").strip()
    if not client_id or not client_secret:
        print("Both Production credentials are required.")
        return 1
    try:
        token, _ = application_token(client_id, client_secret)
    except requests.HTTPError as error:
        print(error)
        return 1
    except (requests.RequestException, ValueError, KeyError, TypeError):
        print("Could not obtain an eBay application token.")
        return 1
    try:
        response = requests.get(
            f"{API}/buy/browse/v1/item_summary/search",
            params={"q": "soccer trading cards", "limit": 5},
            headers={"Authorization": f"Bearer {token}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"},
            timeout=10,
            allow_redirects=False,
        )
        print(f"Browse search HTTP {response.status_code}")
        data = response.json()
    except (requests.RequestException, ValueError):
        print("Could not read the eBay Browse response.")
        return 1
    if response.status_code != 200:
        for error in data.get("errors", []):
            print(f"eBay error ID: {error.get('errorId', 'unknown')}")
        return 1
    results = data.get("itemSummaries", [])
    print(f"Live listing summaries returned: {len(results)}")
    for item in results:
        print(item.get("title", "Untitled listing"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
