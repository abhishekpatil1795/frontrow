const apiBase = document.querySelector('meta[name="frontrow-api-base"]')?.content || "";
const el = id => document.getElementById(id);
const stages = ["City", "Show", "Venue", "Date", "Time", "Format", "Seats", "Snacks", "Payment"];
const fields = ["city", "title", "venue", "date", "time", "format"];
const meals = [
  {id: "none", title: "No snacks", detail: "Just the tickets"},
  {id: "popcorn", title: "Popcorn", detail: "One regular salted popcorn"},
  {id: "combo", title: "Meal combo", detail: "Nachos with cheese and a soft drink"},
];
const currency = new Intl.NumberFormat("en-IN", {style: "currency", currency: "INR", maximumFractionDigits: 2});
const formatDate = new Intl.DateTimeFormat("en-IN", {weekday: "short", day: "numeric", month: "short", timeZone: "Asia/Kolkata"});
const orderNames = {PENDING_PAYMENT: "Payment pending", CONFIRMED: "Confirmed", EXPIRED: "Expired",
  FAILED: "Payment failed", REFUNDED: "Refunded"};

let token = sessionStorage.getItem("frontrow-token");
let methods;
let configuration;
let data;
let method = "email";
let challenge;
let busy = false;
let loadingGrid = false
let seatStream
let streamConnected = false;
let renderGeneration = 0;
let holdRequest;
let selected = new Map();
let state = readJourney();
const searchParams = new URLSearchParams(location.search);
let returnedOrder = searchParams.get("payment") || searchParams.get("booking");
let invitedScreening = Number(searchParams.get("screening"));
const authReturn = new URLSearchParams(location.search).get("auth");
let receipts = new Map();

function readJourney() {
  try { return JSON.parse(sessionStorage.getItem("frontrow-journey")) || {step: 0}; }
  catch { return {step: 0}; }
}

function save() {
  sessionStorage.setItem("frontrow-journey", JSON.stringify(state));
}

function escape(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
}

function rupees(paise) { return currency.format(paise / 100); }
function dateLabel(day) { return formatDate.format(new Date(day + "T00:00:00+05:30")); }
function timeLabel(time) {
  const [hour, minute] = time.split(":").map(Number);
  return (hour % 12 || 12) + ":" + String(minute).padStart(2, "0") + (hour < 12 ? " am" : " pm");
}
function seatLabel(id, columns = 8) { return String.fromCharCode(65 + Math.floor((id - 1) / columns)) + ((id - 1) % columns + 1); }

function notice(message = "", error = false) {
  el("notice").textContent = message;
  el("notice").classList.toggle("error", error);
}

function authNotice(message = "") {
  const element = el("identity-error");
  if (element) element.textContent = message;
}

async function api(path, {method = "GET", body, key, withHeaders = false} = {}) {
  const headers = new Headers();
  if (token) headers.set("Authorization", "Bearer " + token);
  if (key) headers.set("Idempotency-Key", key);
  if (body !== undefined) headers.set("Content-Type", "application/json");
  const response = await fetch(apiBase + path, {method, headers, body: body === undefined ? undefined : JSON.stringify(body)});
  const value = (response.headers.get("content-type") || "").includes("application/json")
    ? await response.json() : await response.text();
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith("/auth/")) {
      setToken(null);
      authNotice("Your session expired. Sign in again.");
    }
    const error = new Error(typeof value?.detail === "string" ? value.detail :
      response.status === 422 ? "Check the information entered and try again." : "This request could not be completed. Try again.");
    error.status = response.status;
    throw error;
  }
  return withHeaders ? {value, headers: response.headers} : value;
}

function jwt() {
  try {
    const payload = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    const claims = JSON.parse(atob(payload));
    return claims.exp * 1000 > Date.now() ? claims : null;
  } catch { return null; }
}

function accountDisplay() {
  const account = jwt();
  el("orders-trigger").hidden = !account;
  el("admin-trigger").hidden = !account?.admin;
  el("signout").hidden = !account;
  el("identity").hidden = Boolean(account);
  el("journey").hidden = !account;
}

function setToken(next) {
  token = next;
  if (token) sessionStorage.setItem("frontrow-token", token);
  else {
    sessionStorage.removeItem("frontrow-token");
    sessionStorage.removeItem("frontrow-journey");
    state = {step: 0};
    holdRequest = null;
    selected.clear();
    receipts.clear();
    challenge = null;
    el("orders-dialog").close();
    el("admin-dialog").close();
  }
  accountDisplay();
  if (!token) { closeSeatStream(); renderSignIn(); }
}

function renderSignIn() {
  const panel = el("identity-form");
  if (!methods) {
    panel.innerHTML = '<h2>Sign in or create an account</h2><p>Checking sign-in options…</p>';
    return;
  }
  if (challenge) {
    const intro = challenge.demo_code ? "Enter the practice code below." :
      "Enter the six-digit code sent to " + escape(challenge.destination) + ".";
    panel.innerHTML = `<h2>Verify your account</h2><p>${intro}</p>
      ${challenge.demo_code ? '<p class="demo-code">Demo code <strong>' + escape(challenge.demo_code) + '</strong></p>' : ""}
      <form id="verify-form"><label>Verification code<input name="code" inputmode="numeric"
        autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required></label>
      <button type="submit" class="primary">Verify and continue</button></form>
      <button type="button" class="quiet" id="change-method">Use a different sign-in method</button>
      <p id="identity-error" class="identity-error" role="alert"></p>`;
    el("change-method").onclick = () => { challenge = null; renderSignIn(); };
    formSubmit("verify-form", async values => {
      const result = await api("/auth/wizard/verify", {method: "POST", body: {challenge_id: challenge.challenge_id, code: values.code}});
      await signedIn(result.access_token);
    });
    return;
  }
  if (method === "password") {
    panel.innerHTML = `<h2>Password sign-in</h2><p>For existing Frontrow accounts and administrators.</p>
      <form id="password-form"><label>Username<input name="username" autocomplete="username" required></label>
      <label>Password<input name="password" type="password" autocomplete="current-password" required></label>
      <button class="primary" type="submit">Sign in</button></form>
      <button type="button" class="quiet" id="change-method">Back to verification options</button>
      <p id="identity-error" class="identity-error" role="alert"></p>`;
    el("change-method").onclick = () => { method = "email"; renderSignIn(); };
    formSubmit("password-form", async values => {
      const result = await api("/auth/login", {method: "POST", body: values});
      await signedIn(result.access_token);
    });
    return;
  }
  const input = method === "email"
    ? '<label>Email address<input name="identifier" type="email" autocomplete="email" placeholder="you@example.com" required></label>'
    : '<label>Mobile number<input name="identifier" type="tel" autocomplete="tel" placeholder="+91 98765 43210" required></label>';
  panel.innerHTML = `<h2>Sign in or create an account</h2><p>Verify your contact details to start booking.</p>
    <div class="sign-tabs" aria-label="Sign-in method">
      <button id="email-choice" class="subtle" type="button" aria-pressed="${method === "email"}">Email</button>
      <button id="mobile-choice" class="subtle" type="button" aria-pressed="${method === "mobile"}">Mobile</button>
    </div>
    ${methods[method] ? `<form id="contact-form">${input}<button class="primary" type="submit">Send verification code</button></form>`
      : '<p class="demo-code">' + (method === "email" ? "Email" : "SMS") + ' verification is currently unavailable.</p>'}
    <div class="secondary-login">
      <button id="google-choice" class="subtle" type="button">Continue with Google${methods.google ? "" : " · unavailable"}</button>
      ${methods.demo ? '<button id="demo-choice" type="button" class="primary">Try demo sign-in</button>' : ""}
      <button id="password-choice" class="quiet" type="button">I already use a password</button>
    </div><p id="identity-error" class="identity-error" role="alert"></p>`;
  for (const value of ["email", "mobile", "password"]) {
    el(value + "-choice").onclick = () => { method = value; renderSignIn(); };
  }
  el("google-choice").disabled = !methods.google;
  el("google-choice").onclick = () => location.assign(apiBase + "/auth/wizard/google/start");
  if (methods[method]) formSubmit("contact-form", values => sendCode(method, values.identifier));
  if (methods.demo) el("demo-choice").onclick = event => authAction(event.currentTarget, () => sendCode("demo", ""));
}

async function authAction(button, action) {
  button.disabled = true;
  authNotice();
  try { await action(); }
  catch (error) { authNotice(error.message); }
  finally { button.disabled = false; }
}

function formSubmit(id, action) {
  el(id).onsubmit = event => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget));
    void authAction(event.currentTarget.querySelector("button[type=submit]"), () => action(values));
  };
}

async function sendCode(channel, identifier) {
  challenge = await api("/auth/wizard/challenge", {method: "POST", body: {method: channel, identifier}});
  renderSignIn();
  el("verify-form").elements.code.focus();
}

async function signedIn(next) {
  setToken(next);
  await loadCatalog();
}

function matching(upTo) {
  const venues = new Set(data.venues.filter(v => v.city === state.city).map(v => v.id));
  return data.screenings.filter(show => venues.has(show.venue_id) &&
    (upTo < 2 || show.title_id === state.title) &&
    (upTo < 3 || show.venue_id === state.venue) &&
    (upTo < 4 || show.date === state.date) &&
    (upTo < 5 || show.time === state.time) &&
    (upTo < 6 || show.format === state.format));
}

function showContext() {
  const screening = matching(6)[0];
  if (!screening) return null;
  return {
    screening,
    title: data.titles.find(t => t.id === state.title),
    venue: data.venues.find(v => v.id === state.venue),
  };
}

function go(step) {
  state.step = step;
  save();
  notice();
  render();
  window.scrollTo(0, 0);
  el("step").querySelector("h1")?.focus({preventScroll: true});
}

function selectField(value) {
  const index = state.step;
  fields.slice(index + 1).forEach(key => delete state[key]);
  state[fields[index]] = value;
  selected.clear();
  holdRequest = null;
  go(index + 1);
}

function heading(title, description) {
  return `<header class="step-heading"><h1 tabindex="-1">${escape(title)}</h1><p>${escape(description)}</p></header>`;
}

function options(title, description, choices) {
  el("step").innerHTML = `<div class="card journey-card">${heading(title, description)}
    <div class="choice-list">${choices.map(item => `<button type="button" class="choice" data-value="${escape(item.id)}">
      <strong>${escape(item.title)}</strong><small>${escape(item.detail)}</small></button>`).join("")}
    </div>${choices.length ? "" : "<p>No upcoming sessions match this selection. Go back to choose another option.</p>"}</div>`;
  el("step").querySelectorAll("[data-value]").forEach(button => button.onclick = () => selectField(button.dataset.value));
}

let filmFilter = "all";
let filmQuery = "";
let filmFormat = "";
function renderFilms() {
  const ids = new Set(matching(1).map(s => s.title_id));
  const formatIds = new Set(matching(1).filter(show => !filmFormat || show.format === filmFormat).map(show => show.title_id));
  const cards = data.titles.filter(t => ids.has(t.id) && formatIds.has(t.id) &&
    (filmFilter === "all" || (t.kind === filmFilter && t.category !== "SPORTS") || t.category === filmFilter) && (t.name + " " + t.genre).toLowerCase().includes(filmQuery.toLowerCase()));
  el("step").innerHTML = `<div class="card journey-card">${heading("What are you watching?", state.city + " · Sample listings for the next seven days")}
    <div class="filters" aria-label="Show category">${[["all","All"],["MOVIE","Movies"],["LIVE","Live shows"],["SPORTS","Football"]]
      .map(([id, label]) => `<button type="button" class="subtle" data-filter="${id}" aria-pressed="${filmFilter === id}">${label}</button>`).join("")}</div>
    <form id="film-search" class="actions-row"><label>Title or genre <input name="search" type="search" value="${escape(filmQuery)}"></label>
      <label>Format <select name="format">${["","2D","3D","LIVE"].map(format => `<option value="${format}" ${format === filmFormat ? "selected" : ""}>${format || "All formats"}</option>`).join("")}</select></label>
      <button class="subtle">Search</button>
    </form>
    <div class="films">${cards.map(t => `<button type="button" class="film-card" data-value="${escape(t.id)}">
      <img src="/static/${t.category === "SPORTS" ? "pitch.svg" : encodeURIComponent(t.id) + ".webp"}" alt="" width="768" height="512">
      <div><strong>${escape(t.name)}</strong><small>${escape(t.genre)} · ${t.duration_minutes} min</small>
      <p>${escape(t.description)}</p></div></button>`).join("")}</div>
    ${cards.length ? "" : "<p>No titles are listed in this category.</p>"}</div>`;
  el("film-search").onsubmit = event => {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    filmQuery = fields.get("search").trim();
    filmFormat = fields.get("format");
    renderFilms();
  };
  el("step").querySelectorAll("[data-filter]").forEach(button => button.onclick = () => { filmFilter = button.dataset.filter; renderFilms(); });
  el("step").querySelectorAll("[data-value]").forEach(button => button.onclick = () => selectField(button.dataset.value));
}

function render() {
  closeSeatStream();
  renderGeneration += 1;
  if (!data) return;
  const index = state.step;
  el("back").hidden = index === 0 || index === 9;
  el("back").disabled = busy;
  el("progress").innerHTML = stages.map((label, i) =>
    `<li ${Math.min(index, 8) === i ? 'aria-current="step"' : ""}>${i + 1}. ${label}</li>`).join("");
  const cityList = [...new Set(data.venues.map(v => v.city))];
  if (index === 0) return options("Choose your city", "Find screenings and live shows near you.",
    cityList.map(id => ({id, title: id, detail: data.venues.filter(v => v.city === id).length + " venues"})));
  if (index === 1) return renderFilms();
  if (index === 2) {
    const venues = new Set(matching(2).map(s => s.venue_id));
    return options("Choose a venue", state.city, data.venues.filter(v => venues.has(v.id))
      .map(v => ({id: v.id, title: v.name, detail: v.district})));
  }
  if (index === 3) return options("Choose a date", "Show times are listed in India Standard Time.",
    [...new Set(matching(3).map(s => s.date))].map(id => ({id, title: dateLabel(id), detail: "Upcoming sessions"})));
  if (index === 4) return options("Choose a time", dateLabel(state.date) + " · IST",
    [...new Set(matching(4).map(s => s.time))].map(id => ({id, title: timeLabel(id), detail: "India Standard Time"})));
  if (index === 5) return options("Choose a format", dateLabel(state.date) + " · " + timeLabel(state.time),
    matching(5).map(s => ({id: s.format, title: data.titles.find(t => t.id === state.title)?.category === "SPORTS" ? "Stadium match" : s.format === "LIVE" ? "Live on stage" : s.format,
      detail: rupees(s.ticket_paise) + " per seat"})));
  if (index === 9) return renderReceipt();
  if (index === 8) return renderPayment();
  const context = showContext();
  if (!context) {
    el("step").innerHTML = `<div class="card journey-card">${heading("This session is no longer listed", "Go back to choose another date or time.")}</div>`;
    return;
  }
  if (index === 6) return renderSeats(context);
  return renderSnacks(context);
}

function showLine(context) {
  return [context.title.name, context.venue.district, dateLabel(state.date), timeLabel(state.time), state.format].join(" · ");
}

let viewer;
function renderSeats(context) {
  const sports = context.title.category === "SPORTS";
  const mode = sports ? "stadium" : state.format === "LIVE" ? "stage" : "cinema";
  const destination = sports ? "Pitch" : mode === "stage" ? "Stage" : "Screen";
  el("step").innerHTML = `${heading("Choose your seats", showLine(context))}
    <div class="workspace seat-stage ${context.title.category === "SPORTS" ? "stadium-seat-stage" : ""}">
      <section class="card theatre" aria-labelledby="seat-heading">
        <dialog id="tour-modal" aria-label="Explore in 3D"></dialog><div id="tour">
          <div class="tour-bar"><h2>Explore in 3D</h2>
            <button id="expand-tour" type="button" class="subtle" aria-expanded="false">Expand</button>
          </div>
          <div class="preview-frame">
            <canvas id="seat-preview" aria-label="Illustrative 3D view. Use the seat map below for keyboard selection."></canvas>
            <span class="preview-caption" id="preview-label" aria-live="polite">Overview</span>
          </div>
          <div class="tour-bar">
            <button id="reset-tour" class="subtle" type="button">Overview</button>
            <button id="lights" class="subtle" type="button" aria-pressed="false">Dim lights</button>
          </div>
          <p>Drag to look around. Tap a seat to select it and preview the view. Illustrative layout.</p>
        </div>
        <h2 id="seat-heading">Seat map</h2><p id="availability" role="status">Loading availability…</p>
        <div class="auditorium"><div class="stage"><span>${destination.toUpperCase()}</span></div>
        <div id="grid" aria-label="Seats"></div></div>
        <ul class="legend" aria-label="Seat states">
          <li><i class="legend-available"></i>Available</li><li><i class="legend-selected"></i>Selected</li>
          <li><i class="legend-held"></i>Held</li><li><i class="legend-booked"></i>Booked</li></ul>
      </section>
      <aside class="card summary" aria-labelledby="preview-heading">
        <h2 id="preview-heading">Your seats</h2>
        <button type="button" class="subtle" id="see-view">View in 3D</button>
        <div id="selected-seats" class="selected-list"></div>
        <div class="receipt-row"><span>Ticket subtotal</span><strong id="seat-subtotal"></strong></div>
        <button id="hold-seats" class="primary" type="button">Hold seats and continue</button>
        <button id="join-waitlist" class="subtle" type="button" hidden>Join waitlist</button>
        <p id="waitlist-status" role="status"></p>
      </aside>
    </div>`;
  const tour = el("tour");
  viewer = seatView(el("seat-preview"), context.screening.row_count, context.screening.column_count, mode);
  tour.hidden = !viewer;
  el("reset-tour").onclick = () => {
    viewer.move();
    el("preview-label").textContent = "Overview";
  };
  el("lights").onclick = ({currentTarget: button}) => {
    const dim = button.getAttribute("aria-pressed") !== "true";
    viewer.lights(dim);
    button.setAttribute("aria-pressed", String(dim));
  };
  const modal = el("tour-modal");
  const expand = el("expand-tour");
  expand.onclick = () => {
    if (modal.open) return modal.close();
    modal.append(tour);
    expand.textContent = "Close";
    expand.setAttribute("aria-expanded", "true");
    modal.showModal();
  };
  el("see-view").hidden = !viewer;
  el("see-view").onclick = () => {
    viewer.move([...selected.values()].at(-1));
    el("preview-label").textContent = selected.size ? "Seat " + [...selected.values()].at(-1) : "Overview";
    expand.click();
  };
  modal.onclose = () => {
    modal.after(tour);
    expand.textContent = "Expand";
    expand.setAttribute("aria-expanded", "false");
    expand.focus();
  };
  el("join-waitlist").onclick = () => act(async () => {
    const entry = await api("/events/" + context.screening.event_id + "/waitlist", {method:"POST"});
    el("waitlist-status").textContent = entry.status === "WAITING" ? "You’re on the waitlist." : entry.status;
  });
  el("grid").onclick = event => {
    const seat = event.target.closest("[data-seat]");
    if (!seat) return;
    const id = Number(seat.dataset.seat);
    const label = seat.dataset.label;
    if (busy || seat.dataset.state !== "AVAILABLE") return;
    notice();
    holdRequest = null;
    if (selected.has(id)) selected.delete(id);
    else if (selected.size < 6) selected.set(id, label);
    else {
      el("preview-label").textContent = "Six seats selected · Remove one first";
      return notice("You can hold up to six seats at a time.", true);
    }
    viewer?.move(selected.has(id) ? label : undefined);
    el("preview-label").textContent = selected.has(id)
      ? "Seat " + label + " · " + rupees(Number(seat.dataset.price)) : "Overview";
    renderSelection(context);
  };
  el("hold-seats").onclick = () => act(async () => {
    const ids = [...selected.keys()].sort((a, b) => a - b);
    holdRequest ??= {key: crypto.randomUUID(), body: {seat_ids: ids}};
    try {
      const held = await api("/events/" + context.screening.event_id + "/holds", {method: "POST", ...holdRequest});
      state.hold = {...held, event: context.screening.event_id, ticket: context.screening.ticket_paise,
        columns: context.screening.column_count || 8,
        title: context.title.name, description: showLine(context), checkoutKey: crypto.randomUUID()};
      state.meal = "none";
      state.quote = null;
      holdRequest = null;
      selected.clear();
      go(7);
    } catch (error) {
      if (error.status && error.status < 500 && error.status !== 429) holdRequest = null;
      throw error;
    }
  });
  renderSelection(context);
  void refreshSeats();
  openSeatStream(context.screening.event_id);
}

function closeSeatStream() {
  viewer?.destroy();
  viewer = null;
  seatStream?.close();
  seatStream = null;
  streamConnected = false;
}

function openSeatStream(eventId) {
  if (!window.EventSource) return;
  seatStream = new EventSource(apiBase + "/events/" + eventId + "/seats/stream");
  const refresh = () => { streamConnected = true; void refreshSeats(); };
  seatStream.addEventListener("ready", refresh);
  seatStream.addEventListener("seats", refresh);
  seatStream.onerror = () => { streamConnected = false; };
}

function renderSelection(context) {
  const labels = [...selected.values()];
  const grid = el("grid");
  grid.querySelectorAll("[data-seat][data-state=AVAILABLE]").forEach(button =>
    button.setAttribute("aria-pressed", String(selected.has(Number(button.dataset.seat)))));
  viewer?.sync(grid);
  el("selected-seats").innerHTML = labels.length ? labels.map(label => '<span class="seat-chip">' + escape(label) + '</span>').join("") :
    '<div class="empty-selection">Select seats to add them here.</div>';
  const subtotal = [...selected.keys()].reduce((sum, id) =>
    sum + Number(grid.querySelector('[data-seat="' + id + '"]')?.dataset.price || context.screening.ticket_paise), 0);
  el("seat-subtotal").textContent = rupees(subtotal);
  el("hold-seats").disabled = !labels.length || busy;
}

async function refreshSeats() {
  const grid = el("grid");
  if (!grid || document.hidden || loadingGrid || !token) return;
  const generation = renderGeneration;
  const context = showContext();
  const focused = document.activeElement?.dataset.seat;
  loadingGrid = true;
  try {
    await htmx.ajax("GET", apiBase + "/events/" + context.screening.event_id + "/seats", {target: grid, swap: "innerHTML"});
    if (generation !== renderGeneration) return;
    const available = new Set([...grid.querySelectorAll("[data-state=AVAILABLE]")].map(b => Number(b.dataset.seat)));
    if (!holdRequest) {
      for (const id of selected.keys()) if (!available.has(id)) selected.delete(id);
    }
    el("availability").textContent = available.size + (available.size === 1 ? " seat available" : " seats available");
    el("join-waitlist").hidden = available.size > 0;
    if (!available.size || el("waitlist-status").textContent) {
      const entry = await api("/events/" + context.screening.event_id + "/waitlist").catch(() => null);
      if (generation !== renderGeneration) return;
      if (entry?.status === "OFFERED") el("waitlist-status").textContent = "A seat is available for you until " + new Date(entry.offered_until).toLocaleTimeString() + ".";
      if (entry?.status === "WAITING") el("waitlist-status").textContent = "You’re on the waitlist.";
    }
    renderSelection(context);
    if (focused && document.activeElement === document.body) grid.querySelector('[data-seat="' + focused + '"]')?.focus({preventScroll:true});
  } catch {
    if (generation === renderGeneration) el("availability").textContent = "Availability could not refresh.";
  } finally { loadingGrid = false; }
}

function countdown() {
  if (!state.hold) return;
  const output = el("hold-clock");
  if (!output) return;
  const seconds = Math.max(0, Math.ceil((Date.parse(state.hold.expires_at) - Date.now()) / 1000));
  output.textContent = seconds ? "Seats held for " + Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0")
    : "Your seat hold expired.";
  el("continue-payment")?.toggleAttribute("disabled", !seconds || busy);
  el("pay")?.toggleAttribute("disabled", !seconds || busy || (!configuration.demo_payment_enabled && !configuration.stripe_enabled));
}

function holdSummary() {
  const totals = state.quote;
  const face = state.hold.ticket_total_paise ?? state.hold.ticket * state.hold.seat_ids.length;
  const cost = totals ? [["Tickets", totals.tickets], ["Meal", totals.meal], ["Convenience fee", totals.fee],
    ["GST", totals.gst], ...(totals.discount ? [["Promo discount", -totals.discount]] : [])] :
    [["Tickets", face], ["Snacks", data.meals[state.meal]]];
  const total = totals?.total ?? face + data.meals[state.meal];
  return `<div class="receipt"><div class="receipt-row"><span class="receipt-label">Seats</span>
    <strong>${state.hold.seat_ids.map(id => seatLabel(id,state.hold.columns)).join(", ")}</strong></div>
    ${cost.map(([label, amount]) => `<div class="receipt-row"><span>${label}</span><strong>${rupees(amount)}</strong></div>`).join("")}
    <div class="receipt-row receipt-total"><strong>Total</strong><strong>${rupees(total)}</strong></div></div>`;
}

async function updateQuote(promo = null) {
  const id = state.hold?.order_id;
  if (!id) return;
  const quote = await api("/orders/" + id + "/quote", {method:"POST",body:{meal:state.meal,promo}});
  if (state.step === 8 && state.hold?.order_id === id) {
    state.quote = quote;
    save();
    renderPayment();
  }
}

function renderSnacks(context) {
  if (!state.hold) return go(6);
  el("step").innerHTML = `<div class="card journey-card checkout">${heading("Add something to snack on", context.title.name)}
    <p class="hold-clock" id="hold-clock"></p>
    <div class="choice-list" role="group" aria-label="Snack options">${meals.map(meal =>
      `<button type="button" class="choice" data-meal="${meal.id}" aria-pressed="${state.meal === meal.id}">
      <strong>${meal.title}</strong><small>${meal.detail}</small><small>${meal.id === "none" ? "Free" : rupees(data.meals[meal.id])}</small></button>`).join("")}</div>
    ${holdSummary()}<div class="actions-row">
    <button type="button" id="continue-payment" class="primary">Continue to payment</button>
    <button type="button" class="quiet" id="release">Release seats</button></div></div>`;
  el("step").querySelectorAll("[data-meal]").forEach(button => button.onclick = () => {
    state.meal = button.dataset.meal;
    state.quote = null;
    save();
    renderSnacks(context);
    el("step").querySelector('[data-meal="' + state.meal + '"]').focus();
  });
  el("continue-payment").onclick = () => act(async () => { go(8); await updateQuote(); });
  el("release").onclick = () => act(release);
  countdown();
}

async function release() {
  if (Date.parse(state.hold.expires_at) > Date.now()) {
    await api("/orders/" + state.hold.order_id + "/cancel", {method: "POST"});
  }
  delete state.hold;
  go(6);
}

function renderPayment() {
  if (!state.hold) return go(6);
  const stripe = (state.hold.paymentKind || (configuration.stripe_enabled ? "stripe" : "mock")) === "stripe";
  el("step").innerHTML = `<div class="card journey-card checkout">${heading("Review and pay", state.hold.description)}
    <p class="hold-clock" id="hold-clock"></p>${holdSummary()}
    ${state.hold.checkoutStarted ? "" : `<form id="promo-form" class="actions-row">
      <label>Promo code <input name="promo" maxlength="24" value="${escape(state.quote?.promo || "")}"></label>
      <button type="submit" class="subtle">Apply code</button></form>`}
    <p>${stripe ? "Payment opens in Stripe’s hosted checkout." : "Demo checkout simulates a payment. No money is charged."}</p>
    <div class="actions-row"><button id="pay" class="primary" type="button">${stripe ? "Pay securely with Stripe" : "Pay in demo"}</button>
    <button id="release" type="button" class="quiet">Release seats</button></div></div>`;
  if (el("promo-form")) el("promo-form").onsubmit = event => {
    event.preventDefault();
    const promo = new FormData(event.currentTarget).get("promo").trim();
    void act(() => updateQuote(promo || null));
  };
  el("pay").onclick = () => act(pay);
  el("release").onclick = () => act(release);
  countdown();
}

async function pay() {
  const hold = state.hold;
  const orderPath = "/orders/" + hold.order_id;
  const checkout = await api(orderPath + "/checkout", {method: "POST", key: hold.checkoutKey, body: {meal: state.meal, promo: state.quote?.promo || null}});
  hold.paymentKind = checkout.payment_kind || "mock";
  hold.checkoutStarted = true;
  save();
  if (hold.paymentKind === "stripe") {
    const link = await api(orderPath + "/payment-link", {method: "POST"});
    location.assign(link.url);
    return;
  }
  await api(orderPath + "/demo-payment", {method: "POST"});
  state.receipt = hold.order_id;
  state.receiptTitle = hold.title;
  state.receiptDescription = hold.description;
  delete state.hold;
  go(9);
}

function renderReceipt() {
  const receipt = receipts.get(state.receipt);
  const status = receipt?.status;
  let message = "Waiting for payment confirmation";
  if (status === "CONFIRMED") message = "Your booking is confirmed";
  else if (receipt?.refund_due) message = "Refund pending";
  else if (status) message = orderNames[status] || status;
  if (!receipt && !state.receipt) message = "No booking selected";
  const when = status === "CONFIRMED" ? "Your seats are booked. You can find this order in My bookings." :
    "The status below comes from your order. You can safely leave this page and check My bookings later.";
  const description = state.hold?.order_id === state.receipt ? state.hold.description : state.receiptDescription;
  const canRetry = receipt?.status === "PENDING_PAYMENT" && state.hold?.order_id === state.receipt;
  el("step").innerHTML = `<div class="card journey-card checkout">${heading(message, when)}
    ${description ? "<p>" + escape(description) + "</p>" : ""}
    ${receipt ? `<div class="receipt"><div class="receipt-row"><span>Booking</span><strong>${escape(state.receiptTitle || receipt.title || titleFor(receipt.event_id))}</strong></div>
    <div class="receipt-row"><span>Seats</span><strong>${receipt.seat_ids.map(id => seatLabel(id, receipt.column_count)).join(", ")}</strong></div>
    <div class="receipt-row"><span>Total</span><strong>${rupees(receipt.total_paise)}</strong></div></div>` : ""}
    <div class="actions-row"><button id="again" class="primary" type="button">${canRetry ? "Return to payment" : "Browse shows"}</button>
    <button id="refresh-receipt" class="subtle" type="button">Refresh status</button></div></div>`;
  el("again").onclick = () => {
    if (canRetry) return go(8);
    state = {step: 0};
    go(0);
  };
  el("refresh-receipt").onclick = () => act(refreshReceipt);
}

async function refreshReceipt() {
  if (state.step !== 9 || !state.receipt || !token) return;
  const id = state.receipt;
  const lookup = await api("/orders/" + id);
  if (state.step !== 9 || state.receipt !== id) return;
  if (lookup) {
    const previous = receipts.get(id);
    receipts.set(id, lookup);
    if (!previous || previous.status !== lookup.status || previous.refund_due !== lookup.refund_due) renderReceipt();
  }
}

function titleFor(eventId) {
  const screening = data?.screenings.find(item => item.event_id === eventId);
  return data?.titles.find(title => title.id === screening?.title_id)?.name || "Event " + eventId;
}

async function act(action) {
  if (busy) return;
  busy = true;
  el("back").disabled = true;
  const buttons = [...el("step").querySelectorAll(".actions-row button, #hold-seats")];
  buttons.forEach(button => { button.disabled = true; });
  notice();
  try { await action(); }
  catch (error) { if (token) notice(error.message, true); }
  finally {
    busy = false;
    el("back").disabled = false;
    buttons.forEach(button => { button.disabled = false; });
    if (state.step === 6 && showContext()) { renderSelection(showContext()); void refreshSeats(); }
    countdown();
    if (state.step === 9) await refreshReceipt().catch(error => notice(error.message, true));
  }
}

async function loadCatalog() {
  el("step").innerHTML = '<div class="card journey-card"><p>Loading the show calendar…</p></div>';
  try {
    data = await api("/catalog");
    if (invitedScreening && !returnedOrder) {
      const screening = data.screenings.find(show => show.event_id === invitedScreening);
      if (screening) {
        const venue = data.venues.find(v => v.id === screening.venue_id);
        state = {step: 6, city: venue.city, title: screening.title_id, venue: screening.venue_id,
          date: screening.date, time: screening.time, format: screening.format};
        save();
      }
      invitedScreening = 0;
    }
    if (returnedOrder && /^[0-9a-f-]{36}$/i.test(returnedOrder)) {
      if (state.receipt !== returnedOrder) {
        delete state.receiptTitle;
        delete state.receiptDescription;
      }
      state.receipt = returnedOrder;
      state.step = 9;
      returnedOrder = null;
      save();
    }
    if (state.step === 7 && !state.hold) state.step = 6;
    if (state.step > 0 && state.step < 8 && !state.city) state = {step: 0};
    render();
    if (state.step === 9) await refreshReceipt();
  } catch (error) {
    notice(error.message, true);
    el("step").innerHTML = '<button id="retry-catalog" type="button" class="subtle">Retry loading shows</button>';
    el("retry-catalog").onclick = loadCatalog;
  }
}

let orderFilter = "upcoming";
let ticketImageUrl;

async function attachment(path) {
  const response = await fetch(apiBase + path, {headers:{Authorization:"Bearer " + token}});
  if (!response.ok) throw new Error("This download is unavailable.");
  return URL.createObjectURL(await response.blob());
}

async function appendOrders(cursor = "") {
  const list = el("order-list");
  const nextButton = el("more-bookings");
  nextButton.hidden = true;
  const filter = orderFilter;
  try {
    const query = cursor ? "?cursor=" + encodeURIComponent(cursor) : "";
    const {value: orders, headers} = await api("/orders" + query, {withHeaders: true});
    if (filter !== orderFilter) return;
    if (!cursor) {
      list.innerHTML = `<div class="filters"><button id="current-orders" class="subtle" aria-pressed="${filter === "upcoming"}">Current</button>
        <button id="past-orders" class="subtle" aria-pressed="${filter === "past"}">Past bookings</button></div>
        <div id="ticket-detail"></div>`;
      el("current-orders").onclick = () => { orderFilter = "upcoming"; appendOrders(); };
      el("past-orders").onclick = () => { orderFilter = "past"; appendOrders(); };
    }
    const visible = orders.filter(order => Boolean(order.starts_at && Date.parse(order.starts_at) < Date.now()) === (filter === "past"));
    list.insertAdjacentHTML("beforeend", visible.map(order => `<div class="order">
      <div class="order-top"><strong>${escape(order.title || titleFor(order.event_id))}</strong>
        <span class="order-state" data-status="${escape(order.status)}">${escape(order.refund_due ? "Refund pending" : orderNames[order.status] || order.status)}</span></div>
      <small>${order.seat_ids.map(id => seatLabel(id, order.column_count)).join(", ")} · ${rupees(order.total_paise)}</small>
      ${order.status === "CONFIRMED" && !order.refund_due ? `<div class="actions-row">
        <button class="subtle order-ticket" data-order="${escape(order.id)}">View QR ticket</button>
        ${order.starts_at ? `<button class="quiet order-calendar" data-order="${escape(order.id)}">Download calendar</button>
        ${Date.parse(order.starts_at) > Date.now() ? `<button class="quiet order-refund" data-order="${escape(order.id)}">Request refund</button>` : ""}` : ""}</div>` : ""}</div>`).join(""));
    const next = headers.get("X-Next-Cursor");
    if (!cursor && !visible.length) list.insertAdjacentHTML("beforeend", "<p>No matching bookings on this page.</p>");
    nextButton.hidden = !next;
    nextButton.onclick = () => appendOrders(next);
    list.querySelectorAll("[data-order]").forEach(button => button.onclick = () => orderAction(button));
  } catch (error) { list.textContent = error.message; }
}

async function orderAction(button) {
  const path = "/orders/" + button.dataset.order;
  const detail = el("ticket-detail");
  button.disabled = true;
  try {
    if (button.classList.contains("order-ticket")) {
      const url = await attachment(path + "/ticket/qr");
      if (ticketImageUrl) URL.revokeObjectURL(ticketImageUrl);
      ticketImageUrl = url;
      const img = new Image();
      img.className = "ticket-image";
      img.alt = "Booking ticket QR code";
      img.src = url;
      detail.replaceChildren(img);
    } else if (button.classList.contains("order-calendar")) {
      const url = await attachment(path + "/calendar.ics");
      const link = document.createElement("a");
      link.href = url;
      link.download = "frontrow.ics";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } else if (confirm("Request a refund and invalidate this ticket?")) {
      await api(path + "/refund", {method:"POST"});
      await appendOrders();
      el("ticket-detail").textContent = "Refund requested. Check this booking for updates.";
    }
  } catch (error) { detail.textContent = error.message; }
  finally { button.disabled = false; }
}

function showOrders() {
  el("orders-dialog").showModal();
  el("order-list").textContent = "Loading bookings…";
  void appendOrders();
}

const adminForms = {
  venues: {fields: {id:"ID",city:"City",name:"Venue name",district:"District",layout_id:"Layout"}},
  titles: {fields: {id:"ID",name:"Title",kind:"Kind",genre:"Genre",duration_minutes:"Duration in minutes",description:"Synopsis"}},
  screenings: {fields: {event_id:"Existing screening ID (leave blank to create)",venue_id:"Venue ID",title_id:"Title ID",
    starts_at:"Start in ISO 8601 format with timezone",format:"Format",ticket_paise:"Ticket price in paise"}},
};

async function editCatalog() {
  const target = el("admin-output");
  target.replaceChildren();
  const records = await api("/admin/catalog");
  const editor = document.createElement("section");
  editor.className = "catalog-editor";
  target.after(editor);
  function form(resource, selectedIndex = "") {
    const current = records[resource][Number(selectedIndex)];
    const fields = adminForms[resource].fields;
    editor.innerHTML = `<div class="actions-row"><label>Resource
      <select id="admin-resource">${Object.keys(adminForms).map(r => `<option ${r === resource ? "selected" : ""}>${r}</option>`).join("")}</select></label>
      <label>Existing record <select id="admin-record"><option value="">Create new</option>
      ${records[resource].map((r, i) => `<option value="${i}" ${String(i) === selectedIndex ? "selected" : ""}>${escape(r.name || "Screening " + r.event_id)}</option>`).join("")}
      </select></label></div>
      <form id="admin-editor">${Object.entries(fields).map(([key,label]) => `<label>${label}<input name="${key}" value="${escape(selectedIndex ? current?.[key] : "")}" ${key === "event_id" ? "" : "required"}></label>`).join("")}
      <button class="primary">Save changes</button></form><p id="editor-message" class="notice" role="status"></p>`;
    el("admin-resource").onchange = event => form(event.target.value);
    el("admin-record").onchange = event => form(resource, event.target.value);
    el("admin-editor").onsubmit = async event => {
      event.preventDefault();
      const values = Object.fromEntries(new FormData(event.currentTarget));
      const id = values.id || values.event_id;
      delete values.id;
      delete values.event_id;
      for (const number of ["duration_minutes","ticket_paise"]) if (number in values) values[number] = Number(values[number]);
      const path = "/admin/" + resource + (id ? "/" + encodeURIComponent(id) : "");
      try {
        await api(path, {method: id ? "PUT" : "POST", body: values});
        editor.remove();
        await editCatalog();
        el("editor-message").textContent = "Changes saved.";
      } catch (error) { el("editor-message").textContent = error.message; }
    };
  }
  form("venues");
}

async function admin(path) {
  el("admin-dialog").querySelector(".catalog-editor")?.remove();
  const controls = el("admin-dialog").querySelector(".dialog-actions");
  if (!el("admin-edit-catalog")) {
    const button = document.createElement("button");
    button.id = "admin-edit-catalog";
    button.className = "subtle";
    button.textContent = "Manage catalog";
    button.onclick = () => {
      el("admin-dialog").querySelector(".catalog-editor")?.remove();
      void editCatalog().catch(error => { el("admin-output").textContent = error.message; });
    };
    controls.append(button);
  }
  try {
    const data = await api(path);
    const next = el("more-admin");
    next.hidden = !data?.next_cursor;
    next.onclick = () => admin("/admin/stats?cursor=" + encodeURIComponent(data.next_cursor));
    if (typeof data === "string") {
      el("admin-output").textContent = data.split("\n").filter(l => l.startsWith("frontrow_") || l.startsWith("booking_http_duration_seconds")).join("\n");
      return;
    }
    const stats = data.overview;
    el("admin-output").innerHTML = `<div class="receipt">
      <div class="receipt-row"><span>Net booked revenue</span><strong>${rupees(stats.revenue_paise)}</strong></div>
      <div class="receipt-row"><span>Occupied seats</span><strong>${stats.occupied_seats} of ${stats.seats}</strong></div>
      <div class="receipt-row"><span>Refunds due</span><strong>${stats.refunds_due}</strong></div>
      <div class="receipt-row"><span>Failed payments</span><strong>${stats.failed_payments}</strong></div>
      <div class="receipt-row"><span>Expired holds</span><strong>${data.hold_expiries}</strong></div>
    </div><strong>Recent orders</strong>
    <div class="order-list">${data.recent_orders.map(order =>
      `<div class="order"><strong>${escape(orderNames[order.status])}</strong><small>${escape(order.id)} · Event ${order.event_id}</small></div>`).join("")}</div>`;
  } catch (error) { el("admin-output").textContent = error.message; }
}

el("back").onclick = () => {
  if (state.step === 7) return act(release);
  if (state.step === 8 && state.hold?.checkoutStarted) return notice("Checkout has started. Finish payment or release the seats.");
  return go(Math.max(0, state.step - 1));
};
el("orders-trigger").onclick = showOrders;
el("admin-trigger").onclick = () => { el("admin-dialog").showModal(); void admin("/admin/stats"); };
el("admin-stats").onclick = () => admin("/admin/stats");
el("admin-metrics").onclick = () => admin("/metrics");
el("signout").onclick = () => setToken(null);
document.querySelectorAll("[data-close]").forEach(button => button.onclick = () => button.closest("dialog").close());

async function start() {
  try {
    [methods, configuration] = await Promise.all([api("/auth/wizard/methods"), api("/booking-options")]);
    if (authReturn === "google") {
      const result = await api("/auth/wizard/google/session", {method: "POST"});
      setToken(result.access_token);
    } else if (!jwt()) setToken(null);
    if (authReturn || returnedOrder || invitedScreening) history.replaceState({}, "", "/");
    if (token) await loadCatalog();
    else if (authReturn === "error") authNotice("Google sign-in could not be verified. Please try again.");
  } catch {
    el("identity-form").innerHTML = '<h2>Sign in</h2><p>Frontrow could not load sign-in options.</p><button type="button" class="subtle" id="retry-start">Retry</button>';
    el("retry-start").onclick = start;
  }
  setInterval(() => { if (!streamConnected) void refreshSeats(); }, 5500);
  setInterval(countdown, 1000);
  setInterval(() => { if (!document.hidden) void refreshReceipt().catch(() => {}); }, 2500);
}

void start();
