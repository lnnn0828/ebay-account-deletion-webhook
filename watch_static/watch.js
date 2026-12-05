const select = (selector) => document.querySelector(selector);
const csrf = select('meta[name="watch-token"]').content;
const target = select("#target-form");
const watchButton = select("#watch-button");
const currency = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const countFormat = new Intl.NumberFormat("en-US");
const browseBudget = Number(target.dataset.browseBudget);
let stateSignature = "";

function intervalEstimate(seconds, keywords, hasImage) {
  const checks = Math.floor(86400 / seconds);
  const usesKeywords = /[\p{L}\p{N}]/u.test(keywords);
  const searchRequests = checks * (usesKeywords && hasImage ? 2 : 1);
  const estimate = `About ${countFormat.format(checks)} checks and ${countFormat.format(searchRequests)} search requests per day if this watch runs all day.`;
  const quota = searchRequests >= browseBudget ? " Searches alone could reach the app's limit." : "";
  return estimate + quota;
}

function updateIntervalEstimate() {
  select("#interval-estimate").textContent = intervalEstimate(
    Number(target.elements.poll_seconds.value), target.elements.keywords.value,
    Boolean(target.elements.image.files.length),
  );
}

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function say(text, error = false) {
  const message = select("#message");
  message.textContent = text;
  message.classList.toggle("error", error);
}

async function api(path, data) {
  const options = data === undefined ? {} : {
    method: "POST",
    headers: { "X-Watch-Token": csrf },
    body: data,
  };
  if (data !== undefined && !(data instanceof FormData)) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const body = response.headers.get("Content-Type")?.includes("application/json")
    ? await response.json() : {};
  if (!response.ok) throw new Error(body.error || `Request failed (HTTP ${response.status}).`);
  return body;
}

async function run(button, action) {
  button.disabled = true;
  try {
    await action();
  } catch (error) {
    say(error.message, true);
  } finally {
    button.disabled = false;
  }
}

function listingTitle(item, label = item.title) {
  if (!item.url) return node("span", label);
  const link = node("a", label);
  link.href = item.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function pill(decision) {
  const style = { "Match": "match", "Needs review": "review", "Filtered out": "filtered" };
  return node("span", decision, `pill ${style[decision] || ""}`);
}

function previewCard(item) {
  const card = node("article", undefined, "result");
  if (item.image) {
    const image = node("img");
    image.src = item.image;
    image.alt = "";
    image.loading = "lazy";
    card.append(image);
  }
  const title = node("h3");
  title.append(listingTitle(item));
  const cost = item.total === null ? "Shipped total unknown" : `${currency.format(item.total)} shipped`;
  card.append(title, pill(item.decision), node("p", cost, "small"),
    node("p", item.reasons.join(" "), "small"));
  return card;
}

function renderPreview(items, summary, byPhoto = false) {
  const primary = (item) => byPhoto ? item.source !== "Title and description search" : item.decision === "Match";
  const matches = items.filter(primary);
  const others = items.filter((item) => !primary(item));
  select("#preview-heading").textContent = byPhoto ? "Visually similar listings" : "Current listings preview";
  select("#preview-summary").textContent = summary;
  select("#preview-results").replaceChildren(...matches.map(previewCard));
  const details = select("#preview-other");
  details.open = false;
  details.hidden = !others.length;
  select("#preview-other-summary").textContent = `${byPhoto ? "Keyword-only results" : "Other results"} (${others.length})`;
  select("#preview-other-results").replaceChildren(...others.map(previewCard));
}

function timeCell(value) {
  const cell = node("td");
  if (!value) {
    cell.textContent = "—";
  } else {
    const time = node("time", new Date(value).toLocaleTimeString());
    time.dateTime = value;
    time.title = new Date(value).toLocaleString();
    cell.append(time);
  }
  return cell;
}

function renderFastChecks(checks, current) {
  const table = select("#fast-check-results");
  select("#fast-check-table").hidden = !checks.length;
  select("#fast-check-empty").hidden = Boolean(checks.length);
  table.replaceChildren();
  for (const check of checks) {
    const row = node("tr");
    const { keywords, budget, zip, version, completeness, exclude, has_image } = check.criteria;
    const criteria = node("td", keywords || "Reference photo");
    const details = [`Up to ${currency.format(budget)} shipped`, `ZIP ${zip}`];
    if (keywords && has_image) details.push("Reference photo");
    if (version) details.push(`Version: ${version}`);
    if (completeness) details.push(`Must include: ${completeness}`);
    if (exclude?.length) details.push(`Exclude: ${exclude.join(", ")}`);
    criteria.append(node("small", details.join(" · ")));
    const started = new Date(check.started_at);
    const time = node("time", started.toLocaleString());
    time.dateTime = check.started_at;
    const date = node("td");
    date.append(time);
    const end = Date.parse(check.stopped_at || check.planned_end_at);
    const running = !check.stopped_at && current < end;
    const elapsed = Math.max(0, Math.floor((Math.min(current, end) - started) / 1000));
    const duration = `${Math.floor(elapsed / 60)}m ${String(elapsed % 60).padStart(2, "0")}s`;
    row.append(criteria, date, node("td", duration), node("td", `Every ${check.interval_seconds} seconds`),
      node("td", running ? "Running" : check.stopped_at ? "Stopped early" : "Ended"));
    table.append(row);
  }
}

function renderStatus(status) {
  const current = Date.now();
  renderFastChecks(status.fast_checks || [], current);
  const fastWatch = status.watches.find((watch) => watch.active && Date.parse(watch.target.fast_until) > current);
  const signature = JSON.stringify([status, fastWatch?.id]);
  if (signature === stateSignature) return;
  stateSignature = signature;
  select("#push").textContent = status.subscribed && window.Notification?.permission === "granted"
    ? "Desktop notifications enabled" : "Enable desktop notifications";
  const active = status.watches.filter((watch) => watch.active).length;
  select("#watch-count").textContent = `${active} active`;
  const watches = select("#watches");
  watches.replaceChildren();
  if (!status.watches.length) watches.append(node("p", "No watches yet."));
  for (const watch of status.watches) {
    const row = node("div", undefined, "watch-row");
    const title = node("div", undefined, "meta");
    const next = new Date(watch.next_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" });
    const fastEnd = fastWatch?.id === watch.id
      ? new Date(watch.target.fast_until).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" })
      : "";
    const stage = watch.active ? `Next check around ${next}${fastEnd ? ` · Fast check until ${fastEnd}` : ""}` : "Stopped";
    title.append(node("strong", watch.target.keywords || "Reference photo"),
      node("small", watch.active && watch.error ? `${watch.error} ${stage}.` : stage));
    if (watch.searched_at) {
      const checkedAt = new Date(watch.searched_at).toLocaleString();
      title.append(node("small", `Last eBay search: ${checkedAt} · ${watch.candidates} candidates`));
    }
    row.append(title);
    if (watch.active) {
      const interval = target.elements.poll_seconds.cloneNode(true);
      const saved = String(watch.target.poll_seconds ?? 120);
      interval.value = saved;
      interval.setAttribute("aria-label", `Check interval for ${watch.target.keywords || "reference photo"}`);
      const estimate = node("small", intervalEstimate(Number(saved), watch.target.keywords, watch.target.has_image));
      estimate.id = `watch-estimate-${watch.id}`;
      interval.setAttribute("aria-describedby", estimate.id);
      interval.addEventListener("change", async () => {
        interval.disabled = true;
        try {
          await api(`/api/watch/${watch.id}/interval`, { poll_seconds: Number(interval.value) });
          say("Check interval updated.");
          await refresh();
        } catch (error) {
          interval.value = saved;
          say(error.message, true);
        } finally {
          interval.disabled = false;
        }
      });
      const stop = node("button", "Stop", "outline");
      stop.addEventListener("click", () => run(stop, async () => {
        await api(`/api/watch/${watch.id}/stop`, {});
        await refresh();
      }));
      const controls = node("div", undefined, "watch-controls");
      controls.append(interval);
      if (watch.mode === "Live") {
        const fast = node("button", fastEnd ? "Fast check in progress" : "Fast check (5 min)", "outline");
        fast.disabled = Boolean(fastWatch);
        fast.addEventListener("click", async () => {
          fast.textContent = "Starting fast check…";
          await run(fast, async () => {
            await api(`/api/watch/${watch.id}/fast-check`, {});
            say("Fast check started. The regular interval resumes automatically.");
            await refresh();
          });
          if (fast.isConnected) fast.textContent = "Fast check (5 min)";
        });
        controls.append(fast);
      }
      controls.append(stop);
      row.append(controls, estimate);
    }
    watches.append(row);
  }
  const table = select("#activity-results");
  table.replaceChildren();
  select("#activity-table").hidden = !status.results.length;
  select("#activity-empty").hidden = Boolean(status.results.length);
  for (const { item, detected, sent, shown, push_status } of status.results) {
    const row = node("tr");
    const listing = node("td");
    listing.append(listingTitle(item));
    if (item.total !== null) listing.append(node("small", `${currency.format(item.total)} shipped`));
    if (item.decision === "Match" && item.url) {
      const link = node("small");
      link.append(listingTitle(item, "Open on eBay"));
      listing.append(link);
    }
    const decision = node("td");
    decision.append(pill(item.decision), node("small", item.reasons.join(" ")));
    const alert = item.decision !== "Match" ? "No alert" : shown ? "Shown" : sent ? "Sent"
      : push_status === "Sending" ? "Sending…" : push_status?.startsWith("Already") ? "Already sent" : "Not delivered";
    row.append(listing, decision, timeCell(item.listed), timeCell(detected), node("td", alert));
    table.append(row);
  }
}

async function refresh() {
  renderStatus(await api("/api/status"));
}

const suggestion = select("#search-suggestion");
let previewRevision = 0;
target.addEventListener("input", (event) => {
  updateIntervalEstimate();
  suggestion.hidden = true;
  if (event.target.name !== "poll_seconds") {
    previewRevision++;
    renderPreview([], "Select Preview current listings to check these criteria.");
  }
});

let thumbnailUrl;
target.elements.image.addEventListener("change", () => {
  const photo = target.elements.image.files[0];
  select("#file-name").textContent = photo?.name || "No photo selected";
  select("#preview-button").textContent = photo ? "Find similar on eBay" : "Preview current listings";
  const thumbnail = select("#reference-thumbnail");
  if (thumbnailUrl) URL.revokeObjectURL(thumbnailUrl);
  thumbnail.removeAttribute("src");
  thumbnailUrl = photo ? URL.createObjectURL(photo) : undefined;
  if (thumbnailUrl) thumbnail.src = thumbnailUrl;
  thumbnail.hidden = !photo;
  updateIntervalEstimate();
});

target.elements.poll_seconds.addEventListener("change", updateIntervalEstimate);

select("#preview-button").addEventListener("click", (event) => {
  if (!target.reportValidity()) return;
  const formData = new FormData(target);
  const byPhoto = Boolean(target.elements.image.files.length);
  const revision = previewRevision;
  run(event.currentTarget, async () => {
    renderPreview([], byPhoto ? "Looking for visually similar products on eBay." : "Checking current eBay listings.", byPhoto);
    try {
      const result = await api("/api/preview", formData);
      if (revision !== previewRevision) return;
      const count = result.items.filter((item) => item.decision === "Match").length;
      const query = result.suggested_keywords ? ` eBay searched for “${result.suggested_keywords}”.` : "";
      const visualCount = result.items.filter((item) => item.source !== "Title and description search").length;
      const summary = byPhoto
        ? visualCount ? `${visualCount} visually similar listings. Check the product details, price, and shipping before buying.`
          : "eBay returned no visual matches. Try a clear photo with the product filling the frame."
        : `${count} matches in ${result.items.length} current listings checked.${query}`;
      renderPreview(result.items, summary, byPhoto);
      if (byPhoto) select("#current-listings").scrollIntoView({ block: "start" });
    } catch (error) {
      if (revision === previewRevision) renderPreview([], error.message, byPhoto);
    }
  });
});

target.addEventListener("submit", (event) => {
  event.preventDefault();
  if (watchButton.disabled) return;
  const formData = new FormData(target);
  formData.set("check_spelling", "1");
  suggestion.hidden = true;
  run(watchButton, async () => {
    say("Checking current listings before starting your watch.");
    const result = await api("/api/watch", formData);
    if (result.suggested_keywords) {
      if (target.elements.keywords.value.trim() !== formData.get("keywords").trim()) {
        say("Keywords changed. Start tracking with the current keywords.");
        return;
      }
      const useSuggestion = node("button", "Use " + result.suggested_keywords);
      useSuggestion.type = "button";
      useSuggestion.addEventListener("click", () => {
        target.elements.keywords.value = result.suggested_keywords;
        target.elements.keywords.dispatchEvent(new Event("input", { bubbles: true }));
        target.requestSubmit();
      });
      suggestion.replaceChildren("eBay suggested a spelling. ", useSuggestion);
      suggestion.hidden = false;
      say("Choose the suggested keywords or edit your search to continue.");
      return;
    }
    say("Watch started. You can close this tab now.");
    await refresh();
  });
});

select("#push").addEventListener("click", (event) => run(event.currentTarget, async () => {
  if (!("serviceWorker" in navigator && "PushManager" in window && "Notification" in window)) {
    throw new Error("This browser does not support Web Push. Try Edge or Chrome.");
  }
  const permission = await Notification.requestPermission();
  if (permission !== "granted") throw new Error("Allow notifications for this site in your browser settings.");
  await navigator.serviceWorker.register("/service-worker.js");
  const registration = await navigator.serviceWorker.ready;
  const { key } = await api("/api/push-key");
  const decoded = Uint8Array.from(atob(key.replaceAll("-", "+").replaceAll("_", "/")), (byte) => byte.charCodeAt(0));
  let subscription = await registration.pushManager.getSubscription();
  const existingKey = subscription?.options.applicationServerKey;
  if (existingKey && !new Uint8Array(existingKey).every((byte, index) => byte === decoded[index])) {
    await subscription.unsubscribe();
    subscription = null;
  }
  if (!subscription) {
    try {
      subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: decoded });
    } catch (error) {
      if (error.name === "AbortError" || error.message.includes("push service")) {
        throw new Error("Desktop notifications are unavailable here. Open Listing Watch in Edge or Chrome to enable them.");
      }
      throw error;
    }
  }
  await api("/api/subscribe", subscription.toJSON());
  say("Desktop notifications enabled. Keep the browser and this local server running.");
  await refresh();
}));

updateIntervalEstimate();
refresh().catch((error) => say(error.message, true));
window.setInterval(() => refresh().catch(() => {}), 2500);
