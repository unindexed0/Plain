"use strict";
(() => {
  const api = "/api/offline-notes", storageKey = "plain:offline-notes:v1", signalKey = "plain:offline-account:v1";
  const $ = id => document.getElementById(id), buttons = ["queue", "sync", "forget"].map($);
  const id = () => crypto.randomUUID().replaceAll("-", "");
  const SCOPE = /^[a-f0-9]{64}$/, ID = /^[a-f0-9]{32}$/;
  const fingerprint = async value => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",
    new TextEncoder().encode(value)))).map(x => x.toString(16).padStart(2, "0")).join("");
  const verify = n => n && ID.test(n.key) && typeof n.content === "string" && n.content.length <= 480 &&
    Number.isSafeInteger(n.revision) && n.revision > 0;
  const verifyTask = n => n && ID.test(n.key) && ID.test(n.operation) && typeof n.content === "string" &&
    n.content.length <= 480 && (n.action === "create" || n.action === "edit") &&
    Number.isSafeInteger(n.base) && n.base >= 0;
  function load() {
    try {
      const value = JSON.parse(sessionStorage.getItem(storageKey));
      if (value && SCOPE.test(value.scope) && value.notes.length <= 32 && value.notes.every(verify) &&
          value.queue.length <= 32 && value.queue.every(verifyTask) && (value.blocked === null ||
           typeof value.blocked === "string" && value.queue[0]?.operation === value.blocked)) return value;
    } catch (_) {}
    return null;
  }
  let data = load(), visible = false, busy = false, edit = null, epoch = 0;
  const state = text => $("status").textContent = text;
  function save() {
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(data));
      return true;
    } catch (_) {
      erase("Storage is unavailable. Local notes were not saved.");
      return false;
    }
  }
  function erase(message) {
    ++epoch;
    data = null; visible = false; edit = null;
    try { sessionStorage.removeItem(storageKey); } catch (_) {}
    $("note").value = "";
    state(message);
    render();
  }
  function render() {
    const form = $("compose"), list = $("records"), conflict = $("conflict");
    form.hidden = !visible || !data;
    list.replaceChildren();
    conflict.hidden = true;
    if (!visible || !data) return;
    for (const note of data.notes) {
      const item = document.createElement("li"), text = document.createElement("span"), button = document.createElement("button");
      text.textContent = note.content;
      button.type = "button";
      button.textContent = "Edit";
      button.dataset.noteKey = note.key;
      button.onclick = () => {
        edit = {key: note.key, revision: note.revision};
        $("note").value = note.content;
        $("queue").textContent = "Queue edit";
        $("note").focus();
      };
      item.append(text, button);
      list.append(item);
    }
    for (const draft of data.queue) {
      const item = document.createElement("li");
      item.textContent = "Pending: " + draft.content;
      if (draft.operation === data.blocked) item.textContent = "Needs a choice: " + draft.content;
      list.append(item);
    }
    if (data.blocked && data.queue.length) {
      const draft = data.queue[0], saved = data.notes.find(n => n.key === draft.key);
      conflict.hidden = false;
      $("mine").textContent = "My edit: " + draft.content;
      $("theirs").textContent = saved ? "Server: " + saved.content : "No available server row.";
      $("retain").disabled = !saved || draft.action !== "edit";
    }
    buttons.forEach(button => { button.disabled = busy; });
  }
  const empty = {action: "read", scope: "", operation: "", key: "", base: 0, content: ""};
  async function exchange(scope, csrf, task) {
    const response = await fetch(api, {method: "POST", credentials: "same-origin", cache: "no-store", redirect: "error",
      headers: {"X-Plain-CSRF": csrf, "Content-Type": "application/json"}, body: JSON.stringify({...task, scope})});
    if (response.status === 403 || response.status === 401) return {scope: null};
    if (response.status !== 200 && response.status !== 409) throw new Error("Sync request refused.");
    const body = await response.json();
    if (typeof body.scope !== "string" || !body.scope || !Array.isArray(body.notes) ||
        body.notes.length > 32 || !body.notes.every(verify)) throw new Error("Bad sync response.");
    return body;
  }
  async function sync(allowOffline) {
    if (busy) return;
    if (!navigator.onLine) {
      visible = Boolean(data);
      render(); state(visible ? "Offline. Changes stay queued in this tab." : "Sign in online before using offline notes.");
      return;
    }
    const current = epoch;
    busy = true; render();
    try {
      const page = await fetch("/home", {credentials: "same-origin", cache: "no-store", redirect: "error"});
      if (!page.ok) throw new Error("Sign in online to verify your account.");
      const csrf = page.headers.get("X-Plain-CSRF");
      if (!csrf) throw new Error("Account proof is unavailable.");
      const initial = await exchange("", csrf, empty);
      if (current !== epoch) return;
      if (!initial.scope) { erase("Sign in to use offline notes."); return; }
      const scope = await fingerprint(initial.scope);
      if (current !== epoch) return;
      if (data?.scope !== scope) {
        data = {scope, notes: [], queue: [], blocked: null};
        edit = null; $("note").value = "";
      }
      data.notes = initial.notes;
      visible = true;
      if (!save()) return;
      while (data.queue.length && !data.blocked) {
        const task = data.queue[0];
        const result = await exchange(initial.scope, csrf, task);
        if (current !== epoch) return;
        if (result.scope !== initial.scope) { erase("Account changed. Prior drafts were forgotten."); return; }
        data.notes = result.notes;
        if (result.result === "conflict") data.blocked = task.operation;
        else if (result.result === "applied") data.queue.shift();
        else throw new Error("Save was not confirmed.");
        if (!save()) return;
      }
      state(data.blocked ? "Choose which version to keep." : "All notes synced.");
    } catch (_) {
      if (current !== epoch) return;
      // An online identity failure must not unlock a previously hidden account.
      if (allowOffline && !navigator.onLine) visible = Boolean(data);
      state(visible ? "Not synced. Changes remain queued." : "Reconnect online to verify the account.");
    } finally {
      busy = false;
      render();
    }
  }
  $("compose").onsubmit = event => {
    event.preventDefault();
    if (!visible || !data || busy || data.queue.length >= 32) return;
    const content = $("note").value.trim();
    if (!content || [...content].length > 240) return;
    const entry = edit;
    if (entry && data.queue.some(draft => draft.key === entry.key)) {
      state("Sync the pending edit before editing this row again.");
      return;
    }
    data.queue.push({action: entry ? "edit" : "create", key: entry?.key || id(), base: entry?.revision || 0,
      operation: id(), content});
    if (!save()) return;
    edit = null;
    $("note").value = "";
    $("queue").textContent = "Queue note";
    render(); $("note").focus();
    if (navigator.onLine) sync(false);
    else state("Offline. Change queued.");
  };
  $("sync").onclick = () => sync(false);
  $("forget").onclick = () => { erase("Local drafts forgotten."); sync(false); };
  $("account").onclick = () => erase("Account navigation. Local drafts forgotten.");
  $("discard").onclick = () => {
    if (busy || !data?.blocked) return;
    data.queue.shift(); data.blocked = null;
    if (save()) sync(false);
  };
  $("retain").onclick = () => {
    if (busy || !data?.blocked) return;
    const draft = data.queue[0], saved = data.notes.find(n => n.key === draft.key);
    if (!saved || draft.action !== "edit") return;
    draft.base = saved.revision; draft.operation = id(); data.blocked = null;
    if (save()) sync(false);
  };
  window.addEventListener("online", () => sync(false));
  window.addEventListener("offline", () => { if (visible) state("Offline. Changes remain queued."); });
  window.addEventListener("focus", () => {
    if (!navigator.onLine) return;
    if (!busy) {
      visible = false;
      render();
      sync(false);
    }
  });
  window.addEventListener("storage", event => { if (event.key === signalKey) erase("Account changed. Local drafts forgotten."); });
  try { localStorage.setItem("plain:offline-enabled:v1", "1"); } catch (_) {}
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("./sw.js").catch(() => {});
  sync(true);
})();
