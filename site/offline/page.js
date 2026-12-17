"use strict";
const byId = (id) => document.getElementById(id);
const buttons = [byId("check"), byId("explain"), byId("run")];
const source = byId("source"), status = byId("status"), output = byId("output"), stop = byId("stop");
const MAX_MS = 10000;
let workerUrl, compiler, active = null;

function controls(ready, busy) {
  for (const button of buttons) button.disabled = !ready || busy;
  stop.disabled = !busy;
}

function finish(job, message, suffix = "") {
  if (!job || job !== active) return;
  active = null;
  clearTimeout(job.timer);
  job.worker.terminate();
  output.textContent += suffix;
  status.textContent = message;
  controls(true, false);
}

function start(mode) {
  if (!compiler || active) return;
  if (source.value.length > 8192) {
    status.textContent = "The offline editor accepts at most 8192 UTF-8 bytes.";
    return;
  }
  output.textContent = "";
  let worker;
  try {
    worker = new Worker(workerUrl);
  } catch {
    status.textContent = "The local worker could not start.";
    return;
  }
  const job = { worker, timer: null };
  active = job;
  controls(true, true);
  status.textContent = ["Checking…", "Reading…", "Compiling…"][mode];
  worker.onmessage = ({ data }) => {
    if (active !== job) return;
    if (data.running) status.textContent = "Running…";
    if (data.out) output.textContent += data.out;
    if (data.error) finish(job, "Stopped with a problem.", data.error + "\n");
    else if (data.done) finish(job, mode === 2 ? "Finished." : "Ready.", data.done === true ? "" : data.done);
  };
  worker.onerror = (event) => {
    event.preventDefault();
    finish(job, "The local worker failed.");
  };
  job.timer = setTimeout(() => finish(job, "Time limit reached.", "\n(stopped after 10 seconds)\n"), MAX_MS);
  worker.postMessage({ compiler, source: source.value, mode });
}

buttons.forEach((button, index) => button.addEventListener("click", () => start(index)));
stop.addEventListener("click", () => finish(active, "Stopped.", "\n(stopped)\n"));

(async () => {
  try {
    // Both assets arrive before Ready. Creating another worker never loads a URL from the server.
    const packed = globalThis.plainOfflineAssets;
    if (!packed) throw new Error("Build the offline assets first.");
    workerUrl = URL.createObjectURL(new Blob([packed.worker], {type: "text/javascript"}));
    const wasm = Uint8Array.from(atob(packed.wasm), (c) => c.charCodeAt(0));
    compiler = await WebAssembly.compile(wasm);
    if (WebAssembly.Module.imports(compiler).length !== 0) throw new Error("Unexpected compiler capabilities.");
    const select = byId("examples");
    packed.examples.forEach((example, index) => {
      select.add(new Option(example.name.replaceAll("_", " ") +
        (example.run ? "" : " (check/explain only)"), String(index)));
    });
    select.addEventListener("change", () => {
      if (select.value === "") return;
      source.value = packed.examples[Number(select.value)].source;
      select.value = "";
      source.focus();
    });
    select.disabled = false;
    delete globalThis.plainOfflineAssets;
    controls(true, false);
    status.textContent = "Ready offline. You can disconnect now.";
  } catch {
    status.textContent = "Local compiler unavailable. No source is sent to a server.";
  }
})();
