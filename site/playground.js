// The playground: the server checks and compiles the program to WebAssembly; it runs here, in a worker.
const $ = (id) => document.getElementById(id);
const source = $("source"), input = $("input"), output = $("output"), status = $("status");
const LIMIT_SECONDS = 10;
let worker = null, timer = null;

function show(text, cls) {
  const span = document.createElement("span");
  if (cls) span.className = cls;
  span.textContent = text;
  output.appendChild(span);
  output.scrollTop = output.scrollHeight;
}

function busy(on, what) {
  for (const id of ["run", "check", "explain"]) $(id).disabled = on;
  $("stop").disabled = !(on && worker);
  status.textContent = what;
}

function problems(answer) {
  const all = answer.errors || [answer];
  for (const e of all) {
    show((e.line ? `line ${e.line}: ` : "") + e.message + "\n", "error");
  }
  return all.length;
}

async function compile(action) {
  const reply = await fetch("/api/compile", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source: source.value, action }),
  });
  return reply.json();
}

function stop(message) {
  if (worker) worker.terminate();
  worker = null;
  clearTimeout(timer);
  if (message) show(message, "note");
  busy(false, "Ready.");
}

async function run() {
  output.textContent = "";
  busy(true, "Compiling…");
  let answer;
  try {
    answer = await compile("build");
  } catch (e) {
    show("The compiler can't be reached.\n", "error");
    return busy(false, "Ready.");
  }
  if (!answer.ok) {
    const n = problems(answer);
    return busy(false, n === 1 ? "1 problem." : `${n} problems.`);
  }
  const bytes = Uint8Array.from(atob(answer.wasm), (c) => c.charCodeAt(0));
  worker = new Worker("/runner.js");
  busy(true, "Running…");
  const started = performance.now();
  worker.onmessage = ({ data }) => {
    if (data.out) show(data.out);
    if (data.err) show(data.err, "error");
    if ("done" in data) {
      const ms = Math.round(performance.now() - started);
      stop(data.done === 0 ? "" : `\n(the program stopped with exit code ${data.done})\n`);
      status.textContent = `Finished in ${ms} ms.`;
    }
  };
  worker.postMessage({ wasm: bytes.buffer, input: input.value }, [bytes.buffer]);
  timer = setTimeout(() => stop(`\n(stopped after ${LIMIT_SECONDS} seconds)\n`), LIMIT_SECONDS * 1000);
}

async function check(action) {
  output.textContent = "";
  busy(true, action === "check" ? "Checking…" : "Reading…");
  try {
    const answer = await compile(action);
    if (!answer.ok) {
      const n = problems(answer);
      return busy(false, n === 1 ? "1 problem." : `${n} problems.`);
    }
    if (action === "check") show("No problems found.\n", "note");
    else show(answer.explain);
    busy(false, "Ready.");
  } catch (e) {
    show("The compiler can't be reached.\n", "error");
    busy(false, "Ready.");
  }
}

$("run").onclick = run;
$("check").onclick = () => check("check");
$("explain").onclick = () => check("explain");
$("stop").onclick = () => stop("\n(stopped)\n");
source.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
    e.preventDefault();
    run();
  }
  if (e.key === "Tab") {           // two spaces, the standard indentation
    e.preventDefault();
    source.setRangeText("  ", source.selectionStart, source.selectionEnd, "end");
  }
});

$("share").onclick = async () => {
  const url = location.origin + "/playground#code=" + encodeURIComponent(source.value);
  history.replaceState(null, "", url);
  try {
    await navigator.clipboard.writeText(url);
    status.textContent = "The link is copied.";
  } catch (e) {
    status.textContent = "The link is in the address bar.";
  }
};

fetch("/api/examples").then((r) => r.json()).then((list) => {
  const select = $("examples");
  for (const ex of list) {
    const option = document.createElement("option");
    option.value = ex.name;
    option.textContent = ex.name.replace(/_/g, " ");
    select.appendChild(option);
  }
  select.onchange = () => {
    const ex = list.find((x) => x.name === select.value);
    if (ex) {
      source.value = ex.source;
      input.value = ex.input;
      output.textContent = "";
      status.textContent = "Ready.";
    }
    select.value = "";
  };
});

if (location.hash.startsWith("#code=")) source.value = decodeURIComponent(location.hash.slice(6));
