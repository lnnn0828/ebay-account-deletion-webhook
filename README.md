# eBay Marketplace Account Deletion Webhook

This Python service implements eBay's Production account deletion callback. The class project currently has no real user records. The in-memory record store starts empty on deployment. Local tests supply mock records and generate their own EC signing key. Connect the deletion handler to every relevant persistent data store before collecting real user data.

## Local tests on Windows

In a PowerShell terminal at the project root, run these commands. The tests use mocked eBay responses and need no credentials.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest -v
```

## Deployment settings

Use a stable public HTTPS web service. For Render, select the Python runtime and configure the following values.

| Setting | Value |
| --- | --- |
| Build command | `pip install -r requirements.txt` |
| Start command | `gunicorn --bind 0.0.0.0:$PORT 'app:create_app()'` |
| Health check path | `/health` |

Configure these values in the hosting dashboard's environment settings. Keep credentials and the verification token out of source control and chat.

| Environment variable | Value |
| --- | --- |
| `EBAY_ENDPOINT_URL` | Exact public URL ending in `/ebay/account-deletion`, with no trailing slash or query string. On Render this defaults to the service's `onrender.com` URL plus the callback path. |
| `EBAY_VERIFICATION_TOKEN` | Random 32–80 character token using letters, digits, underscores, and hyphens |
| `EBAY_CLIENT_ID` | Production App ID |
| `EBAY_CLIENT_SECRET` | Production Cert ID |

Generate a 64-character verification token and copy it directly to your Windows clipboard from the VS Code PowerShell terminal with this command. Save it in your password manager for entry in both dashboards.

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))" | Set-Clipboard
```

If eBay hides the Production credentials while the keyset is disabled, initially deploy with the verification token and callback URL only. GET `/health` should return HTTP 200. In the eBay Developer portal, open the Production keyset's **Notifications** page. Enter the monitored email for delivery failures, the exact HTTPS callback URL, and the same verification token configured at the host. Save to complete the GET challenge. Once the keyset is active, add the Production credentials in the hosting dashboard and redeploy before selecting **Send Test Notification**. Check the host logs for `Verified account deletion notification processed.` The webhook responds with HTTP 204 after processing. Signature failures return HTTP 412. Missing credentials and temporary eBay key-service failures return HTTP 503 when a notification requires a key lookup.

## Read-only Browse check

After eBay activates the Production keyset, run this in the VS Code PowerShell terminal. Enter credentials in the local prompts. The command requests one page of up to five live results in the US marketplace and prints only the status and listing titles on success.

```powershell
.\.venv\Scripts\python.exe browse_check.py
```

Confirm both webhook delivery and Browse access independently. eBay may apply separate Production access requirements to Buy APIs.

## References

- [eBay Marketplace User Account Deletion](https://developer.ebay.com/develop/guides/buy/marketplace-user-account-deletion)
- [eBay Notification API](https://developer.ebay.com/develop/api/sell/notification_api)
- [eBay Notification Topics](https://developer.ebay.com/develop/api/buy/notification_events)
- [eBay Browse search](https://developer.ebay.com/develop/api/buy/browse_api/item/search)
- [Render Flask deployment](https://render.com/docs/deploy-flask)

Drafted with AI assistance.
