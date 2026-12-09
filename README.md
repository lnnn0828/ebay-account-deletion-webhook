# Listing Watch: Desktop Alerts for New eBay Listings

- [Try Listing Watch](https://listing-watch.onrender.com/)
- [Watch the recorded demo](https://drive.google.com/file/d/1ZaB0-1Lykmc9D27YmQiJ7-4zJRTYGvOm/view)

We got the idea while trying to buy Japanese anime merchandise on Xianyu, a Chinese secondhand marketplace. Most listings for popular items were expensive, but some sellers listed them at the original price. Finding those listings meant refreshing the page throughout the day. We built Listing Watch on eBay so buyers could specify what they wanted and get a desktop alert when a matching eBay listing appeared. Xianyu inspired the project. The prototype monitors eBay.

## What we tested

In our recorded test, we posted an item called **CPSC test** on eBay from a phone while Listing Watch was already tracking on a computer. The recording shows a notification in the bottom-right corner of the desktop. In this test, the prototype detected a newly posted listing that matched the watch and delivered an alert outside the webpage. [Watch the recorded test](https://drive.google.com/file/d/1ZaB0-1Lykmc9D27YmQiJ7-4zJRTYGvOm/view).

## Try a watch

1. Under **New watch**, enter keywords or upload a reference photo. You can also use both. Enter a US shipping ZIP code and a budget in USD that includes shipping.
2. Select **Preview current listings**, or **Find similar on eBay** if you uploaded a photo. Look through the results to see whether they include the item you want. Adjust your keywords, photo, budget, or optional filters and preview again. You can require an exact version or completeness phrase and exclude terms such as “empty box.” A preview runs a one-time search and sends no alerts.
3. Under **Check for new listings**, choose 30 seconds, 1 minute, 2 minutes (the default), 5 minutes, or 10 minutes.
4. Select **Enable desktop notifications**, allow the browser prompt, then select **Start tracking**. Use **Your watches** to change the interval or stop an active search. The optional **eBay Watchlist** connection saves confirmed matches to your eBay account after the app attempts the alert. Desktop tracking works without connecting your eBay account.

The hosted preview offers **Fast check (5 min)** on active watches. It targets a check every five seconds within a five-minute window, then returns to the regular interval. Scan duration, scheduler timing, and the shared eBay request limit can delay checks.

## How matching works

The eBay Browse API supplies candidates through title and description search, image search, or both. For a watch with a reference photo, Listing Watch also compares the listing image with the reference locally in the app. eBay’s visual search can surface similar items in the preview even when the app cannot confirm a close photo match for an alert.

The app checks listing details against explicit rules for the budget, required version and completeness, and excluded phrases. The budget includes shipping and excludes taxes. The app skips listings it found when the watch started and sends alerts for newly listed, confirmed matches. Uncertain candidates can appear under **Needs review** without triggering an alert.

A one-time search shows what eBay returns at that moment. A watch keeps checking for new listings, so a buyer can hear about a match without repeatedly refreshing the results. Detection depends on when eBay includes the listing in its search results and on the next successful check. Desktop banners depend on browser permissions and operating-system notification settings. If the free Render service sleeps, background checks pause until the service wakes. [Render’s free service documentation](https://render.com/docs/free#spinning-down-on-idle).

## Discussion

The recorded test showed that a newly posted match could trigger a desktop alert. In later use with real collectibles, some alerts were for items the buyer would have skipped. A useful next test would compare alerts against a set of real listings labeled by buyers, so we can measure both unwanted alerts and missed matches after changes to the matching rules.

## Reproduce the project

The local automated suite passed all 22 tests on December 9, 2026. The tests use mock eBay responses and cover baseline and duplicate handling, matching and review cases, browser-session isolation, and the supporting account-deletion webhook. The recorded test above demonstrates desktop delivery with a live listing.

See the [technical guide](TECHNICAL_GUIDE.md) for Windows and macOS setup, test commands, hosted configuration, and the supporting account-deletion webhook.

Drafted with AI assistance.
