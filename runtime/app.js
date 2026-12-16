// What a Plain app does in the browser. Every screen works without it; with it, screens are better.
// This file is the only copy: plainc/values.py reads it and tools/make_app_files.py puts it into runtime/web.c,
// both without comment lines and indentation, so the interpreter and native programs send the same page.
// Write it so that taking out comment lines and indentation changes nothing: no comment after code on a line.
(function () {
  var zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (zone && zone.length <= 200 && /^[A-Za-z0-9_+\/-]+$/.test(zone)) {
    var zoneCookie = "plain_tz=" + zone;
    if (!document.cookie.split(/;\s*/).includes(zoneCookie)) {
      document.cookie = zoneCookie + "; Path=/; SameSite=Lax" + (location.protocol == "https:" ? "; Secure" : "");
      if (zone != "UTC" && document.getElementById("plain-zone-needed") && document.cookie.split(/;\s*/).includes(zoneCookie)) {
        location.reload();
        return;
      }
    }
  }
  var outside = function (d, e) {
    var r = d.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  // What each screen needs once it is shown: on the first page and again after every screen that comes without loading.
  var start = function () {
  // Tables: a click on a column's title sorts by it (again: the other way); a search box when there are more than 5 rows.
  document.querySelectorAll("[data-table]").forEach(function (box) {
    var table = box.querySelector("table"), body = table.tBodies[0], rows = [].slice.call(body.rows);
    var heads = [].slice.call(table.tHead.rows[0].cells), by = -1, dir = 1;
    var value = function (row, i) {
      var cell = row.cells[i];
      return cell.className == "num" ? parseFloat(cell.textContent.replace(/,/g, "")) : cell.textContent.toLowerCase();
    };
    heads.forEach(function (th, i) {
      if (rows.length && rows.every(function (r) { return r.cells[i].className == "num"; })) th.className = "num";
      th.querySelector("button").addEventListener("click", function () {
        dir = by == i ? -dir : 1;
        by = i;
        heads.forEach(function (h) { h.removeAttribute("aria-sort"); });
        th.setAttribute("aria-sort", dir == 1 ? "ascending" : "descending");
        rows.sort(function (a, b) {
          var x = value(a, i), y = value(b, i);
          if (typeof x != typeof y) return typeof x == "number" ? -dir : dir;
          return (x < y ? -1 : x > y ? 1 : 0) * dir;
        });
        rows.forEach(function (r) { body.appendChild(r); });
      });
    });
    var search = box.querySelector(".search"), none = box.querySelector(".none");
    if (rows.length > 5) {
      search.hidden = false;
      search.addEventListener("keydown", function (e) { if (e.key == "Enter") e.preventDefault(); });
      search.addEventListener("input", function () {
        var words = search.value.toLowerCase().trim(), shown = 0;
        rows.forEach(function (r) {
          r.hidden = words != "" && r.textContent.toLowerCase().indexOf(words) < 0;
          if (!r.hidden) shown++;
        });
        none.hidden = shown > 0;
      });
    }
  });
  // Tabs: a click or the arrow keys pick one; the choice is kept while the visitor stays (also after a tap).
  document.querySelectorAll(".tabs").forEach(function (box, n) {
    var tabs = [].slice.call(box.querySelector(".tablist").children);
    var panels = [].slice.call(box.children).filter(function (c) { return c.getAttribute("role") == "tabpanel"; });
    var key = "tab " + location.pathname + " " + n;
    var pick = function (i, focus) {
      tabs.forEach(function (t, j) {
        t.setAttribute("aria-selected", i == j ? "true" : "false");
        t.tabIndex = i == j ? 0 : -1;
        panels[j].hidden = i != j;
      });
      if (focus) tabs[i].focus();
      try { sessionStorage.setItem(key, i); } catch (e) {}
    };
    tabs.forEach(function (t, i) {
      t.id = "tab-" + n + "-" + i;
      panels[i].id = "panel-" + n + "-" + i;
      panels[i].tabIndex = 0;
      t.setAttribute("aria-controls", panels[i].id);
      panels[i].setAttribute("aria-labelledby", t.id);
      t.addEventListener("click", function () { pick(i); });
      t.addEventListener("keydown", function (e) {
        var to = {ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1}[e.key];
        if (to === undefined) return;
        e.preventDefault();
        pick((to + tabs.length) % tabs.length, true);
      });
    });
    var kept = null;
    try { kept = sessionStorage.getItem(key); } catch (e) {}
    if (kept !== null && tabs[+kept]) pick(+kept);
  });
  // Dialogs: the button before a dialog opens it; Close, Escape or a click outside it closes it. A dialog with a wrong
  // box in it (the program found it) opens by itself.
  document.querySelectorAll("dialog.dialog").forEach(function (d) {
    d.previousElementSibling.addEventListener("click", function () { d.showModal(); });
    d.querySelector(".close").addEventListener("click", function () { d.close(); });
    d.addEventListener("click", function (e) { if (e.target == d && outside(d, e)) d.close(); });
    var wrong = d.querySelector("[aria-invalid=true]");
    if (wrong) {
      d.showModal();
      wrong.focus();
    }
  });
  document.querySelectorAll("form").forEach(function (f) { f.noValidate = true; });
  // A popup is said by screen readers through one region that stays on the page, a moment after the screen comes:
  // text that is already there when a page loads is not said.
  var said = document.getElementById("said"), pop = document.querySelector(".popup");
  if (!said) {
    said = document.body.appendChild(document.createElement("div"));
    said.id = "said";
    said.className = "sr";
    said.setAttribute("role", "status");
  }
  if (pop) {
    pop.removeAttribute("role");
    pop.setAttribute("aria-hidden", "true");
    setTimeout(function () { said.textContent = pop.textContent; }, 300);
  } else said.textContent = "";
  };
  start();
  // Boxes that check themselves: a tap checks the boxes it uses (data-checks) before it is sent. A wrong box gets
  // its message under it, and the message goes as soon as the box is right. The program checks them again.
  var problem = function (box) {
    var d = box.dataset, v = box.value, bad = box.validity && box.validity.badInput;
    if (d.number && bad) return d.number;
    if (d.required && v == "") return d.required;
    if (v == "") return "";
    if (d.like) {
      try {
        if (!new RegExp("^(?:" + d.like + ")$").test(v)) return d.likeMessage;
      } catch (e) {}
    }
    if (d.range) {
      var lo = box.getAttribute("min") || box.getAttribute("minlength");
      var hi = box.getAttribute("max") || box.getAttribute("maxlength");
      var x = box.type == "number" ? parseFloat(v) : v.length;
      if (x < +lo || x > +hi) return d.range;
    }
    return "";
  };
  var mark = function (box) {
    var said = problem(box), m = document.getElementById(box.getAttribute("aria-describedby"));
    if (said) box.setAttribute("aria-invalid", "true");
    else box.removeAttribute("aria-invalid");
    if (m) m.textContent = said;
    return said;
  };
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("button[data-checks]"), wrong = null;
    if (!b) return;
    b.dataset.checks.split(" ").forEach(function (name) {
      var box = b.form.elements[name];
      if (box && mark(box) && !wrong) wrong = box;
    });
    if (wrong) {
      e.preventDefault();
      e.stopPropagation();
      wrong.focus();
    }
  }, true);
  document.addEventListener("input", function (e) {
    if (e.target.getAttribute && e.target.getAttribute("aria-invalid")) mark(e.target);
  });
  // Asking first (ask "..." first): the question in a dialog; only its second button sends the form.
  var ask = null, asking = null;
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("button[data-ask]");
    if (!b || b.dataset.asked) return;
    e.preventDefault();
    if (!ask) {
      ask = document.createElement("dialog");
      ask.className = "dialog ask";
      ask.setAttribute("role", "alertdialog");
      ask.appendChild(document.createElement("p")).id = "ask-text";
      ask.setAttribute("aria-describedby", "ask-text");
      var row = ask.appendChild(document.createElement("div")), no = document.createElement("button");
      row.className = "actions";
      no.type = "button";
      no.className = "quiet";
      no.textContent = "Cancel";
      no.addEventListener("click", function () { ask.close(); });
      row.appendChild(no);
      var yes = row.appendChild(document.createElement("button"));
      yes.type = "button";
      yes.addEventListener("click", function () {
        ask.close();
        asking.dataset.asked = "1";
        asking.click();
        delete asking.dataset.asked;
      });
      ask.addEventListener("click", function (e) { if (e.target == ask && outside(ask, e)) ask.close(); });
      document.body.appendChild(ask);
    }
    asking = b;
    ask.querySelector("p").textContent = b.dataset.ask;
    ask.querySelector(".actions button:last-child").textContent = b.textContent;
    ask.showModal();
    ask.querySelector(".quiet").focus();
  });
  // Screens that come without loading: a link to another screen and a tap ask for the next screen in the background,
  // and only the screen changes (a short fade where the browser can, none when the visitor asks for less motion).
  // A thin bar shows while it takes longer than a moment. The address, Back and Forward work as with pages; whatever
  // can't be shown this way (a file, an error, no network) is loaded the ordinary way.
  if (!window.fetch || !window.DOMParser || !history.pushState) return;
  history.scrollRestoration = "manual";
  var bar = document.createElement("div"), fill = bar.appendChild(document.createElement("i")), timer = 0, turn = 0;
  bar.className = "loading";
  bar.setAttribute("aria-hidden", "true");
  document.body.appendChild(bar);
  var loading = function (on) {
    clearInterval(timer);
    if (on) {
      var x = 0;
      fill.style.transition = "none";
      fill.style.transform = "scaleX(0)";
      timer = setInterval(function () {
        x = x ? x + (0.9 - x) * 0.15 : 0.1;
        fill.style.transition = "";
        fill.style.transform = "scaleX(" + x + ")";
        bar.className = "loading on";
      }, 150);
    } else if (bar.className == "loading on") {
      fill.style.transform = "scaleX(1)";
      bar.className = "loading done";
    }
  };
  var screen = function (url) {
    var a = document.createElement("a");
    a.href = url;
    return a.origin == location.origin && !/\.[a-z0-9]+$/i.test(a.pathname) && a.pathname.indexOf("/tap/") != 0;
  };
  var keep = function () {
    history.replaceState({y: window.scrollY}, "");
  };
  var show = function (html, url, how, focus) {
    var page = new DOMParser().parseFromString(html, "text/html"), main = page.querySelector("main");
    if (!main || !page.querySelector("main > form")) return false;
    var same = url.split("#")[0] == location.href.split("#")[0];
    var change = function () {
      if (how == "push" && !same) history.pushState({y: 0}, "", url);
      if (how != "pop" && same) history.replaceState(history.state, "", url);
      document.title = page.title;
      document.body.className = page.body.className;
      if (page.body.dataset.live) document.body.dataset.live = page.body.dataset.live;
      var styles = document.head.querySelectorAll("style"), sent = page.head.querySelectorAll("style");
      for (var i = 0; i < styles.length && i < sent.length; i++) {
        if (styles[i].textContent != sent[i].textContent) styles[i].textContent = sent[i].textContent;
      }
      document.querySelector("main").replaceWith(document.adoptNode(main));
      typed = false;
      var nav = document.querySelector("nav.bar"), next = page.querySelector("nav.bar");
      if (nav && next) nav.replaceWith(document.adoptNode(next));
      else if (nav) nav.remove();
      else if (next) document.body.insertBefore(document.adoptNode(next), main.nextSibling);
      start();
      var wrong = main.querySelector("[aria-invalid=true]");
      if (wrong) {
        if (!wrong.closest("dialog")) wrong.focus();
      } else if (!same) {
        var h = main.querySelector("h1") || main;
        h.tabIndex = -1;
        h.focus({preventScroll: true});
      } else if (focus) {
        var again = main.querySelector('button[formaction="' + focus + '"]');
        if (again) again.focus({preventScroll: true});
      }
      if (how == "pop") window.scrollTo(0, (history.state && history.state.y) || 0);
      else if (!same) window.scrollTo(0, 0);
    };
    if (document.startViewTransition && !same) document.startViewTransition(change);
    else change();
    return true;
  };
  var go = function (url, how, form, button) {
    var mine = ++turn, ask = {headers: {"Accept": "text/html"}, credentials: "same-origin"};
    if (form) {
      ask.method = "POST";
      var data = new FormData(form);
      var token = data.get("_csrf");
      if (token) ask.headers["X-Plain-CSRF"] = token;
      if (form.enctype == "multipart/form-data") ask.body = data;
      else {
        ask.body = new URLSearchParams(data);
        ask.headers["Content-Type"] = "application/x-www-form-urlencoded";
      }
    }
    if (how != "pop") keep();
    if (how != "live") loading(true);
    document.body.setAttribute("aria-busy", "true");
    if (button) button.disabled = true;
    var done = function () {
      if (mine != turn) return false;
      loading(false);
      document.body.removeAttribute("aria-busy");
      if (button) button.disabled = false;
      return true;
    };
    fetch(url, ask).then(function (r) {
      return r.text().then(function (html) {
        if (!done()) return;
        var type = r.headers.get("Content-Type") || "";
        if (r.ok && type.indexOf("text/html") == 0 && show(html, r.url, how, button && button.getAttribute("formaction"))) return;
        if (how == "live") return;
        if (!form) return location.assign(r.url);
        document.open();
        document.write(html);
        document.close();
      });
    }).catch(function () {
      if (!done() || how == "live") return;
      if (!form) return location.assign(url);
      form.action = url;
      HTMLFormElement.prototype.submit.call(form);
    });
  };
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a[href]");
    if (!a || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    if (a.target || a.hasAttribute("download") || !screen(a.href)) return;
    if (a.pathname == location.pathname && a.search == location.search && a.hash) return;
    e.preventDefault();
    go(a.href, "push");
  });
  function pickerDraft(picker, select) {
    var original = select.querySelector("option[selected]") || select.options[0];
    var committed = picker.dataset.pickerCommitted ?? original.value;
    picker.toggleAttribute("data-picker-dirty", select.value != committed);
  }
  document.addEventListener("change", function (event) {
    var picker = event.target.closest && event.target.closest("[data-keyed-picker]");
    if (picker && event.target.matches("select")) pickerDraft(picker, event.target);
  });
  document.addEventListener("click", function (event) {
    var button = event.target.closest && event.target.closest("button[data-picker-save]");
    if (!button || button.getAttribute("aria-disabled") == "true") return;
    var picker = button.closest("[data-keyed-picker]");
    if (!picker || !/^[a-z][a-z0-9-]{0,47}$/.test(picker.dataset.pickerEvent || "")) return;
    var select = picker.querySelector("select"), out = picker.querySelector("output");
    var form = picker.closest("form"), token = form && form.querySelector('input[name="_csrf"]');
    if (!token || !select || !out) return;
    button.setAttribute("aria-disabled", "true");
    var selected = select.value;
    var data = new URLSearchParams({key: picker.dataset.keyedPicker, value: selected});
    fetch("/__plain_picker/" + picker.dataset.pickerEvent, {method: "POST", credentials: "same-origin", redirect: "error",
      headers: {"X-Plain-CSRF": token.value}, body: data}).then(function (reply) {
      if (reply.ok) {
        picker.dataset.pickerCommitted = selected;
        pickerDraft(picker, select);
      }
      out.textContent = reply.ok ? "Choice saved." : "Choice not saved.";
    }).catch(function () {
      out.textContent = "Choice not saved.";
    }).finally(function () {
      button.removeAttribute("aria-disabled");
    });
  });
  var pressed = null;
  document.addEventListener("click", function (e) {
    pressed = e.target.closest && e.target.closest("button[type=submit]");
  }, true);
  document.addEventListener("submit", function (e) {
    var form = e.target, button = e.submitter || pressed;
    var url = (button && button.getAttribute("formaction")) || form.getAttribute("action");
    if (e.defaultPrevented || form.method != "post" || !url) return;
    e.preventDefault();
    for (var box of form.querySelectorAll("input[data-file-limit]")) {
      var file = box.files[0], allowed = box.accept.split(",");
      box.setCustomValidity(!file ? "" : file.size > +box.dataset.fileLimit ? "The uploaded file is too large." :
        allowed.some(function (ext) { return file.name.toLowerCase().endsWith(ext); }) ? "" :
        "The uploaded file is not one of the allowed kinds.");
      if (!box.reportValidity()) return;
    }
    go(new URL(url, location.href).href, "push", form, button);
  });
  document.addEventListener("change", function (e) {
    if (e.target.matches("input[data-file-limit]")) e.target.setCustomValidity("");
  });
  window.addEventListener("popstate", function () {
    go(location.href, "pop");
  });
  // Live: when what every visitor shares changes (another visitor's tap, work on a schedule), the screen comes
  // again. Not while someone is typing, choosing or reading a dialog: then it comes when they are done.
  if (!window.EventSource || !document.body.dataset.live) return;
  var behind = false, typed = false;
  var busy = function () {
    var a = document.activeElement;
    return typed || document.body.hasAttribute("aria-busy") || document.querySelector("dialog[open], [data-picker-dirty]") ||
      (a && a.closest && a.closest("[data-keyed-picker]")) ||
      (a && a.closest && a.closest("main") && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName));
  };
  var catchUp = function () {
    if (!behind || busy()) return;
    behind = false;
    go(location.href, "live");
  };
  document.addEventListener("input", function (e) {
    if (e.target.closest && !e.target.closest("[data-keyed-picker]") &&
        e.target.closest("main form") && e.target.type != "search") typed = true;
  });
  document.addEventListener("submit", function () { typed = false; }, true);
  document.addEventListener("focusout", function () { setTimeout(catchUp, 0); });
  document.addEventListener("close", function () { setTimeout(catchUp, 0); }, true);
  new EventSource("/events").addEventListener("message", function (e) {
    if (e.data == document.body.dataset.live) return;
    behind = true;
    catchUp();
  });
})();
