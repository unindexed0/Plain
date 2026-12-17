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
  // Localization is opt-in through the authored stylesheet. The catalog and HTML fallbacks are application data.
  var localize = (function () {
    var path = getComputedStyle(document.documentElement).getPropertyValue("--plain-catalog").trim();
    if (!/^"\/[a-zA-Z0-9/_-]+\.json"$/.test(path) && !/^'\/[a-zA-Z0-9/_-]+\.json'$/.test(path)) return function () {};
    path = path.slice(1, -1);
    if (path.startsWith("//")) return function () {};
    var messages, locale = "en", nodes = new WeakMap();
    var own = function (o, k) {
      return o && typeof o == "object" && Object.prototype.hasOwnProperty.call(o, k) ? o[k] : undefined;
    };
    var localeMap = {en: "en-US", ru: "ru-RU"};
    var formatDate = function (value, code) {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
      var date = new Date(value + "T00:00:00Z");
      if (!Number.isFinite(date.valueOf()) || date.toISOString().slice(0, 10) !== value) return null;
      return new Intl.DateTimeFormat(code, {timeZone: "UTC", dateStyle: "medium"}).format(date);
    };
    var render = function () {
      if (!messages) return;
      document.documentElement.lang = locale;
      var code = localeMap[locale];
      document.querySelectorAll("main :is(h1,h2,p,strong,span,b,small,figcaption,button,a),nav.bar a").forEach(function (el) {
        var style = getComputedStyle(el);
        var key = style.getPropertyValue("--plain-message").trim();
        var kind = style.getPropertyValue("--plain-format").trim();
        if (!/^[a-z][a-z0-9_-]*$/.test(key) && !["number", "date"].includes(kind)) return;
        var leaf = nodes.get(el);
        if (!leaf) {
          var text = Array.from(el.childNodes).filter(function (n) { return n.nodeType === 3 && n.data.trim(); });
          if (text.length !== 1) return;
          leaf = {node: text[0], raw: text[0].data};
          nodes.set(el, leaf);
        }
        var value = leaf.raw.trim(), replacement = null;
        if (kind === "date") replacement = formatDate(value, code);
        else if (kind === "number" || kind === "count") {
          if (/^-?\d+(?:\.\d+)?$/.test(value) && Number.isFinite(Number(value))) {
            var n = Number(value);
            if (kind === "number") replacement = new Intl.NumberFormat(code).format(n);
            else if (Number.isSafeInteger(n) && n >= 0) {
              for (var language of [locale, "en"]) {
                var entry = own(own(messages, language), key);
                var category = new Intl.PluralRules(localeMap[language]).select(n);
                var form = own(entry, category);
                if (typeof form !== "string") form = own(entry, "other");
                if (typeof form === "string") {
                  replacement = form.replaceAll("{count}", new Intl.NumberFormat(localeMap[language]).format(n));
                  break;
                }
              }
            }
          }
        } else {
          var translated = own(own(messages, locale), key);
          if (typeof translated !== "string") translated = own(own(messages, "en"), key);
          if (typeof translated === "string") replacement = translated;
        }
        leaf.node.data = replacement === null ? leaf.raw : replacement;
      });
    };
    fetch(path, {credentials: "same-origin", redirect: "error"}).then(function (r) {
      if (!r.ok) throw Error("Catalog unavailable");
      return r.json();
    }).then(function (data) {
      if (![own(data, "en"), own(data, "ru")].every(function (v) { return v && typeof v == "object" && !Array.isArray(v); })) return;
      messages = data;
      try { if (localStorage.getItem("plain-locale:" + path) === "ru") locale = "ru"; } catch (_) {}
      var chooser = document.createElement("select");
      chooser.setAttribute("aria-label", "Language");
      chooser.id = "plain-language";
      for (var item of [["en", "English"], ["ru", "\u0420\u0443\u0441\u0441\u043a\u0438\u0439"]]) {
        var option = new Option(item[1], item[0]);
        option.lang = item[0];
        chooser.add(option);
      }
      chooser.value = locale;
      chooser.addEventListener("change", function () {
        locale = chooser.value === "ru" ? "ru" : "en";
        try { localStorage.setItem("plain-locale:" + path, locale); } catch (_) {}
        render();
      });
      document.body.insertBefore(chooser, document.querySelector("main"));
      render();
    }).catch(function () {});
    return render;
  })();
  var outside = function (d, e) {
    var r = d.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  // What each screen needs once it is shown: on the first page and again after every screen that comes without loading.
  // An authored board supplies lanes, unique card keys, a revision and a CSRF-protected move rule.
  // A declared local bundle may enhance keyed pickers, never replace their event transport.
  var adapters = new Map(), mounted = new Map();
  var componentSlug = /^[a-z][a-z0-9-]{0,47}$/;
  var componentProps = function (picker, select) {
    var label = select.closest("label");
    return Object.freeze({
      key: picker.dataset.keyedPicker,
      label: label?.firstChild?.textContent.trim() || "",
      value: picker.dataset.pickerCommitted ?? select.value,
      options: Object.freeze(Array.from(select.options, function (v) { return v.value; }))
    });
  };
  var mountComponents = function () {
    if (!adapters.size) return;
    document.querySelectorAll("main [data-keyed-picker]").forEach(function (picker) {
      var adapter = adapters.get(picker.dataset.pickerEvent);
      var select = picker.querySelector("select"), button = picker.querySelector("button[data-picker-save]");
      if (!adapter || mounted.has(picker) || !select || !button) return;
      var host = document.createElement("div");
      host.className = "plain-component";
      picker.prepend(host);
      var active = true, hooks;
      var choose = function (value) {
        if (!active || !host.isConnected || button.getAttribute("aria-disabled") == "true"
            || !componentProps(picker, select).options.includes(value)) return false;
        select.value = value;
        select.dispatchEvent(new Event("change", {bubbles: true}));
        button.click();
        return true;
      };
      try {
        hooks = adapter(host, componentProps(picker, select), choose);
        if (!hooks || typeof hooks.update !== "function" || typeof hooks.dispose !== "function") throw new Error("A component needs update and dispose.");
      } catch (error) {
        active = false;
        host.remove();
        console.error(error);
        return;
      }
      mounted.set(picker, {
        update: function () { hooks.update(componentProps(picker, select)); },
        dispose: function () {
          active = false;
          try { hooks.dispose(); } finally { host.remove(); }
        }
      });
    });
  };
  var unmountComponents = function () {
    mounted.forEach(function (part) {
      try { part.dispose(); } catch (error) { console.error(error); }
    });
    mounted.clear();
  };
  if (document.head.querySelector("script[data-plain-components]")) {
    window.PlainKeyedComponents = Object.freeze({
      register: function (event, adapter) {
        if (typeof event !== "string" || !componentSlug.test(event) || typeof adapter !== "function" || adapters.has(event))
          throw new Error("Register one component per keyed event.");
        adapters.set(event, adapter);
        mountComponents();
      }
    });
    window.addEventListener("pagehide", unmountComponents);
    window.addEventListener("pageshow", function (event) { if (event.persisted) mountComponents(); });
  }
  var reorderBoard, reorderDraft, reorderPending = false;
  var clearReorder = function () {
    if (!reorderDraft) return;
    reorderDraft.handle.removeAttribute("aria-pressed");
    reorderDraft = null;
    reorderBoard.root.querySelectorAll("[data-reorder-edge]").forEach(function (el) { delete el.dataset.reorderEdge; });
  };
  var setupReorder = function () {
    if (typeof getComputedStyle !== "function") return;
    reorderDraft = null;
    reorderBoard = null;
    var roots = Array.from(document.querySelectorAll("main .cols")).filter(function (root) {
      return /^[a-z][a-z0-9-]{0,47}$/.test(getComputedStyle(root).getPropertyValue("--plain-reorder").trim());
    });
    if (roots.length !== 1) return;
    var root = roots[0], event = getComputedStyle(root).getPropertyValue("--plain-reorder").trim();
    var revision = root.querySelector(":scope > .stat b"), form = root.closest("form");
    var token = form && form.querySelector('input[name="_csrf"]');
    if (!revision || !/^\d{1,12}$/.test(revision.textContent.trim()) || !token) return;
    var lanes = [], ids = new Set(), keys = new Set(), cards = [];
    for (var lane of root.querySelectorAll(":scope > details.fold")) {
      var id = getComputedStyle(lane).getPropertyValue("--plain-reorder-lane").trim();
      if (!/^[a-z][a-z0-9-]{0,47}$/.test(id) || ids.has(id)) return;
      ids.add(id);
      var body = lane.querySelector(":scope > .fold-body");
      if (!body) return;
      var record = {id: id, fold: lane, body: body, cards: []};
      lanes.push(record);
      for (var item of body.querySelectorAll(":scope > .card:not(a)")) {
        var strong = item.querySelector(":scope > strong"), key = strong && strong.textContent.trim();
        if (!key || key.length > 128 || keys.has(key)) return;
        keys.add(key);
        var card = {node: item, key: key, lane: record, position: record.cards.length + 1};
        record.cards.push(card);
        cards.push(card);
      }
    }
    if (lanes.length < 2 || !cards.length) return;
    var announce = document.createElement("output");
    announce.className = "reorder-status";
    announce.setAttribute("role", "status");
    root.after(announce);
    reorderBoard = {root: root, route: "/__plain_move/" + event, revision: revision.textContent.trim(),
      lanes: lanes, cards: cards, announce: announce, token: token.value};
    lanes.forEach(function (lane) {
      lane.fold.open = true;
      lane.body.dataset.reorderLane = lane.id;
    });
    cards.forEach(function (card) {
      var handle = document.createElement("button");
      handle.type = "button";
      handle.className = "reorder-handle";
      handle.textContent = "Move";
      handle.setAttribute("aria-label", "Move " + card.key);
      card.node.append(handle);
      card.handle = handle;
    });
  };
  var reorderChoices = function (lane) {
    return lane.cards.filter(function (card) { return card !== reorderDraft.card; });
  };
  var reorderPaint = function () {
    var d = reorderDraft, options = reorderChoices(d.lane);
    reorderBoard.root.querySelectorAll("[data-reorder-edge]").forEach(function (el) { delete el.dataset.reorderEdge; });
    if (options[d.slot]) options[d.slot].node.dataset.reorderEdge = "before";
    else if (options.length) options[options.length - 1].node.dataset.reorderEdge = "after";
    else d.lane.body.dataset.reorderEdge = "empty";
    reorderBoard.announce.textContent = d.card.key + ": " + d.lane.id + ", position " + (d.slot + 1) + ".";
  };
  var reorderStart = function (card) {
    reorderDraft = {handle: card.handle, card: card, lane: card.lane, slot: card.position - 1};
    card.handle.setAttribute("aria-pressed", "true");
    reorderPaint();
  };
  var reorderSend = function () {
    var d = reorderDraft, board = reorderBoard;
    clearReorder();
    if (d.card.lane === d.lane && d.card.position === d.slot + 1) {
      board.announce.textContent = "Card not moved.";
      return;
    }
    reorderPending = true;
    var url = location.href;
    var body = new URLSearchParams({key: d.card.key, source: d.card.lane.id, source_position: d.card.position,
      target: d.lane.id, target_position: d.slot + 1, revision: board.revision});
    fetch(board.route, {method: "POST", credentials: "same-origin", redirect: "error", body: body,
      headers: {"X-Plain-CSRF": board.token}}).then(function (reply) {
      if (!reply.ok || !board.root.isConnected || location.href !== url) throw Error("Move refused");
      return fetch(url, {credentials: "same-origin", headers: {"Accept": "text/html"}});
    }).then(function (next) {
      if (!next.ok || !board.root.isConnected || location.href !== url) throw Error("Board unavailable");
      return next.text().then(function (html) {
        if (!show(html, next.url, "reorder", null, function () {
          if (!reorderBoard) return;
          var card = reorderBoard.cards.find(function (item) { return item.key === d.card.key; });
          if (card) card.handle.focus({preventScroll: true});
          reorderBoard.announce.textContent = "Card moved to " + d.lane.id + ", position " + (d.slot + 1) + ".";
        })) throw Error("Board unavailable");
      });
    }).catch(function () {
      if (board.root.isConnected) {
        board.announce.textContent = "Move could not be confirmed. Reload the board before retrying.";
        d.handle.focus();
      }
    }).finally(function () {
      reorderPending = false;
      if (typeof catchUp === "function") setTimeout(catchUp, 0);
    });
  };
  var reorderCard = function (target) {
    return reorderBoard && reorderBoard.cards.find(function (card) { return card.handle === target; });
  };
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && reorderDraft) {
      e.preventDefault();
      var handle = reorderDraft.handle;
      clearReorder();
      handle.focus();
      reorderBoard.announce.textContent = "Move canceled.";
      return;
    }
    var card = reorderCard(e.target);
    if (!card || reorderPending || (reorderDraft && reorderDraft.pointer !== undefined)) return;
    if (e.key === " " || e.key === "Enter") {
      e.preventDefault();
      if (!reorderDraft) reorderStart(card);
      else if (reorderDraft.card === card) reorderSend();
    } else if (reorderDraft && ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) {
      e.preventDefault();
      var d = reorderDraft;
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        var index = reorderBoard.lanes.indexOf(d.lane) + (e.key === "ArrowLeft" ? -1 : 1);
        if (reorderBoard.lanes[index]) d.lane = reorderBoard.lanes[index];
      } else d.slot += e.key === "ArrowUp" ? -1 : 1;
      d.slot = Math.max(0, Math.min(d.slot, reorderChoices(d.lane).length));
      reorderPaint();
    } else if (reorderDraft && e.key === "Tab") clearReorder();
  });
  document.addEventListener("pointerdown", function (e) {
    var card = reorderCard(e.target);
    if (!card || reorderPending || reorderDraft || !e.isPrimary || e.button !== 0) return;
    e.preventDefault();
    card.handle.focus();
    reorderStart(card);
    reorderDraft.pointer = e.pointerId;
    card.handle.setPointerCapture(e.pointerId);
  });
  var reorderPoint = function (e) {
    var d = reorderDraft, over = document.elementFromPoint(e.clientX, e.clientY);
    if (!over) return false;
    var lane = reorderBoard.lanes.find(function (list) { return list.fold.contains(over); });
    if (!lane) return false;
    d.lane = lane;
    d.slot = reorderChoices(lane).filter(function (card) {
      var rect = card.node.getBoundingClientRect();
      return e.clientY > rect.top + rect.height / 2;
    }).length;
    return true;
  };
  document.addEventListener("pointermove", function (e) {
    if (reorderDraft && reorderDraft.pointer === e.pointerId && reorderPoint(e)) reorderPaint();
  });
  document.addEventListener("pointerup", function (e) {
    if (!reorderDraft || reorderDraft.pointer !== e.pointerId) return;
    if (reorderPoint(e)) reorderSend();
    else clearReorder();
  });
  function reorderPointerCanceled(e) {
    if (reorderDraft && reorderDraft.pointer === e.pointerId) clearReorder();
  }
  document.addEventListener("pointercancel", reorderPointerCanceled);
  document.addEventListener("lostpointercapture", reorderPointerCanceled);
  var repeatVisibility = function () {
    document.querySelectorAll('fieldset[data-repeat-controller]').forEach(function (group) {
      var picker = group.form.elements.namedItem(group.dataset.repeatController);
      group.disabled = group.hidden = !picker || picker.value !== group.dataset.repeatWhen;
      if (group.hidden) group.querySelectorAll('[aria-invalid=true]').forEach(function (box) {
        box.removeAttribute('aria-invalid');
        var message = document.getElementById(box.getAttribute('aria-describedby'));
        if (message) message.textContent = '';
      });
    });
  };
  document.addEventListener('change', function (event) {
    if (event.target.tagName === 'SELECT') repeatVisibility();
  });
  var routeMaps = function () {
    document.querySelectorAll("[data-route-map]").forEach(function (section) {
      var visual = section.querySelector("[data-route-visual]"), note = section.querySelector("[data-route-note]");
      if (!visual.hidden || !note.hidden) return;
      var points = [], invalid = [];
      var coord = function (word, limit) {
        word = word.replace(/^[ \t\r\n]+|[ \t\r\n]+$/g, "");
        if (word.length > 64) return null;
        if (!/^[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)$/.test(word)) return null;
        var n = Number(word);
        return Number.isFinite(n) && Math.abs(n) <= limit ? n : null;
      };
      section.querySelectorAll("ol > li").forEach(function (li) {
        var lat = coord(li.dataset.lat, 90), lon = coord(li.dataset.lon, 180), link = li.querySelector("a");
        if (lat === null || lon === null) invalid.push(link.textContent);
        else points.push({lat: lat, lon: lon, link: link});
      });
      if (invalid.length || !points.length) {
        note.textContent = "Invalid route coordinates for " + invalid.join(", ") +
          ". Latitude must be -90 to 90 and longitude -180 to 180. Use the route stops below.";
        note.hidden = false;
        return;
      }
      if (!document.createElementNS) return;
      var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"),
          line = document.createElementNS(svg.namespaceURI, "polyline");
      var lats = points.map(function (p) { return p.lat; }), lons = points.map(function (p) { return p.lon; });
      var minLat = Math.min.apply(null,lats), maxLat = Math.max.apply(null,lats);
      var minLon = Math.min.apply(null,lons), maxLon = Math.max.apply(null,lons);
      var scale = function (n, min, max) { return min == max ? 50 : 14 + 72 * (n - min) / (max - min); };
      svg.setAttribute("viewBox", "0 0 100 100");
      svg.setAttribute("preserveAspectRatio", "none");
      svg.setAttribute("aria-hidden", "true");
      visual.append(svg);
      var route = [];
      points.forEach(function (point) {
        var x = scale(point.lon,minLon,maxLon), y = 100-scale(point.lat,minLat,maxLat);
        route.push(x+","+y);
        var marker = point.link.cloneNode(true);
        marker.className = "route-marker";
        marker.style.left = x+"%";
        marker.style.top = y+"%";
        visual.append(marker);
      });
      line.setAttribute("points", route.join(" "));
      svg.append(line);
      visual.hidden = false;
    });
  };
  var start = function () {
  routeMaps();
    repeatVisibility();
    document.querySelectorAll('[data-repeat-refresh]').forEach(function (button) { button.hidden = true; });
  // Tables: a click on a column's title sorts by it (again: the other way); a search box when there are more than 5 rows.
  document.querySelectorAll("[data-table]").forEach(function (box) {
    var table = box.querySelector("table"), list = !table;
    var body = list ? box.querySelector("ul") : table.tBodies[0];
    var rows = [].slice.call(list ? body.children : body.rows);
    if (list) rows.forEach(function (row) { row.cells = row.children; });
    var heads = [].slice.call((list ? box.querySelector(".list-heads").children : table.tHead.rows[0].cells)), by = -1, dir = 1;
    var data = box.querySelector('script[type="application/x-plain-rows"],noscript[data-plain-records]');
    var refresh;
    if (data) {
      // Only server-rendered table cells occur in the inert block. Keep their HTML
      // as strings, not detached DOM nodes. Keys live for this screen snapshot.
      var decode = function (s) {
        return s.replace(/<[^>]+>/g, "").replace(/&lt;/g, "<").replace(/&gt;/g, ">")
          .replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&");
      };
      rows = data.textContent.trim().split(/\s*(?=<(?:tr|li)[ >])/).map(function (html, index) {
        var cells = [], key = html.match(/class="row-link" href="([^"]*)"/);
        html.replace(list ? /<span( class="num")?>([\s\S]*?)<\/span>/g : /<td( class="num")?>([\s\S]*?)<\/td>/g, function (_, num, content) {
          cells.push({className: num ? "num" : "", textContent: decode(content)});
        });
        return {key: key ? key[1] : String(index), html: html, cells: cells, textContent: decode(html)};
      });
      data.remove();
      var pane = body.parentNode;
      if (!list) pane = table.parentNode;
      var visible = rows, selected = null, height = 52;
      pane.classList.add("windowed");
      pane.tabIndex = 0;
      pane.setAttribute("aria-label", (list ? "List" : "Table") + ". Use arrow keys to select an item.");
      var pad = function () {
        var tr = list ? body.appendChild(document.createElement("li")) : body.insertRow();
        tr.setAttribute("aria-hidden", "true");
        if (!list) tr.insertCell().colSpan = heads.length;
        return tr;
      };
      var before = pad(), after = pad(), mounted = new Map();
      var paint = function () {
        var first = Math.max(0, Math.floor(pane.scrollTop / height) - 4);
        var end = Math.min(visible.length, Math.ceil((pane.scrollTop + pane.clientHeight) / height) + 4);
        var wanted = new Set(visible.slice(first, end));
        mounted.forEach(function (node, row) {
          if (!wanted.has(row)) {
            if (node.contains(document.activeElement)) pane.focus({preventScroll:true});
            node.remove();
            mounted.delete(row);
          }
        });
        (list ? before : before.cells[0]).style.height = first * height + "px";
        (list ? after : after.cells[0]).style.height = (visible.length - end) * height + "px";
        var next = after;
        for (var j = end - 1; j >= first; j--) {
          var row = visible[j], node = mounted.get(row);
          if (!node) {
            next.insertAdjacentHTML("beforebegin", row.html);
            node = next.previousElementSibling;
            mounted.set(row, node);
          } else if (node.nextElementSibling !== next) body.insertBefore(node, next);
          if (list) {
            node.setAttribute("aria-posinset", j + 1);
            node.setAttribute("aria-setsize", visible.length);
            node.dataset.selected = row.key === selected;
          } else {
            node.setAttribute("aria-rowindex", j + 2);
            node.setAttribute("aria-selected", row.key === selected);
          }
          next = node;
        }
      };
      var reveal = function (index) {
        pane.scrollTop = Math.max(0, index * height - pane.clientHeight / 2);
        paint();
      };
      refresh = function () {
        visible = rows.filter(function (r) { return !r.hidden; });
        if (!list) table.setAttribute("aria-rowcount", visible.length + 1);
        paint();
        reveal(visible.findIndex(function (r) { return r.key === selected; }));
      };
      var select = function (e) {
        var tr = e.target.closest(list ? "li[aria-posinset]" : "tr[aria-rowindex]");
        if (!tr) return;
        selected = visible[(list ? Number(tr.getAttribute("aria-posinset")) - 1 : Number(tr.getAttribute("aria-rowindex")) - 2)].key;
        paint();
      };
      body.addEventListener("click", select);
      body.addEventListener("focusin", select);
      pane.addEventListener("keydown", function (e) {
        if (e.target !== pane && !body.contains(e.target)) return;
        if (!visible.length || e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
        e.preventDefault();
        var old = visible.findIndex(function (r) { return r.key === selected; });
        var index = Math.max(0, Math.min(visible.length - 1, old + (e.key === "ArrowDown" ? 1 : -1)));
        selected = visible[index].key;
        reveal(index);
        var link = mounted.get(visible[index]).querySelector("a");
        if (link) link.focus({preventScroll:true});
      });
      pane.addEventListener("scroll", paint);
      new ResizeObserver(paint).observe(pane);
      refresh();
    }
    var value = function (row, i) {
      var cell = row.cells[i];
      return cell.className == "num" ? parseFloat(cell.textContent.replace(/,/g, "")) : cell.textContent.toLowerCase();
    };
    heads.forEach(function (th, i) {
      if (rows.length && rows.every(function (r) { return r.cells[i].className == "num"; })) th.className = "num";
      th.querySelector("button").addEventListener("click", function () {
        dir = by == i ? -dir : 1;
        by = i;
        heads.forEach(function (h) { h.removeAttribute(list ? "data-sort" : "aria-sort"); });
        th.setAttribute(list ? "data-sort" : "aria-sort", dir == 1 ? "ascending" : "descending");
        rows.sort(function (a, b) {
          var x = value(a, i), y = value(b, i);
          if (typeof x != typeof y) return typeof x == "number" ? -dir : dir;
          return (x < y ? -1 : x > y ? 1 : 0) * dir;
        });
        if (refresh) refresh();
        else rows.forEach(function (r) { body.appendChild(r); });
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
        if (refresh) refresh();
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
  setupReorder();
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
    if (d.matching) {
      var other = box.form.elements.namedItem(d.matching);
      if (!other || other.value !== v) return d.matchingMessage;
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
      if (box && !box.matches(":disabled") && mark(box) && !wrong) wrong = box;
    });
    if (wrong) {
      e.preventDefault();
      e.stopPropagation();
      wrong.focus();
    }
  }, true);
  document.addEventListener("input", function (e) {
    if (e.target.getAttribute && (e.target.getAttribute("aria-invalid") || e.target.dataset.matching && e.target.value)) mark(e.target);
    if (e.target.form) e.target.form.querySelectorAll("[data-matching]").forEach(function (box) {
      if (box.dataset.matching === e.target.name && (box.value || box.hasAttribute("aria-invalid"))) mark(box);
    });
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
  // Only patch an otherwise identical response. Validate everything before touching the DOM.
  var flatBadge = function (node) {
    return node.nodeType == 1 && node.localName == "b" && node.className == "badge" &&
      node.hasAttribute("data-v") && !node.children.length &&
      Array.from(node.attributes).every(function (a) { return ["class", "data-v", "style"].includes(a.name); });
  };
  var badgePresence = function (old, incoming, changes) {
    // The generated top-level screen form lays individual components out as blocks.
    // Its indentation nodes do not form part of the component sequence.
    if (!old.matches("main > form") || !incoming.matches("main > form")) return false;
    var children = function (parent) {
      return Array.from(parent.childNodes).filter(function (node) {
        return node.nodeType != 3 || /[^\t\n\r ]/.test(node.textContent);
      });
    };
    var before = children(old), after = children(incoming);
    if (Math.abs(after.length - before.length) != 1) return false;
    var insert = after.length > before.length, longer = insert ? after : before, shorter = insert ? before : after;
    var matches = longer.map(function (node, index) { return flatBadge(node) &&
      shorter.every(function (part, i) { return part.isEqualNode(longer[i < index ? i : i + 1]); }) ? index : -1;
    }).filter(function (index) { return index >= 0; });
    if (matches.length != 1) return false;
    var index = matches[0];
    changes.push({parent: old, node: longer[index], insert: insert, before: before[index] || null});
    return true;
  };
  var motion = function (badge, frames) {
    return badge.animate && !matchMedia("(prefers-reduced-motion: reduce)").matches ?
      badge.animate(frames, {duration: 160, easing: "ease-out"}) : null;
  };
  var leaveBadge = function (badge) {
    // The real badge leaves the tree immediately. An inert visual copy fades only in normal motion.
    if (badge.animate && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      var box = badge.getBoundingClientRect(), ghost = badge.cloneNode(true);
      ghost.setAttribute("aria-hidden", "true");
      ghost.setAttribute("inert", "");
      ghost.setAttribute("data-badge-exit", "");
      Object.assign(ghost.style, {position: "fixed", left: box.left + "px", top: box.top + "px",
        width: box.width + "px", height: box.height + "px", margin: "0", pointerEvents: "none"});
      document.body.append(ghost);
      var effect = motion(ghost, [{opacity: 1}, {opacity: 0}]);
      if (effect) effect.finished.then(function () { ghost.remove(); }, function () { ghost.remove(); });
      else ghost.remove();
    }
    badge.remove();
  };
  var badgeChanges = function (old, incoming, changes) {
    if (old.isEqualNode(incoming)) return true;
    if (old.nodeType != 1 || incoming.nodeType != 1 || old.localName != incoming.localName) return false;
    var badge = flatBadge(old) && flatBadge(incoming);
    var attrs = function (el) {
      return Array.from(el.attributes).filter(function (a) { return !badge || (a.name != "style" && a.name != "data-v"); });
    };
    var before = attrs(old), after = attrs(incoming);
    if (before.length != after.length || before.some(function (a) { return incoming.getAttribute(a.name) !== a.value; })) return false;
    if (badge) {
      changes.push([old, incoming]);
      return true;
    }
    if (old.childNodes.length != incoming.childNodes.length) return badgePresence(old, incoming, changes);
    return Array.from(old.childNodes).every(function (node, i) { return badgeChanges(node, incoming.childNodes[i], changes); });
  };
  var updateBadges = function (page, main) {
    if (getComputedStyle(document.documentElement).getPropertyValue("--plain-badge-motion").trim() != "1") return false;
    var current = document.querySelector("main"), nav = document.querySelector("nav.bar"),
        next = page.querySelector("nav.bar"), changes = [];
    if (document.title != page.title || document.body.className != page.body.className ||
        Boolean(nav) != Boolean(next) || (nav && !nav.isEqualNode(next))) return false;
    if (Array.from(current.querySelectorAll("input.search")).some(function (box) { return box.value; })) return false;
    // start() installs this client-only attribute on every form.
    main.querySelectorAll("form").forEach(function (form) { form.noValidate = true; });
    var styles = Array.from(document.head.querySelectorAll("style")), sent = page.head.querySelectorAll("style");
    if (styles.length != sent.length || styles.some(function (style, i) { return style.textContent != sent[i].textContent; }) ||
        !badgeChanges(current, main, changes) || !changes.length) return false;
    changes.forEach(function (pair) {
      if (pair.parent) {
        if (pair.insert) {
          var added = document.adoptNode(pair.node);
          pair.parent.insertBefore(added, pair.before);
          motion(added, [{opacity: 0}, {opacity: 1}]);
        } else leaveBadge(pair.node);
        return;
      }
      var badge = pair[0], style = pair[1].getAttribute("style");
      badge.textContent = pair[1].textContent;
      badge.setAttribute("data-v", pair[1].getAttribute("data-v"));
      if (style === null) badge.removeAttribute("style");
      else badge.setAttribute("style", style);
      motion(badge, [{opacity: 0.55}, {opacity: 1}]);
    });
    if (page.body.dataset.live) document.body.dataset.live = page.body.dataset.live;
    return true;
  };
  var manifestOn = function (page) { return page.querySelector("template[data-plain-manifest]"); };
  var storeManifest = function (value) {
    var node = manifestOn(document);
    if (!value) { if (node) node.remove(); return; }
    if (!node) node = document.body.appendChild(document.createElement("template"));
    node.dataset.plainManifest = value;
  };
  var show = function (html, url, how, focus, after) {
    // DOMParser disables scripting. Keep authored table and roster fallback rows inert on soft navigation too.
    html = html.replace(/<noscript data-plain-records>([\s\S]*?)<\/noscript>/g, function (_, rows) {
      return '<script type="application/x-plain-rows">' + rows + '</' + 'script>';
    });
    var page = new DOMParser().parseFromString(html, "text/html"), main = page.querySelector("main");
    if (!main || !page.querySelector("main > form")) return false;
    var same = url.split("#")[0] == location.href.split("#")[0];
    var received = manifestOn(page);
    if (same && how != "pop" && updateBadges(page, main)) {
      storeManifest(received && received.dataset.plainManifest);
      if (focus && document.activeElement == document.body) {
        var retained = Array.from(document.querySelectorAll("main button[formaction]")).find(function (button) {
          return button.getAttribute("formaction") == focus;
        });
        if (retained) retained.focus({preventScroll: true});
      }
      if (after) after();
      return true;
    }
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
      var focusedCard = same && how == "live" && reorderCard(document.activeElement);
      var oldAnnouncement = focusedCard && reorderBoard.announce.textContent;
      unmountComponents();
      document.querySelector("main").replaceWith(document.adoptNode(main));
      storeManifest(received && received.dataset.plainManifest);
      typed = false;
      var nav = document.querySelector("nav.bar"), next = page.querySelector("nav.bar");
      if (nav && next) nav.replaceWith(document.adoptNode(next));
      else if (nav) nav.remove();
      else if (next) document.body.insertBefore(document.adoptNode(next), main.nextSibling);
      start();
      setupReorder();
      mountComponents();
      localize();
      var wrong = main.querySelector("[aria-invalid=true]");
      if (wrong) {
        if (!wrong.closest("dialog")) wrong.focus();
      } else if (!same) {
        var h = main.querySelector("h1") || main;
        h.tabIndex = -1;
        h.focus({preventScroll: true});
      } else if (focusedCard && reorderBoard) {
        var restored = reorderBoard.cards.find(function (card) { return card.key === focusedCard.key; });
        if (restored) restored.handle.focus({preventScroll: true});
        reorderBoard.announce.textContent = oldAnnouncement;
      } else if (focus) {
        var again = main.querySelector('button[formaction="' + focus + '"]');
        if (again) again.focus({preventScroll: true});
      }
      if (after) after();
      if (how == "pop") window.scrollTo(0, (history.state && history.state.y) || 0);
      else if (!same) window.scrollTo(0, 0);
    };
    if (document.startViewTransition && !same) document.startViewTransition(change);
    else change();
    return true;
  };
  var go = function (url, how, form, button, liveVersion) {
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
        if (how == "live" && busy()) {
          behind = behind || liveVersion;
          fullNeeded = true;
          return;
        }
        var type = r.headers.get("Content-Type") || "";
        if (r.ok && type.indexOf("text/html") == 0 && show(html, r.url, how, button && button.getAttribute("formaction"))) return;
        if (how == "live") return;
        if (!form) return location.assign(r.url);
        unmountComponents();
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
    var selected = select.value, key = picker.dataset.keyedPicker;
    var display = picker.querySelector("[data-picker-display]");
    var confirmed = display ? display.textContent : "";
    if (display) {
      picker.setAttribute("data-picker-pending", "");
      display.textContent = selected;
      out.textContent = "Saving\u2026";
    }
    var data = new URLSearchParams({key: key, value: selected});
    var restore = function (reason) {
      if (!picker.isConnected) return;
      if (display) {
        display.textContent = confirmed;
        if (select.value == selected) select.value = confirmed;
        pickerDraft(picker, select);
      }
      out.textContent = reason;
    };
    fetch("/__plain_picker/" + picker.dataset.pickerEvent, {method: "POST", credentials: "same-origin", redirect: "error",
      headers: {"X-Plain-CSRF": token.value}, body: data}).then(async function (reply) {
      if (!picker.isConnected) return;
      if (!display) {
        if (reply.ok) {
          picker.dataset.pickerCommitted = selected;
          pickerDraft(picker, select);
        var component = mounted.get(picker);
        if (component) {
          try { component.update(); } catch (error) { console.error(error); }
        }
        }
        out.textContent = reply.ok ? "Choice saved." : "Choice not saved.";
        return;
      }
      var answer = (reply.headers.get("Content-Type") || "").startsWith("application/json") ? await reply.json() : null;
      if (!picker.isConnected) return;
      var valid = answer && answer.reference === key && typeof answer.confirmed === "string" &&
        Array.from(select.options).some(function (option) { return option.value === answer.confirmed; });
      if (!reply.ok) {
        if (reply.status == 409 && valid) {
          confirmed = answer.confirmed;
          picker.dataset.pickerCommitted = confirmed;
        }
        var reason = answer && answer.reference === key && typeof answer.reason === "string" ? answer.reason.trim().slice(0, 240) : "";
        restore(reason || "Choice not saved.");
        return;
      }
      if (!valid) {
        throw new Error("Cannot reconcile picker.");
      }
      picker.dataset.pickerCommitted = answer.confirmed;
      display.textContent = answer.confirmed;
      if (select.value == selected) select.value = answer.confirmed;
      pickerDraft(picker, select);
      out.textContent = "Choice saved.";
    }).catch(function () {
      restore(display ? "Could not confirm the choice. Reload to check the server." : "Choice not saved.");
    }).finally(function () {
      button.removeAttribute("aria-disabled");
      picker.removeAttribute("data-picker-pending");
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
    if (["/tap/sign-in", "/tap/sign-out", "/tap/create-account"].includes(url)) {
      try {
        if (localStorage.getItem("plain:offline-enabled:v1") === "1") {
          sessionStorage.removeItem("plain:offline-notes:v1");
          localStorage.setItem("plain:offline-account:v1", String(Date.now()) + ":" + Math.random());
        }
      } catch (_) {}
    }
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
    return reorderDraft || reorderPending || typed || document.body.hasAttribute("aria-busy") || document.querySelector("dialog[open], [data-picker-dirty], [data-picker-pending]") ||
      (a && a.closest && a.closest("[data-keyed-picker]")) ||
      (a && a.closest && a.closest("main") && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName));
  };
  var pending = false, fullNeeded = false;
  var validateManifest = function (s) {
    return typeof s == "string" && s.length <= 800 &&
      /^[a-f0-9]{64}(;[a-z][a-z0-9-]{0,23}=[a-f0-9]{64}){1,8}$/.test(s);
  };
  var applyFragments = function (payload, original) {
    if (!payload || !/^\d{1,31}$/.test(payload.version) || !validateManifest(payload.manifest) ||
        !Array.isArray(payload.changes)) return false;
    var old = original.split(";"), next = payload.manifest.split(";");
    if (old.length != next.length || old[0] !== next[0]) return false;
    var commit = [], k = 0;
    for (var i = 1; i < old.length; i++) {
      var entry = next[i].split("="), id = entry[0];
      if (!old[i].startsWith(id + "=")) return false;
      var host = document.querySelectorAll('main [data-plain-fragment="' + id + '"]');
      if (host.length !== 1) return false;
      if (old[i] === next[i]) continue;
      var change = payload.changes[k++];
      if (!change || change.id !== id || change.hash !== entry[1] ||
          typeof change.html !== "string" || change.html.length > 16384) return false;
      var part = document.createElement("template");
      part.innerHTML = change.html;
      if (part.content.querySelector("script, form, input, select, button, textarea, iframe, a, template, [tabindex]")) return false;
      commit.push([host[0], part.content]);
    }
    if (k !== payload.changes.length) return false;
    var x = window.scrollX, y = window.scrollY;
    commit.forEach(function (item) { item[0].replaceChildren(item[1]); });
    localize();
    if (window.scrollX !== x || window.scrollY !== y) window.scrollTo(x, y);
    storeManifest(payload.manifest);
    document.body.dataset.live = payload.version;
    return true;
  };
  var catchUp = function () {
    if (!behind || pending) return;
    if (behind === document.body.dataset.live) { behind = false; fullNeeded = false; return; }
    var marker = manifestOn(document), manifest = marker && marker.dataset.plainManifest;
    if (!fullNeeded && validateManifest(manifest) && !document.body.hasAttribute("aria-busy")) {
      pending = true;
      var seen = behind, mine = turn;
      fetch(location.href, {credentials: "same-origin", headers: {"X-Plain-Fragments": manifest}}).then(function (r) {
        if (!r.ok || r.redirected || (r.headers.get("Content-Type") || "") !== "application/vnd.plain.fragments+json")
          return null;
        return r.json();
      }).then(function (data) {
        if (mine !== turn) return;
        if (data && applyFragments(data, manifest)) {
          if (behind === seen || behind === data.version) behind = false;
        } else fullNeeded = true;
      }).catch(function () { if (mine === turn) fullNeeded = true; }).finally(function () {
        pending = false;
        if (mine === turn) catchUp();
      });
      return;
    }
    if (busy()) return;
    var version = behind;
    behind = false;
    fullNeeded = false;
    go(location.href, "live", null, null, version);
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
    behind = e.data;
    catchUp();
  });
})();
