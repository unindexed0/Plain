// Samples actual linear memory at writes, forwarding writes to Node's WASI host.
import { closeSync, openSync, readFileSync } from "node:fs";
import { WASI } from "node:wasi";

const [path, output] = process.argv.slice(2);
const fd = openSync(output, "w");
try {
  const wasi = new WASI({ version: "preview1", args: [path], env: {}, preopens: {}, stdout: fd, returnOnExit: true });
  const imports = wasi.getImportObject();
  const original = imports.wasi_snapshot_preview1.fd_write;
  let instance;
  let lines = 0;
  let epoch = 0;
  const samples = [];
  const memoryPages = () => instance.exports.memory.buffer.byteLength / 65536;
  imports.wasi_snapshot_preview1.fd_write = (handle, iovs, count, written) => {
    const status = original(handle, iovs, count, written);
    if (status === 0 && handle === 1) {
      const mem = instance.exports.memory.buffer;
      const view = new DataView(mem);
      let size = view.getUint32(written, true);
      for (let i = 0; i < count && size; i++) {
        const address = view.getUint32(iovs + i * 8, true);
        const length = Math.min(size, view.getUint32(iovs + i * 8 + 4, true));
        for (const byte of new Uint8Array(mem, address, length)) {
          if (byte === 10) lines += 1;
        }
        size -= length;
      }
      if (Math.floor(lines / 1000) > epoch) {
        epoch = Math.floor(lines / 1000);
        samples.push([lines, memoryPages()]);
      }
    }
    return status;
  };
  const module = await WebAssembly.compile(readFileSync(path));
  instance = await WebAssembly.instantiate(module, imports);
  samples.push([0, memoryPages()]);
  const status = wasi.start(instance);
  samples.push([lines, memoryPages()]);
  process.stdout.write(JSON.stringify({ status, lines, samples }) + "\n");
  process.exitCode = status;
} finally {
  closeSync(fd);
}
