const get = id => document.getElementById(id);
const grid = get("grid");
const eventPicker = get("event");
const primary = get("primary-action");
const selected = new Map();
const events = new Map();
const checkoutKeys = new Map();
let session = readSession();
let active = null;
let holdRequest = null;
let busy = false;
let registering = false;
let resumeHold = false;
let refreshing = false;
let demoPayment = false;

function readSession() {
  try {
    const saved = JSON.parse(sessionStorage.getItem("frontrow-session"));
    if (!saved) return null;
    const payload = saved.token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    const claims = JSON.parse(atob(payload));
    return claims.exp * 1000 > Date.now() ? {...saved, admin: claims.admin} : null;
  } catch {
    return null;
  }
}

function notice(text, error = false, target = "notice") {
  get(target).textContent = text;
  get(target).classList.toggle("error", error);
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers);
  if (session && !path.startsWith("/auth/")) headers.set("Authorization", "Bearer " + session.token);
  if (options.body) headers.set("Content-Type", "application/json");
  const response = await fetch(path, {...options, headers});
  const type = response.headers.get("Content-Type") || "";
  const body = type.includes("application/json") ? await response.json() : await response.text();
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith("/auth/")) setSession(null);
    const error = new Error(typeof body?.detail === "string" ? body.detail :
      (response.status === 422 ? "Check the information you entered and try again." : "Request failed. Try again."));
    error.status = response.status;
    throw error;
  }
  return body;
}

function post(path, {key, body} = {}) {
  return api(path, {
    method: "POST", headers: key ? {"Idempotency-Key": key} : {},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

function setSession(value) {
  session = value;
  if (!value) {
    sessionStorage.removeItem("frontrow-session");
    active = null;
    holdRequest = null;
    checkoutKeys.clear();
  }
  get("account-trigger").hidden = Boolean(session);
  get("signout").hidden = !session;
  get("admin-trigger").hidden = !session?.admin;
  renderSummary();
}

function seatLabel(id) {
  const row = Math.floor((id - 1) / 8);
  return (row < 26 ? String.fromCharCode(65 + row) : String(row + 1)) + ((id - 1) % 8 + 1);
}

function clock() {
  const display = get("hold-clock");
  display.hidden = !active || active.submitted;
  if (display.hidden) return;
  const seconds = Math.max(0, Math.ceil((Date.parse(active.expires_at) - Date.now()) / 1000));
  display.textContent = seconds ? "Hold expires in " + Math.floor(seconds / 60) + ":" +
    String(seconds % 60).padStart(2, "0") : "Your hold has expired.";
  get("cancel-hold").disabled = !seconds || busy;
  primary.disabled = !seconds || busy;
  if (!seconds && !busy) {
    active = null;
    notice("Your hold expired. Select seats to try again.");
    renderSummary();
    void refreshMap();
  }
}

function renderSummary() {
  const labels = active?.labels || [...selected.values()];
  const list = get("selected-seats");
  list.replaceChildren();
  if (labels.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-selection";
    empty.textContent = "Your selected seats will appear here.";
    list.append(empty);
  }
  for (const label of labels) {
    const chip = document.createElement("span");
    chip.className = "seat-chip";
    chip.textContent = label;
    list.append(chip);
  }
  get("seat-count").textContent = labels.length;
  get("summary-caption").textContent = active?.submitted ? "Waiting for payment confirmation." :
    active ? "These seats are on hold for you." : "Select one or more seats to begin.";
  primary.textContent = active?.submitted ? "Check booking status" :
    active ? (demoPayment ? "Confirm demo booking" : "Continue to checkout") : "Hold seats";
  primary.disabled = busy || (!active && !labels.length);
  get("cancel-hold").hidden = !active || active.submitted;
  clock();
}

function updateMap() {
  const buttons = [...grid.querySelectorAll(".seat")];
  const available = buttons.filter(button => !button.disabled);
  const valid = new Set(available.map(button => Number(button.dataset.seat)));
  if (!holdRequest) {
    for (const id of selected.keys()) if (!valid.has(id)) selected.delete(id);
  }
  for (const button of available) {
    button.setAttribute("aria-pressed", String(selected.has(Number(button.dataset.seat))));
  }
  const wording = available.length ? available.length + (available.length === 1 ? " seat available" : " seats available") :
    (buttons.length ? "No seats currently available" : "No seats listed for this event");
  if (get("availability").textContent !== wording) get("availability").textContent = wording;
  renderSummary();
}

async function refreshMap() {
  if (!eventPicker.value || refreshing || document.hidden) return;
  refreshing = true;
  const eventId = eventPicker.value;
  const focused = document.activeElement?.dataset.seat;
  try {
    await htmx.ajax("GET", "/events/" + eventId + "/seats", {target: grid, swap: "innerHTML"});
    if (eventId !== eventPicker.value) {
      refreshing = false;
      return await refreshMap();
    }
    if (focused && document.activeElement === document.body) {
      grid.querySelector('[data-seat="' + focused + '"]:enabled')?.focus({preventScroll: true});
    }
    updateMap();
  } catch {
    get("availability").textContent = "Seat availability could not refresh.";
  } finally {
    refreshing = false;
  }
}

grid.addEventListener("click", event => {
  const button = event.target.closest(".seat");
  if (!button || busy || active) return;
  holdRequest = null;
  const id = Number(button.dataset.seat);
  if (selected.has(id)) selected.delete(id);
  else selected.set(id, button.dataset.label);
  button.setAttribute("aria-pressed", String(selected.has(id)));
  notice("");
  renderSummary();
});

function openAccount(resume = false) {
  resumeHold = resume;
  registering = false;
  updateAuthMode();
  get("account-dialog").showModal();
}

function updateAuthMode() {
  const label = registering ? "Create account" : "Sign in";
  get("account-title").textContent = label;
  get("auth-submit").textContent = label;
  get("auth-mode").textContent = registering ? "Already have an account? Sign in" : "Create an account";
  get("account-form").elements.password.autocomplete = registering ? "new-password" : "current-password";
  notice("", false, "auth-error");
}

async function placeHold() {
  const path = "/events/" + eventPicker.value + "/holds";
  const ids = [...selected.keys()].sort((a, b) => a - b);
  const body = {seat_ids: ids};
  holdRequest ??= {key: crypto.randomUUID(), body, path};
  try {
    const held = await post(holdRequest.path, holdRequest);
    active = {...held, labels: held.seat_ids.map(id => selected.get(id) || seatLabel(id)), submitted: false};
    holdRequest = null;
    selected.clear();
    notice("");
  } catch (error) {
    if (error.status && error.status < 500 && error.status !== 429) holdRequest = null;
    throw error;
  }
}

async function pollBooking(id) {
  for (let attempt = 0; attempt < 12; attempt += 1) {
    const row = (await api("/orders")).find(order => order.id === id);
    if (active?.order_id !== id) return;
    if (row && row.status !== "PENDING_PAYMENT" && row.status !== "EXPIRED") {
      active = null;
      notice(row.status === "CONFIRMED" ? "Booking confirmed. Find it in My bookings." :
        "Booking status: " + row.status.toLowerCase() + ".", row.status !== "CONFIRMED");
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 400));
  }
  if (active?.order_id === id) notice("Payment is processing. Check again or open My bookings.");
}

async function submitPayment() {
  const id = active.order_id;
  if (!checkoutKeys.has(id)) checkoutKeys.set(id, crypto.randomUUID());
  await post("/orders/" + id + "/checkout", {key: checkoutKeys.get(id)});
  if (demoPayment) await post("/orders/" + id + "/demo-payment");
  active.submitted = true;
  notice(demoPayment ? "Confirming your booking…" : "Payment is awaiting the provider. Order " + id);
  renderSummary();
  if (demoPayment) await pollBooking(id);
}

async function run(action) {
  if (busy) return;
  busy = true;
  renderSummary();
  try {
    await action();
  } catch (error) {
    notice(error.message, true);
  } finally {
    busy = false;
    renderSummary();
    void refreshMap();
  }
}

primary.onclick = () => {
  if (!session) return openAccount(true);
  if (!active) return run(placeHold);
  return run(active.submitted ? () => pollBooking(active.order_id) : submitPayment);
};
get("cancel-hold").onclick = () => run(async () => {
  await post("/orders/" + active.order_id + "/cancel");
  active = null;
  notice("Your hold was released.");
});
get("account-trigger").onclick = () => openAccount();
get("auth-mode").onclick = () => {
  registering = !registering;
  updateAuthMode();
};
get("account-form").onsubmit = async event => {
  event.preventDefault();
  get("auth-submit").disabled = true;
  try {
    const body = Object.fromEntries(new FormData(event.currentTarget));
    const result = await post(registering ? "/auth/register" : "/auth/login", {body});
    sessionStorage.setItem("frontrow-session", JSON.stringify({token: result.access_token}));
    setSession(readSession());
    event.target.reset();
    get("account-dialog").close();
    if (resumeHold && selected.size) await run(placeHold);
  } catch (error) {
    notice(error.message, true, "auth-error");
  } finally {
    get("auth-submit").disabled = false;
  }
};
get("signout").onclick = () => {
  setSession(null);
  notice("Signed out.");
};

async function refreshOrders() {
  try {
    const orders = await api("/orders");
    const list = get("order-list");
    list.replaceChildren();
    for (const order of orders) {
      const card = document.createElement("div");
      card.className = "order";
      const top = document.createElement("div");
      top.className = "order-top";
      const title = document.createElement("strong");
      title.textContent = events.get(order.event_id) || "Event " + order.event_id;
      const state = document.createElement("span");
      state.className = "order-state";
      state.dataset.status = order.status;
      state.textContent = {PENDING_PAYMENT: "Pending payment", CONFIRMED: "Confirmed", EXPIRED: "Expired",
        FAILED: "Failed", REFUNDED: "Refunded"}[order.status] || order.status;
      const details = document.createElement("small");
      details.textContent = "Seats " + order.seat_ids.map(seatLabel).join(", ");
      top.append(title, state);
      card.append(top, details);
      if (order.status === "PENDING_PAYMENT") {
        const resume = document.createElement("button");
        resume.type = "button";
        resume.className = "subtle";
        resume.textContent = "Resume booking";
        resume.onclick = () => {
          active = {...order, order_id: order.id, labels: order.seat_ids.map(seatLabel), submitted: false};
          eventPicker.value = String(order.event_id);
          get("event-title").textContent = events.get(order.event_id) || "Choose a show";
          selected.clear();
          holdRequest = null;
          get("orders-dialog").close();
          renderSummary();
          void refreshMap();
          primary.focus();
        };
        card.append(resume);
      }
      list.append(card);
    }
    if (!orders.length) {
      const empty = document.createElement("p");
      empty.textContent = "You don’t have any bookings yet.";
      list.append(empty);
    }
    notice("", false, "orders-error");
  } catch (error) {
    notice(error.message, true, "orders-error");
  }
}

get("orders-trigger").onclick = () => {
  if (!session) return openAccount();
  get("orders-dialog").showModal();
  return refreshOrders();
};
get("refresh-orders").onclick = refreshOrders;
get("admin-trigger").onclick = () => {
  get("admin-dialog").showModal();
  get("admin-stats").click();
};
async function adminOutput(path) {
  try {
    const data = await api(path);
    get("admin-output").textContent = typeof data === "string" ?
      data.split("\n").filter(line => line.startsWith("booking_http_duration_seconds")).join("\n") :
      JSON.stringify(data, null, 2);
  } catch (error) {
    get("admin-output").textContent = error.message;
  }
}
get("admin-stats").onclick = () => adminOutput("/admin/stats");
get("admin-metrics").onclick = () => adminOutput("/metrics");
document.querySelectorAll("[data-close]").forEach(button => {
  button.onclick = () => button.closest("dialog").close();
});
eventPicker.onchange = () => {
  get("event-title").textContent = events.get(Number(eventPicker.value)) || "Choose a show";
  selected.clear();
  holdRequest = null;
  grid.replaceChildren();
  renderSummary();
  void refreshMap();
};
document.addEventListener("visibilitychange", () => void refreshMap());

async function start() {
  setSession(session);
  try {
    const [items, options] = await Promise.all([api("/events"), api("/booking-options")]);
    demoPayment = options.demo_payment_enabled;
    for (const event of items) {
      events.set(event.id, event.name);
      eventPicker.add(new Option(event.name, event.id));
    }
    eventPicker.closest("label").hidden = items.length < 2;
    get("event-title").textContent = items[0]?.name || "No shows available";
    if (items.length) await refreshMap();
    else get("availability").textContent = "Check back for upcoming shows.";
  } catch (error) {
    get("availability").textContent = "Could not load events. Refresh to try again.";
  }
  setInterval(refreshMap, 5000);
  setInterval(clock, 1000);
}
start();
