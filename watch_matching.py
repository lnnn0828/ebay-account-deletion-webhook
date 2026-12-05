"""Candidate retrieval and conservative match decisions for the local watcher."""

import base64
import html
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from io import BytesIO
from threading import Lock
from time import monotonic
from urllib.parse import quote, urlsplit

import requests
from PIL import Image, ImageChops, ImageOps, ImageStat, UnidentifiedImageError

from app import API, application_token

EXCLUSIONS = ("empty box", "box only", "packaging only", "case only", "missing pieces",
              "incomplete set", "partial set", "figure not included", "figures not included",
              "no contents", "not a complete set", "not the complete set", "not complete")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def words(value):
    return re.findall(r"[^\W_]+", value.casefold())


def contains(text, phrase):
    tokens = " ".join(words(phrase))
    return bool(tokens) and f" {tokens} " in f" {' '.join(words(text))} "


def amount(value):
    try:
        total = Decimal(str(value))
        if total.is_finite() and 0 <= total <= 1_000_000:
            return total
    except InvalidOperation:
        pass
    return None


def jpeg_image(raw):
    with Image.open(BytesIO(raw)) as picture:
        if picture.width * picture.height > 20_000_000:
            raise ValueError("Choose an image with fewer than 20 million pixels.")
        picture = ImageOps.exif_transpose(picture).convert("RGB")
        picture.thumbnail((768, 768))
        output = BytesIO()
        picture.save(output, format="JPEG", quality=84)
        return output.getvalue()

def alternate_image_orientations(reference):
    with Image.open(BytesIO(reference)) as photo:
        for operation in (Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_270,
                          Image.Transpose.ROTATE_180, Image.Transpose.FLIP_LEFT_RIGHT):
            output = BytesIO()
            photo.transpose(operation).save(output, format="JPEG", quality=84)
            yield output.getvalue()


def safe_url(value, domain):
    parsed = urlsplit(value)
    return (
        parsed.scheme == "https" and parsed.hostname
        and (parsed.hostname == domain or parsed.hostname.endswith(f".{domain}"))
        and not parsed.username and not parsed.password
    )


def close_image(reference, url):
    if not url or not safe_url(url, "ebayimg.com"):
        return False
    try:
        with requests.get(url, timeout=5, stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                return False
            content = bytearray()
            for chunk in response.iter_content(65536):
                content.extend(chunk)
                if len(content) > 2_000_000:
                    return False
        with Image.open(BytesIO(reference)) as original, Image.open(BytesIO(content)) as listing:
            if listing.width * listing.height > 20_000_000:
                return False
            original = ImageOps.pad(original.convert("RGB"), (64, 64), color="white")
            listing = ImageOps.pad(ImageOps.exif_transpose(listing).convert("RGB"), (64, 64), color="white")
            if min(ImageStat.Stat(photo).stddev[0] for photo in (original, listing)) < 15:
                return False
            orientations = (listing, *(listing.transpose(operation) for operation in Image.Transpose))
            return any(
                sum(ImageStat.Stat(ImageChops.difference(original, orientation)).mean) / 3 <= 9
                for orientation in orientations
            )
    except (requests.RequestException, OSError, ValueError, Image.DecompressionBombError):
        return False


def plain_text(value):
    return html.unescape(re.sub(r"<[^>]+>", " ", str(value or "")))[:30_000]


def normalize(item, source):
    price = item.get("price") or {}
    options = item.get("shippingOptions") or []
    shipping = [
        amount(cost.get("value"))
        for option in options
        if (cost := option.get("shippingCost") or {}).get("currency") == "USD"
    ]
    shipping = [cost for cost in shipping if cost is not None]
    price_usd = amount(price.get("value")) if price.get("currency") == "USD" else None
    url = item.get("itemWebUrl") or ""
    image = (item.get("image") or {}).get("imageUrl") or ""
    return {
        "id": item["itemId"], "title": item.get("title") or "Untitled listing",
        "url": url if safe_url(url, "ebay.com") else "",
        "image": image if safe_url(image, "ebayimg.com") else "",
        "price": str(price_usd) if price_usd is not None else None,
        "shipping": str(min(shipping)) if shipping else None,
        "listed": item.get("itemOriginDate") or item.get("itemCreationDate"),
        "source": source, "description": plain_text(item.get("shortDescription")),
        "details_checked": False,
    }


def assess(target, item, *, image_match=False):
    title = item["title"]
    text = f'{title} {item.get("description", "")}'
    keyword_tokens = set(words(target["keywords"]))
    baseline = bool(keyword_tokens) and keyword_tokens.issubset(words(title))
    price, shipping = amount(item["price"]), amount(item["shipping"])
    total = price + shipping if price is not None and shipping is not None else None
    budget = amount(target["budget"])
    rejected = [phrase for phrase in (*EXCLUSIONS, *target["exclude"]) if contains(text, phrase)]
    if rejected:
        return "Filtered out", [f"Excluded wording: {rejected[0]}."], total, baseline
    if (price is not None and price > budget) or (total is not None and total > budget):
        return "Filtered out", ["Price exceeds the budget."], total, baseline
    missing = []
    if total is None:
        missing.append("The USD price or shipping cost could not be confirmed.")
    if not item["url"]:
        missing.append("A direct listing URL could not be confirmed.")
    if not (image_match or (keyword_tokens and keyword_tokens.issubset(words(text)))):
        missing.append("The listing text or image does not confirm the target.")
    if target.get("has_image") and not image_match:
        missing.append("The listing photo could not be confirmed against the reference.")
    for field in ("version", "completeness"):
        phrase = target[field]
        denied = any(contains(text, f"{prefix} {phrase}") for prefix in ("not", "not a", "not the", "no"))
        if phrase and (denied or not contains(text, phrase)):
            missing.append(f"{field.capitalize()} not confirmed: {phrase}.")
    if not item.get("details_checked"):
        missing.append("Full listing details have not been checked.")
    if missing:
        return "Needs review", missing, total, baseline
    evidence = "Reference photo matches closely." if image_match else "Target keywords match the listing text."
    return "Match", [evidence, "Price plus shipping is within budget."], total, baseline


class BrowseError(RuntimeError):
    pass


class BrowsePaused(BrowseError):
    def __init__(self, retry_at):
        super().__init__("eBay checks are temporarily paused. They will resume automatically.")
        self.retry_at = retry_at


class Browse:
    def __init__(self, call_budget=None):
        self.credentials = None
        self.token = None
        self.token_until = 0
        self.lock = Lock()
        self.call_budget = call_budget

    def connect(self, app_id, secret):
        with self.lock:
            try:
                token, expires = application_token(app_id, secret)
            except (requests.RequestException, ValueError, TypeError, KeyError) as error:
                status = error.args[0] if isinstance(error, requests.HTTPError) else ""
                raise BrowseError(status or "Could not connect to eBay OAuth.") from None
            self.credentials = (app_id, secret)
            self.token, self.token_until = token, monotonic() + max(0, expires - 60)

    def call(self, method, path, target, **options):
        with self.lock:
            credentials = self.credentials
            expired = monotonic() >= self.token_until
        if credentials is None:
            raise BrowseError("eBay search is currently unavailable.")
        if expired:
            self.connect(*credentials)
        context = quote(f'country=US,zip={target["zip"]}', safe="")
        if self.call_budget:
            self.call_budget.reserve()
        try:
            response = requests.request(
                method, f"{API}/buy/browse/v1/{path}",
                headers={"Authorization": f"Bearer {self.token}",
                         "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
                         "X-EBAY-C-ENDUSERCTX": f"contextualLocation={context}"},
                timeout=12, allow_redirects=False, **options,
            )
            if response.status_code != 200:
                if response.status_code == 429:
                    retry_after = response.headers.get("Retry-After", "")
                    seconds = int(retry_after) if retry_after.isascii() and retry_after.isdigit() and len(retry_after) <= 9 else 3600
                    retry_at = datetime.now(timezone.utc) + timedelta(seconds=max(60, seconds))
                    if self.call_budget:
                        self.call_budget.pause(retry_at)
                    raise BrowsePaused(retry_at)
                if response.status_code == 401:
                    with self.lock:
                        self.token_until = 0
                raise BrowseError("eBay could not complete this search. Please try again later.")
            return response.json()
        except (requests.RequestException, ValueError):
            raise BrowseError("Could not read the eBay Browse response.") from None

    def search(self, target, image, count=50, *, preview_metadata=None, visual_preview=False):
        query = {"limit": count, "sort": "newlyListed",
                 "filter": f'deliveryCountry:US,deliveryPostalCode:{target["zip"]}'}
        results = {}
        if target["keywords"]:
            data = self.call("GET", "item_summary/search", target, params={
                **query, "q": target["keywords"], "filter": f'{query["filter"]},searchInDescription:true',
                **({"auto_correct": "KEYWORD"} if preview_metadata is not None else {}),
            })
            if preview_metadata is not None:
                correction = (data.get("autoCorrections") or {}).get("q")
                if isinstance(correction, str) and correction.strip().casefold() != target["keywords"].casefold():
                    preview_metadata["suggested_keywords"] = correction.strip()
            results.update((item["itemId"], normalize(item, "Title and description search"))
                           for item in data.get("itemSummaries", []))
        if image:
            image_query = {key: value for key, value in query.items() if key != "sort"} if visual_preview else query
            data = self.call("POST", "item_summary/search_by_image", target, params=image_query,
                             json={"image": base64.b64encode(image).decode("ascii")})
            visual_results = {}
            for item in data.get("itemSummaries", []):
                if item["itemId"] in results:
                    results[item["itemId"]]["source"] = "Text and image search"
                else:
                    results[item["itemId"]] = normalize(item, "Image search")
                visual_results[item["itemId"]] = results[item["itemId"]]
            if visual_preview:
                return list((visual_results | results).values())
        return list(results.values())

    def enrich(self, target, summary):
        path = f'item/{quote(summary["id"], safe="")}'
        data = self.call("GET", path, target)
        detail = normalize(data, summary["source"])
        aspects = " ".join(
            f'{aspect.get("name", "")} {aspect.get("value", "")}'
            for aspect in (data.get("localizedAspects") or [])
        )
        return {**summary, **{k: v for k, v in detail.items() if v is not None and v != ""},
                "description": " ".join((summary["description"], plain_text(data.get("description")), aspects)),
                "details_checked": True}


def published_after(value, started):
    try:
        return datetime.fromisoformat(value) > datetime.fromisoformat(started)
    except (TypeError, ValueError):
        return None


def demo_target():
    return {"keywords": "Haikyu Oikawa badge", "budget": "35", "version": "Concert Glitter",
            "completeness": "complete set", "exclude": ["empty box"], "zip": "", "has_image": False}


def demo_items():
    base = {"price": "25", "shipping": "5", "image": "", "source": "Simulated listing",
            "details_checked": True, "url": "/demo/listing", "truth": "Match"}
    return [
        {**base, "id": "demo-existing", "title": "Haikyu Oikawa Concert Glitter badge complete set",
         "description": "An existing listing.", "truth": "Existing"},
        {**base, "id": "demo-right", "title": "Haikyu anime merch",
         "description": "Haikyu Tooru Oikawa badge. Concert Glitter. Complete set."},
        {**base, "id": "demo-box", "title": "Haikyu Oikawa Concert Glitter badge complete set",
         "description": "Empty box only. The badges are not included.", "truth": "Reject"},
        {**base, "id": "demo-review", "title": "Haikyu Oikawa badge complete set",
         "description": "The badge series is unreadable.", "shipping": None, "truth": "Review"},
    ]
