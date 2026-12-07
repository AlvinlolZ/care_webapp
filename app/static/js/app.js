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
});
