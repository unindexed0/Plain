// Run a Plain program built with "--target wasm" in Node.js (22 or newer):
//   node tools/run-wasm.mjs program.wasm [arguments...]
// It sees the current folder as its files, and the time zone files if this computer has them.
// Any WASI runtime works too: wasmtime --dir . --dir /usr/share/zoneinfo program.wasm
import { WASI } from "node:wasi";
import { existsSync, readFileSync } from "node:fs";

function zones() {
  const dirs = { ".": "." };
  if (existsSync("/usr/share/zoneinfo")) dirs["/usr/share/zoneinfo"] = "/usr/share/zoneinfo";
  return dirs;
}

const [file, ...args] = process.argv.slice(2);
const wasi = new WASI({ version: "preview1", args: [file, ...args], env: process.env, preopens: zones(),
                        returnOnExit: true });
const module = await WebAssembly.compile(readFileSync(file));
const instance = await WebAssembly.instantiate(module, wasi.getImportObject());
process.exitCode = wasi.start(instance);
