const select = (selector) => document.querySelector(selector);
const csrf = select('meta[name="watch-token"]').content;
const target = select("#target-form");
const watchButton = select("#watch-button");
const currency = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const countFormat = new Intl.NumberFormat("en-US");
const browseBudget = Number(target.dataset.browseBudget);
let previewCurrent = false;
let targetRevision = 0;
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
    button.disabled = button === watchButton && !previewCurrent;
  }
}

function listingTitle(item) {
  if (!item.url) return node("span", item.title);
  const link = node("a", item.title);
  link.href = item.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function pill(decision) {
  const style = { "Match": "match", "Needs review": "review", "Filtered out": "filtered" };
  return node("span", decision, `pill ${style[decision] || ""}`);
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

function renderPreview(items) {
  const result = select("#preview-results");
  result.replaceChildren();
  if (!items.length) result.append(node("p", "eBay returned no listings for this target."));
  for (const item of items) {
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
    card.append(title, pill(item.decision));
    const cost = item.total !== null ? `${currency.format(item.total)} shipped` : "Shipped total unknown";
    card.append(node("p", cost, "small"), node("p", item.reasons.join(" "), "small"));
    result.append(card);
  }
  select("#preview").hidden = false;
}

function renderStatus(status) {
  const signature = JSON.stringify(status);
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
    const stage = watch.active ? `Next check around ${next}` : "Stopped";
    title.append(node("strong", watch.target.keywords || "Reference photo"),
      node("small", watch.active && watch.error ? `${watch.error} ${stage}.` : stage));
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
      controls.append(interval, stop);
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
    const decision = node("td");
    decision.append(pill(item.decision), node("small", item.reasons.join(" ")));
    const alert = item.decision !== "Match" ? "No alert" : shown ? "Shown" : sent ? "Sent"
      : push_status === "Sending" ? "Sending…" : push_status?.startsWith("Already") ? "Already sent" : "Not delivered";
    row.append(listing, decision, timeCell(detected), node("td", alert));
    table.append(row);
  }
}

async function refresh() {
  renderStatus(await api("/api/status"));
}

target.addEventListener("input", (event) => {
  updateIntervalEstimate();
  if (event.target.name === "poll_seconds") return;
  targetRevision++;
  previewCurrent = false;
  watchButton.disabled = true;
  select("#preview").hidden = true;
});

target.elements.image.addEventListener("change", () => {
  select("#file-name").textContent = target.elements.image.files[0]?.name || "No photo selected";
  updateIntervalEstimate();
});

target.elements.poll_seconds.addEventListener("change", updateIntervalEstimate);

target.addEventListener("submit", (event) => {
  event.preventDefault();
  const formData = new FormData(target);
  const revision = targetRevision;
  run(select("#preview-button"), async () => {
    say("Searching live eBay listings…");
    const result = await api("/api/preview", formData);
    if (revision !== targetRevision) {
      say("Target changed. Preview the current criteria to start a watch.");
      return;
    }
    renderPreview(result.items);
    const suggestion = select("#search-suggestion");
    suggestion.replaceChildren();
    suggestion.hidden = !result.suggested_keywords;
    if (result.suggested_keywords) {
      const useSuggestion = node("button", `Use “${result.suggested_keywords}”`);
      useSuggestion.type = "button";
      useSuggestion.addEventListener("click", () => {
        target.elements.keywords.value = result.suggested_keywords;
        target.elements.keywords.dispatchEvent(new Event("input", { bubbles: true }));
        target.requestSubmit();
      });
      suggestion.append("eBay suggested a spelling. Use it or edit your keywords before starting a watch. ", useSuggestion);
    }
    previewCurrent = !result.suggested_keywords;
    watchButton.disabled = !previewCurrent;
    const count = result.items.length;
    say(`${count} ${count === 1 ? "listing" : "listings"} returned. Only confirmed new matches can trigger an alert.`);
  });
});

watchButton.addEventListener("click", () => {
  if (!previewCurrent || !target.reportValidity()) return;
  run(watchButton, async () => {
    say("Recording current listings as the baseline…");
    await api("/api/watch", new FormData(target));
    previewCurrent = false;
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
