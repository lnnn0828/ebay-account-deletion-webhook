# eBay Marketplace Account Deletion Webhook

[Open Listing Watch](https://listing-watch.onrender.com/) to track live eBay listings without signing in or entering credentials. Bookmark this address or share it with your teammates. The site runs on Render and is accessible when the project owner's computer is off.

The [free Render service](https://render.com/docs/free#spinning-down-on-idle) sleeps after 15 minutes without incoming traffic. Opening the same link wakes it, which can take about a minute. Background listing checks pause while the service sleeps. Availability is subject to [Render's usage limits](https://render.com/docs/free#monthly-usage-limits).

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

## Local listing watcher

The shared HTTPS preview runs in a browser on macOS and Windows. Visitors do not install Python or enter eBay credentials. To work on the source, clone the repository, open the cloned folder in VS Code, and use the setup for your operating system below.

### Windows setup

With Python 3.13 installed, run these commands in the VS Code PowerShell terminal.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-local.txt
.\.venv\Scripts\python.exe watch_local.py --connect
```

### macOS setup

With Python 3.13 installed, run these commands in the VS Code Terminal using zsh or bash.

```bash
python3.13 -m venv .venv
./.venv/bin/python -m pip install -r requirements-local.txt
./.venv/bin/python watch_local.py --connect
```

Run the last command without `--connect` to preview interface changes without eBay credentials. Live search requires the server to be connected. If the page shows **eBay search is currently unavailable**, stop the local server with Control+C and start it with `--connect` and valid credentials. Teammates who only want to try live search can use the shared HTTPS preview.

Open [Listing Watch](http://127.0.0.1:8765/) in Edge or Chrome. Select **Enable desktop notifications** and allow the browser prompt. Keep the Python process, browser, computer, and internet connection running. The browser's site permissions and the operating system's notification settings determine whether a received notification appears as a banner. There is no paid hosting or external AI dependency.

Enter the eBay Production App ID and Cert ID at the hidden terminal prompts. The server also accepts `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET` from its launch environment when started without `--connect`. Credentials stay in server memory. Add a US shipping ZIP code, a shipped budget, keywords or a reference photo, and any exact version, completeness, or exclusion phrases. Enable desktop notifications and select **Start tracking**. If eBay suggests a spelling, select the suggestion or edit your keywords. Image searches send the resized reference photo to eBay. Watches and upload data live in the ignored `.watch-local/` folder. Change the interval or stop a watch from **Your watches**.

The default check interval is two minutes. Each watch can also use 30 seconds, one minute, five minutes, or ten minutes. Changing the interval keeps the existing baseline and deduplication records. The next check is scheduled after the preceding scan completes. The local server counts Browse requests for searches and details against a rolling budget of 4,500 calls per 24 hours and pauses when eBay returns HTTP 429. Other clients using the same eBay keyset may consume additional quota. Watches and previews share this local budget.

Each check examines up to 50 results per search path and inspects details for up to three eligible new listings per watch. The local app supports two live watches at a time and uses eBay title and description search, eBay image search, a conservative local photo comparison, and explicit text and budget rules. Version and completeness phrases must appear as supporting listing text when specified. Ambiguous candidates go to **Needs review**. The shipped total excludes taxes. Desktop alerts open the corresponding eBay listing, and each live listing ID can be submitted for push once on this device. **Watch activity** shows new matches, listings that need review, and alert status.

### Closed-tab demo and comparison

The normal website shows live watches only. Developers can run `python -m unittest -v` to verify the simulated match, empty box, duplicate, and uncertain listing. For a manual closed-tab demo, run the local server with `--developer`, enable notifications in the browser, and start the simulation from a PowerShell terminal:

```powershell
$watchOrigin = 'http://127.0.0.1:8765'
$watchPage = Invoke-WebRequest -UseBasicParsing $watchOrigin
$watchToken = [regex]::Match($watchPage.Content, 'name="watch-token" content="([^"]+)"').Groups[1].Value
Invoke-RestMethod "$watchOrigin/api/demo" -Method Post -ContentType 'application/json' -Body '{}' -Headers @{'X-Watch-Token' = $watchToken}
```

Close the project tab within 15 seconds. Only the simulated matching listing should generate a desktop alert. Read `/api/status?debug=1` for the detailed timestamps and the title-keyword baseline. Compare the same unique candidate set using manually labeled matches, rejections, and uncertain cases. Count an expected match that was not flagged as a miss, and a rejection or uncertain case that was flagged as a false alert. Evaluate baseline listings and duplicate deliveries separately.

This local prototype runs separately from the deployed account deletion service. Before offering it to other users or storing account-linked eBay data, connect that service to the applicable persistent data and apply the project's eBay data retention and deletion obligations.

### Team preview

The team preview can use a temporary HTTPS tunnel on the host computer. The owner runs the Python service with `--share-host` set to the tunnel hostname and connects the tunnel to `127.0.0.1:8766`. The owner opens `http://127.0.0.1:8765/team` to create a separate access code for each teammate. Send each code privately and share the HTTPS homepage. Teammates do not need Python, GitHub, or eBay developer accounts to use the preview.

The HTTPS service requires sign-in and keeps watches and browser push subscriptions separate by access code. The host keeps eBay credentials on the server. The team shares the existing eBay request budget. Both the application and tunnel must remain running, and a new Quick Tunnel gets a new URL. If the site address changes, enable browser notifications again at the new address.

For a public preview without access codes, add `--public` to the same launch command. Visitors go directly to the search page. Watches and alerts are scoped to the visitor's browser session, so a different browser or cleared cookies will start a separate session. Public visitors also share the same eBay request budget.

### Hosted preview

Create a separate Python web service on Render for Listing Watch. Keep the eBay account deletion webhook service on its existing entry point and URL. Configure the new service with:

| Setting | Value |
| --- | --- |
| Build command | `pip install -r requirements-cloud.txt` |
| Start command | `gunicorn --workers 1 --threads 4 --bind 0.0.0.0:$PORT 'watch_cloud:create_app()'` |
| `DATABASE_URL` | A PostgreSQL connection string supplied through the hosting dashboard, with TLS enabled |
| `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET` | The project's eBay Production application credentials, entered in the hosting dashboard |

Render supplies `RENDER_EXTERNAL_HOSTNAME` automatically. The hosted app uses PostgreSQL to persist watches, alert history, browser subscriptions, session signing keys, and the shared Browse request budget across restarts. Existing local watches and browser subscriptions stay in the local installation. Visitors should enable notifications on the hosted address. Use one Gunicorn worker so the service runs one background scheduler. A free Render instance can sleep when idle. It wakes on incoming traffic, and background checks resume after startup. If the project needs checks during idle periods, use an always-on scheduler funded or provisioned separately.

### Optional eBay Watchlist connection

The hosted service can save each newly confirmed match to a buyer's eBay Watchlist after attempting to send the desktop alert. A buyer authorizes the application on eBay, and can disconnect from Listing Watch at any time. The server encrypts the refresh token and removes it on disconnect. Disconnecting leaves items already saved on eBay in place.

1. Configure the existing account deletion webhook with `WATCH_ACCOUNT_DELETION_DATABASE_URL` pointing to the Listing Watch database. Deploy the webhook and verify that a signed deletion notification clears a test account's linked data before enabling account linking.
2. In the eBay Production keyset's User Tokens settings, configure the OAuth accepted and declined URLs to end in `/ebay/watchlist/callback` on the Listing Watch HTTPS host. Copy the generated Production RuName to `EBAY_WATCHLIST_RUNAME` in the Listing Watch hosting dashboard.
3. Generate a dedicated Fernet key using `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` in a private terminal and enter it as `EBAY_WATCHLIST_ENCRYPTION_KEY` in the Listing Watch hosting dashboard. Preserve the key across restarts and deployments.
4. Configure the Listing Watch Gunicorn access log to record only the URL path, using `--access-logformat '%(m)s %(U)s %(s)s'`, so callback query parameters stay out of application access logs. Verify the platform's logs also omit these parameters. Deploy the service and authorize a test buyer account to verify the Watchlist write.

The connection controls appear when both Watchlist environment variables are present. Without them, buyers can continue to use desktop alerts.

## References

- [eBay Marketplace User Account Deletion](https://developer.ebay.com/develop/guides/buy/marketplace-user-account-deletion)
- [eBay Notification API](https://developer.ebay.com/develop/api/sell/notification_api)
- [eBay Notification Topics](https://developer.ebay.com/develop/api/buy/notification_events)
- [eBay Browse search](https://developer.ebay.com/develop/api/buy/browse_api/item/search)
- [Render Flask deployment](https://render.com/docs/deploy-flask)

Drafted with AI assistance.
