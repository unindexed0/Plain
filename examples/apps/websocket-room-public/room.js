"use strict";
const statusLine = document.querySelector("#status");
const form = document.querySelector("#send");
const message = document.querySelector("#message");
const button = document.querySelector("#submit");
const messages = document.querySelector("#messages");
const mark = (kind, value) => {
    const item = document.createElement("li");
    item.dataset.kind = kind;
    item.textContent = value;
    messages.append(item);
    if (messages.children.length > 64) messages.firstElementChild.remove();
};
(async () => {
    const response = await fetch("/home", {cache: "no-store"});
    const csrf = response.headers.get("X-Plain-CSRF");
    if (!response.ok || !csrf) throw new Error("No visitor session");
    const endpoint = new URL("/ws/updates", location.href);
    endpoint.protocol = "ws:";
    const ws = new WebSocket(endpoint, ["plain.live", "plain.csrf." + csrf]);
    ws.addEventListener("open", () => {
        statusLine.textContent = "Connected";
        button.disabled = false;
    });
    ws.addEventListener("message", event => mark("received", event.data));
    ws.addEventListener("close", () => {
        statusLine.textContent = "Disconnected";
        button.disabled = true;
    });
    form.addEventListener("submit", event => {
        event.preventDefault();
        if (ws.readyState !== WebSocket.OPEN) return;
        if (new TextEncoder().encode(message.value).length > 1024 || ws.bufferedAmount > 8192) return;
        ws.send(message.value);
        mark("sent", message.value);
        message.value = "";
    });
})().catch(() => { statusLine.textContent = "Connection unavailable"; });
