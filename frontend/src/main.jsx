import { useEffect } from "react";
import { createRoot } from "react-dom/client";

function Header() {
  return <header className="site-header">
    <div className="shell nav">
      <a className="brand" href="/" aria-label="Frontrow home">
        <img src="/static/frontrow.svg" alt="" />frontrow<span>.</span>
      </a>
      <nav aria-label="Account">
        <button id="orders-trigger" className="quiet" type="button" hidden>My bookings</button>
        <button id="admin-trigger" className="quiet" type="button" hidden>Admin</button>
        <button id="signout" className="subtle" type="button" hidden>Sign out</button>
      </nav>
    </div>
  </header>;
}

function BookingScreens() {
  return <main className="shell" id="main">
    <section id="identity" className="identity" aria-labelledby="identity-title">
      <div className="identity-art">
        <div><h1 id="identity-title">The best seat in the house.</h1>
          <p>Find films and live shows, choose your view, and plan your night out.</p></div>
      </div>
      <div className="identity-form" id="identity-form" aria-live="polite"><p>Loading sign-in…</p></div>
    </section>
    <section id="journey" hidden>
      <div className="journey-head">
        <button id="back" type="button" className="quiet">← Back</button>
        <ol id="progress" aria-label="Booking progress"></ol>
      </div>
      <div id="step"></div>
      <p id="notice" className="notice" role="status"></p>
    </section>
  </main>;
}

function Close({ label }) {
  return <button className="icon-button" data-close type="button" aria-label={label}>×</button>;
}

function Dialogs() {
  return <>
    <dialog id="orders-dialog" aria-labelledby="orders-title">
      <div className="dialog-head"><h2 id="orders-title">My bookings</h2><Close label="Close bookings" /></div>
      <div id="order-list" className="order-list"></div>
      <button id="more-bookings" type="button" className="subtle" hidden>More bookings</button>
    </dialog>
    <dialog id="admin-dialog" aria-labelledby="admin-title">
      <div className="dialog-head"><h2 id="admin-title">Admin</h2><Close label="Close admin" /></div>
      <div className="dialog-actions">
        <button id="admin-stats" type="button" className="subtle">Bookings and failures</button>
        <button id="admin-metrics" type="button" className="quiet">Latency metrics</button>
      </div>
      <pre id="admin-output" aria-live="polite"></pre>
      <button id="more-admin" type="button" className="subtle" hidden>Older orders</button>
    </dialog>
  </>;
}

function App() {
  useEffect(() => {
    // Mount the shared booking controller after React creates its DOM targets.
    const controller = document.createElement("script");
    controller.src = "/static/frontrow.js";
    document.head.appendChild(controller);
    return () => controller.remove();
  }, []);
  return <><Header /><BookingScreens /><Dialogs /></>;
}

createRoot(document.getElementById("root")).render(<App />);
