const select = (selector) => document.querySelector(selector);
const csrf = select('meta[name="watch-token"]').content;
const target = select("#target-form");
const watchButton = select("#watch-button");
const currency = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
let previewCurrent = false;
let targetRevision = 0;
let stateSignature = "";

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
    let cost = item.total !== null ? `${currency.format(item.total)} shipped` : "Shipped total unknown";
    card.append(node("p", `${cost} · ${item.source}`, "small"),
      node("p", `Title keywords: ${item.baseline ? "Match" : "No match"}`, "small"),
      node("p", item.reasons.join(" "), "small"));
    result.append(card);
  }
  select("#preview").hidden = false;
}

function renderComparison(status) {
  const current = status.watches.find((watch) => watch.mode === "Demo");
  const cohort = status.results.filter((row) => row.watch_id === current?.id && row.item.truth !== "Existing");
  select("#comparison").hidden = !cohort.length;
  if (!cohort.length) return;
  const table = select("#comparison-results");
  table.replaceChildren();
  let misses = 0;
  let falseAlerts = 0;
  let watchMisses = 0;
  let watchFalseAlerts = 0;
  for (const { item } of cohort) {
    const expected = item.truth === "Match";
    if (expected && !item.baseline) misses++;
    if (!expected && item.baseline) falseAlerts++;
    if (expected && item.decision !== "Match") watchMisses++;
    if (!expected && item.decision === "Match") watchFalseAlerts++;
    const row = node("tr");
    row.append(node("td", item.title), node("td", item.truth),
      node("td", item.baseline ? "Match" : "Miss"), node("td", item.decision));
    table.append(row);
  }
  select("#comparison-summary").textContent = `Title keywords: ${misses} missed, ${falseAlerts} false alerts. Watch rules: ${watchMisses} missed, ${watchFalseAlerts} false alerts. Counts are for the same unique new listings.`;
}

function renderStatus(status) {
  const signature = JSON.stringify(status);
  if (signature === stateSignature) return;
  stateSignature = signature;
  select("#connection").textContent = status.connected ? "Connected" : "Disconnected";
  select("#connection").classList.toggle("live", status.connected);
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
    const stage = watch.active ? (watch.mode === "Demo" ? `Step ${watch.step} of 4` : "Checking every two minutes")
      : (watch.step === 4 ? "Completed" : "Stopped");
    title.append(node("strong", watch.target.keywords || "Reference photo"),
      node("small", watch.error ? `${stage} · ${watch.error}` : stage));
    row.append(pill(watch.mode), title);
    if (watch.active) {
      const stop = node("button", "Stop", "outline");
      stop.addEventListener("click", () => run(stop, async () => {
        await api(`/api/watch/${watch.id}/stop`, {});
        await refresh();
      }));
      row.append(stop);
    }
    watches.append(row);
  }
  const table = select("#activity-results");
  table.replaceChildren();
  for (const { item, mode, detected, sent, shown, push_status } of status.results) {
    const row = node("tr");
    const listing = node("td");
    listing.append(listingTitle(item), node("small", mode));
    const decision = node("td");
    decision.append(pill(item.decision), node("small", [item.reasons.join(" "), push_status].filter(Boolean).join(" ")));
    row.append(listing, decision, timeCell(item.listed), timeCell(detected), timeCell(sent), timeCell(shown));
    table.append(row);
  }
  renderComparison(status);
}

async function refresh() {
  renderStatus(await api("/api/status"));
}

target.addEventListener("input", () => {
  targetRevision++;
  previewCurrent = false;
  watchButton.disabled = true;
  select("#preview").hidden = true;
});

target.elements.image.addEventListener("change", () => {
  select("#file-name").textContent = target.elements.image.files[0]?.name || "No photo selected";
});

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
    previewCurrent = true;
    watchButton.disabled = false;
    say(`${result.items.length} listings returned. Only confirmed new matches can trigger an alert.`);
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

select("#demo-button").addEventListener("click", (event) => run(event.currentTarget, async () => {
  const result = await api("/api/demo", {});
  say(`Demo started. Close this tab within ${result.seconds} seconds. Click the desktop notification to return via the sample listing.`);
  await refresh();
}));

select("#connection-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  run(form.querySelector("button"), async () => {
    const formData = new FormData(form);
    try {
      await api("/api/connect", Object.fromEntries(formData));
      say("Connected to eBay Production.");
      select("#connection-settings").open = false;
      await refresh();
    } finally {
      form.reset();
    }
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
    subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: decoded });
  }
  await api("/api/subscribe", subscription.toJSON());
  say("Desktop notifications enabled. Keep the browser and this local server running.");
  await refresh();
}));

refresh().catch((error) => say(error.message, true));
window.setInterval(() => refresh().catch(() => {}), 2500);
