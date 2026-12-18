"use strict";
const MAX_SOURCE = 8192;
const MAX_OUTPUT = 64 * 1024;
const EXPECTED = ["number", "text", "line"];

self.onmessage = async ({ data: { compiler, source, mode } }) => {
  try {
    const sourceBytes = new TextEncoder().encode(source);
    if (sourceBytes.length > MAX_SOURCE) throw new Error("The offline editor accepts at most 8192 UTF-8 bytes.");
    const { exports: e } = await WebAssembly.instantiate(compiler);
    new Uint8Array(e.memory.buffer).set(sourceBytes, e.plain_browser_input());
    const size = e.plain_browser_request(sourceBytes.length, mode);
    if (size > 256 * 1024) throw new Error("Compiler response exceeded its limit.");
    const answer = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(
      new Uint8Array(e.memory.buffer, e.plain_browser_output(), size)));
    if (!answer.ok) {
      throw new Error((answer.line ? "line " + answer.line + ": " : "") + answer.message);
    }
    if (mode !== 2) {
      postMessage({ done: mode === 0 ? "No problems found.\n" : answer.explain + "\n" });
      return;
    }
    if (typeof answer.console === "string") {
      if (typeof answer.runtime_error === "string") {
        postMessage({out: answer.console, error: answer.runtime_error});
      } else {
        postMessage({done: answer.console || true});
      }
      return;
    }
    const program = await WebAssembly.compile(Uint8Array.from(answer.wasm));
    const imports = WebAssembly.Module.imports(program);
    if (imports.length !== 3 || imports.some((imp, i) =>
      imp.module !== "host" || imp.kind !== "function" || imp.name !== EXPECTED[i])) {
      throw new Error("Program requested unavailable capabilities.");
    }
    let firstLine = true;
    let count = 0, pending = "", staged = "", last = "";
    function flush() {
      if (pending) postMessage({ out: pending });
      pending = "";
    }
    const encoder = new TextEncoder();
    let stagedBytes = 0;
    function write(text) {
      const bytes = encoder.encode(text).length;
      if (bytes > MAX_OUTPUT - count - stagedBytes) {
        throw new Error("The program exceeded the output limit.");
      }
      stagedBytes += bytes;
      staged += text;
    }
    const space = (char) => char === " " || char === "\t" || char === "\r" || char === "\n";
    // Match the native console's punctuation-aware joining, including across flushes.
    function piece(text) {
      if (!text) return;
      if (last && !space(last) && !"([".includes(last) &&
          !space(text[0]) && !".,!?;:)]".includes(text[0])) write(" ");
      write(text);
      last = text[text.length - 1];
    }
    const { exports } = await WebAssembly.instantiate(program, { host: {
      number: (value) => piece(String(value)),
      text: (index) => {
        if (index < 0) {
          throw new Error("line " + (-index) + ": Division by zero.");
        }
        piece(answer.texts[index]);
      },
      line: () => {
        write("\n");
        count += stagedBytes;
        stagedBytes = 0;
        pending += staged;
        staged = "";
        last = "";
        if (firstLine || pending.length >= 1024) flush();
        firstLine = false;
      }
    } });
    postMessage({ running: true });
    try { exports.run(); } finally { flush(); }
    postMessage({ done: true });
  } catch (error) {
    postMessage({ error: error instanceof WebAssembly.RuntimeError ?
      "The program or compiler reached a local execution limit." : error.message });
  }
};
