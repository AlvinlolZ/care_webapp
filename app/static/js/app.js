// Small progressive enhancements. Loaded as an external file so the
// Content-Security-Policy can forbid all inline scripts (XSS hardening).
document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll("select[data-autosubmit]").forEach(function (s) {
    s.addEventListener("change", function () { s.form.submit(); });
  });
  document.querySelectorAll("form[data-confirm]").forEach(function (f) {
    f.addEventListener("submit", function (e) {
      if (!window.confirm(f.getAttribute("data-confirm"))) e.preventDefault();
    });
  });
  document.querySelectorAll("[data-print]").forEach(function (b) {
    b.addEventListener("click", function () { window.print(); });
  });
  var me = document.querySelector("input[data-toggle-me]");
  if (me) {
    var box = document.querySelector(".me-fields");
    var sync = function () { box.classList.toggle("hidden", me.checked); };
    me.addEventListener("change", sync); sync();
  }
  initSailing(document.querySelector("[data-sailing]"));
  initSearch(document.querySelector("form[data-search]"));
});

function each(root, sel, fn) { Array.prototype.forEach.call(root.querySelectorAll(sel), fn); }

// Sailing page: switching room type and picking rooms happen in the browser.
// The server already sent every room for the trip; the links stay as the no-JS
// fallback, and the review step re-checks that the rooms are still free.
function initSailing(box) {
  if (!box) return;
  var guests = +box.dataset.guests;
  var base = "adults=" + box.dataset.adults + "&children=" + box.dataset.children;
  var sel = box.querySelector(".type-row.sel");
  var type = sel ? sel.dataset.typeRow : "";
  var picked = [];
  each(box, "a.room.picked", function (r) { picked.push(r.dataset.room); });

  function render() {
    each(box, "[data-type-row]", function (row) {
      var on = row.dataset.typeRow === type, btn = row.querySelector("[data-pick-type]");
      row.classList.toggle("sel", on);
      btn.className = "btn btn-sm " + (on ? "btn-primary" : "btn-outline");
      btn.textContent = on ? "Selected" : "Select";
      if (on) box.querySelector("[data-type-title]").textContent = row.dataset.typeName;
    });
    var beds = 0, names = [];
    each(box, ".room[data-type]", function (r) { r.hidden = r.dataset.type !== type; });
    each(box, "a.room[data-room]", function (r) {
      var on = picked.indexOf(r.dataset.room) >= 0, st = r.querySelector("[data-room-state]");
      r.classList.toggle("picked", on);
      st.className = on ? "blue" : "ok";
      st.textContent = on ? "Selected ✓" : "Available";
    });
    picked.forEach(function (n) {
      var r = box.querySelector('a.room[data-room="' + n + '"]');
      beds += +r.dataset.beds;
      names.push("Room " + n + " (" + r.dataset.typeName + ")");
    });
    box.querySelector("[data-sum-rooms]").textContent = names.length ? names.join(", ") : "No rooms selected";
    var cap = box.querySelector("[data-sum-capacity]");
    cap.className = beds >= guests ? "ok" : "warn";
    cap.textContent = Math.min(beds, guests) + " of " + guests + " guest spaces covered" +
      (picked.length > guests ? " · more rooms than guests" : "");
    var ready = picked.length > 0 && beds >= guests && picked.length <= guests;
    var go = box.querySelector("[data-continue]");
    go.className = "btn " + (ready ? "btn-primary" : "btn-disabled");
    if (ready) go.removeAttribute("aria-disabled"); else go.setAttribute("aria-disabled", "true");
    go.href = "/book/" + box.dataset.trip + "?" + base + "&rooms=" + picked.join(",");
    history.replaceState(null, "", "?" + base + "&type=" + type + "&rooms=" + picked.join(","));
  }

  box.addEventListener("click", function (e) {
    var t = e.target.closest("[data-pick-type]"), r = e.target.closest("a.room[data-room]");
    if (t) {
      e.preventDefault();
      type = t.dataset.pickType;
      render();
      document.getElementById("rooms").scrollIntoView({ behavior: "smooth" });
    } else if (r) {
      e.preventDefault();
      var i = picked.indexOf(r.dataset.room);
      if (i >= 0) picked.splice(i, 1); else picked.push(r.dataset.room);
      render();
    }
  });
}

// Search page: the server sends every upcoming sailing; filters just show/hide
// rows. Same rules as home() in routes_customer.py. Submitting still works without JS.
function initSearch(form) {
  if (!form) return;
  var list = document.querySelector(".list-card");
  function clamp(v, d, lo, hi) { v = parseInt(v, 10); return isNaN(v) ? d : Math.min(hi, Math.max(lo, v)); }

  function apply() {
    var f = new FormData(form);
    var frm = f.get("frm") || "", to = f.get("to") || "", month = f.get("month") || "", kind = f.get("kind") || "any";
    var a = clamp(f.get("adults"), 2, 1, 8), c = clamp(f.get("children"), 0, 0, 8), guests = a + c, n = 0;
    each(list, "article[data-trip-id]", function (t) {
      var d = t.dataset;
      var match = (!frm || d.from === frm) && (!to || d.to === to) && (!month || d.month === month) &&
                  (kind === "any" || d.kind === kind);
      t.hidden = !match;
      if (match) t.querySelector("[data-trip-num]").textContent = ++n;
      var fits = +d.beds >= guests;
      each(t, "[data-fits]", function (x) { x.hidden = !fits; });
      each(t, "[data-nofit]", function (x) { x.hidden = fits; });
      t.querySelector("a[data-fits]").href = "/sailing/" + d.tripId + "?adults=" + a + "&children=" + c;
    });
    form.querySelector("[data-match-count]").textContent = n + " sailing" + (n === 1 ? "" : "s") + " match";
    list.querySelector("[data-found-count]").textContent = n;
    list.querySelector("[data-empty]").hidden = n > 0;
    each(document, "[data-guest-count]", function (x) { x.textContent = guests; });
    each(form, "label.radio", function (l) { l.classList.toggle("on", l.querySelector("input").checked); });
    each(list, "[data-port-tab]", function (p) {
      p.classList.toggle("on", p.dataset.portTab === frm);
      p.href = "/?" + (p.dataset.portTab ? "frm=" + p.dataset.portTab + "&" : "") + "adults=" + a + "&children=" + c;
    });
    var qs = new URLSearchParams();
    [["frm", frm], ["to", to], ["month", month], ["kind", kind === "any" ? "" : kind]].forEach(function (p) {
      if (p[1]) qs.set(p[0], p[1]);
    });
    qs.set("adults", a); qs.set("children", c);
    history.replaceState(null, "", "/?" + qs);
  }

  form.addEventListener("change", apply);
  form.addEventListener("input", apply);
  form.addEventListener("submit", function (e) { e.preventDefault(); apply(); });
  list.addEventListener("click", function (e) {
    var p = e.target.closest("[data-port-tab]");
    if (!p) return;
    e.preventDefault();
    form.elements.frm.value = p.dataset.portTab;
    apply();
  });
}
