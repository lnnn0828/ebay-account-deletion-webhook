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

## Local listing watcher

From the VS Code PowerShell terminal, install the additional local dependencies and run the watcher.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-local.txt
.\.venv\Scripts\python.exe watch_local.py
```

Open [Listing Watch](http://127.0.0.1:8765/) in Edge or Chrome. Select **Enable desktop notifications** and allow the browser prompt. Keep the Python process, browser, computer, and internet connection running. Windows notification settings and Do Not Disturb determine whether a received notification appears as a banner. There is no paid hosting or external AI dependency.

For a live watch, open **Connect Production credentials** and enter the eBay Production App ID and Cert ID in the local form. Credentials stay in server memory and must be entered again after a restart. Add a US shipping ZIP code, a shipped budget, keywords or a reference photo, and any exact version, completeness, or exclusion phrases. Select **Preview matches** before **Watch this item**. Image searches send the resized reference photo to eBay. Watches and upload data live in the ignored `.watch-local/` folder. Stop watches from **Watch activity**.

The watcher saves a baseline and polls eBay about every two minutes, checking up to 50 results per search path and inspecting details for up to three eligible new listings per watch per poll. It supports two live watches and one demo at a time. It uses eBay title and description search, eBay image search, a conservative local photo comparison, and explicit text and budget rules. Version and completeness phrases must appear as supporting listing text when specified. Image-only candidates with ambiguous photos go to **Needs review**. The shipped total excludes taxes, and photo similarity and seller descriptions are evidence rather than guarantees. A notification opens the specific eBay listing. Each live listing ID can be submitted for push once on this device. Failed deliveries appear in activity, where they are not automatically retried to avoid duplicate alerts after ambiguous push failures. **Push accepted** is the provider acceptance time. **Shown** is the time the browser confirms its notification API completed.

### Closed-tab demo and comparison

Enable desktop notifications, then select **Start close-tab demo** and close the project tab within 15 seconds. Wait about 35 seconds in total for the sequence. One desktop alert should arrive for the simulated $30 shipped Tooru Oikawa Concert Glitter badge match. Click it to open a clearly labeled sample listing. The empty box, repeated listing ID, and uncertain item should produce no alert. Reopen Listing Watch to see all decisions and timestamps. The uncertain case explains that the version and shipping could not be confirmed.

Open **Demo comparison** for the same unique new listings and their predefined labels. The simple baseline checks whether all target keywords occur in the title. A miss is an expected match the method did not flag. A false alert is a flagged item that should have been rejected or reviewed. The existing listing and the duplicate delivery are excluded from the accuracy denominator. They are tested separately as suppression cases. This is a controlled comparison with a title-keyword baseline. To evaluate live results, manually label the same pool of unique candidate listings as match, reject, or review, then apply those same counting rules. Include examples retrieved by either search so missed candidates are visible in the evaluation. Report listed-to-detected and detected-to-push-accepted times separately using **Watch activity**.

This local prototype runs separately from the deployed account deletion service. Before offering it to other users or storing account-linked eBay data, connect that service to the applicable persistent data and apply the project's eBay data retention and deletion obligations.

## References

- [eBay Marketplace User Account Deletion](https://developer.ebay.com/develop/guides/buy/marketplace-user-account-deletion)
- [eBay Notification API](https://developer.ebay.com/develop/api/sell/notification_api)
- [eBay Notification Topics](https://developer.ebay.com/develop/api/buy/notification_events)
- [eBay Browse search](https://developer.ebay.com/develop/api/buy/browse_api/item/search)
- [Render Flask deployment](https://render.com/docs/deploy-flask)

Drafted with AI assistance.
