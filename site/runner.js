// Runs a Plain program compiled to WebAssembly (WASI), inside a Web Worker: it can't reach the page, the network
// or any file. What it prints is sent back as it is printed; what it asks for is read from the text it was given.
// Message in: {wasm: ArrayBuffer, input: string, args: [string]}. Messages out: {out: string}, {err: string},
// {done: exitCode}.

const ERRNO = { SUCCESS: 0, BADF: 8, INVAL: 28, NOENT: 44, NOSYS: 52 };
const ZONES = "/usr/share/zoneinfo";   // the one folder a program sees: time zones, read from the site

function fetchZone(name) {
  if (!/^[A-Za-z0-9_+\-]+(\/[A-Za-z0-9_+\-]+)*$/.test(name)) return null;
  const request = new XMLHttpRequest();   // a worker may wait for an answer
  request.open("GET", "/zoneinfo/" + name, false);
  request.responseType = "arraybuffer";
  try {
    request.send();
  } catch (e) {
    return null;
  }
  return request.status === 200 ? new Uint8Array(request.response) : null;
}

class Exit extends Error {
  constructor(code) {
    super("exit " + code);
    this.code = code;
  }
}

function wasi(memoryOf, input, args) {
  const encoder = new TextEncoder();
  const decoders = { 1: new TextDecoder(), 2: new TextDecoder() };
  const stdin = encoder.encode(input);
  let readAt = 0;
  const argv = ["program", ...args].map((a) => encoder.encode(a + "\0"));
  const files = new Map();   // open file -> {data, at}
  let nextFd = 4;
  const view = () => new DataView(memoryOf().buffer);
  const bytes = () => new Uint8Array(memoryOf().buffer);

  const calls = {
    args_sizes_get(countPtr, sizePtr) {
      view().setUint32(countPtr, argv.length, true);
      view().setUint32(sizePtr, argv.reduce((n, a) => n + a.length, 0), true);
      return ERRNO.SUCCESS;
    },
    args_get(argvPtr, bufPtr) {
      for (const a of argv) {
        view().setUint32(argvPtr, bufPtr, true);
        bytes().set(a, bufPtr);
        argvPtr += 4;
        bufPtr += a.length;
      }
      return ERRNO.SUCCESS;
    },
    environ_sizes_get(countPtr, sizePtr) {
      view().setUint32(countPtr, 0, true);
      view().setUint32(sizePtr, 0, true);
      return ERRNO.SUCCESS;
    },
    environ_get() {
      return ERRNO.SUCCESS;
    },
    clock_time_get(id, precision, timePtr) {
      const ns = id === 0 ? BigInt(Date.now()) * 1000000n : BigInt(Math.round(performance.now() * 1e6));
      view().setBigUint64(timePtr, ns, true);
      return ERRNO.SUCCESS;
    },
    clock_res_get(id, resPtr) {
      view().setBigUint64(resPtr, 1000n, true);
      return ERRNO.SUCCESS;
    },
    random_get(ptr, len) {
      crypto.getRandomValues(bytes().subarray(ptr, ptr + len));
      return ERRNO.SUCCESS;
    },
    fd_write(fd, iovs, iovsLen, writtenPtr) {
      if (fd !== 1 && fd !== 2) return ERRNO.BADF;
      let total = 0;
      for (let i = 0; i < iovsLen; i++) {
        const ptr = view().getUint32(iovs + i * 8, true);
        const len = view().getUint32(iovs + i * 8 + 4, true);
        const text = decoders[fd].decode(bytes().slice(ptr, ptr + len), { stream: true });
        if (text) postMessage(fd === 1 ? { out: text } : { err: text });
        total += len;
      }
      view().setUint32(writtenPtr, total, true);
      return ERRNO.SUCCESS;
    },
    fd_read(fd, iovs, iovsLen, readPtr) {
      const file = fd === 0 ? null : files.get(fd);
      if (fd !== 0 && !file) return ERRNO.BADF;
      const data = file ? file.data : stdin;
      let at = file ? file.at : readAt;
      let total = 0;
      for (let i = 0; i < iovsLen && at < data.length; i++) {
        const ptr = view().getUint32(iovs + i * 8, true);
        const len = view().getUint32(iovs + i * 8 + 4, true);
        const part = data.subarray(at, at + len);
        bytes().set(part, ptr);
        at += part.length;
        total += part.length;
      }
      if (file) file.at = at;
      else readAt = at;
      view().setUint32(readPtr, total, true);
      return ERRNO.SUCCESS;
    },
    fd_prestat_get(fd, ptr) {
      if (fd !== 3) return ERRNO.BADF;
      view().setUint8(ptr, 0);
      view().setUint32(ptr + 4, ZONES.length, true);
      return ERRNO.SUCCESS;
    },
    fd_prestat_dir_name(fd, ptr, len) {
      if (fd !== 3) return ERRNO.BADF;
      bytes().set(encoder.encode(ZONES).subarray(0, len), ptr);
      return ERRNO.SUCCESS;
    },
    path_open(dirFd, dirFlags, pathPtr, pathLen, oflags, rightsBase, rightsInherit, fdFlags, fdPtr) {
      if (dirFd !== 3 || oflags !== 0) return ERRNO.NOENT;    // only reading what is there
      const name = new TextDecoder().decode(bytes().slice(pathPtr, pathPtr + pathLen));
      const data = fetchZone(name);
      if (!data) return ERRNO.NOENT;
      files.set(nextFd, { data, at: 0 });
      view().setUint32(fdPtr, nextFd++, true);
      return ERRNO.SUCCESS;
    },
    fd_fdstat_get(fd, statPtr) {
      if (files.has(fd) || fd === 3) {
        const v = view();
        v.setUint8(statPtr, fd === 3 ? 3 : 4);   // a folder, or a file
        v.setUint16(statPtr + 2, 0, true);
        v.setBigUint64(statPtr + 8, 0xffffffffn, true);
        v.setBigUint64(statPtr + 16, 0xffffffffn, true);
        return ERRNO.SUCCESS;
      }
      if (fd > 2) return ERRNO.BADF;
      const v = view();
      v.setUint8(statPtr, fd === 0 ? 2 : 2);   // a character device
      v.setUint16(statPtr + 2, 0, true);
      v.setBigUint64(statPtr + 8, 0xffffffffn, true);
      v.setBigUint64(statPtr + 16, 0xffffffffn, true);
      return ERRNO.SUCCESS;
    },
    fd_seek() {
      return ERRNO.INVAL;
    },
    fd_close(fd) {
      files.delete(fd);
      return ERRNO.SUCCESS;
    },
    sched_yield() {
      return ERRNO.SUCCESS;
    },
    poll_oneoff(inPtr, outPtr, count, eventsPtr) {
      // "wait 2 seconds": waits here, which only holds up this worker
      const v = view();
      for (let i = 0; i < count; i++) {
        const sub = inPtr + i * 48;
        if (v.getUint8(sub + 8) === 0) {
          const ns = Number(v.getBigUint64(sub + 24, true));
          const until = performance.now() + ns / 1e6;
          while (performance.now() < until) {}
        }
      }
      v.setUint32(eventsPtr, 0, true);
      return ERRNO.SUCCESS;
    },
    proc_exit(code) {
      throw new Exit(code);
    },
  };
  // anything else a program could ask for (files, sockets) is refused
  return new Proxy(calls, { get: (target, name) => target[name] || (() => ERRNO.NOSYS) });
}

onmessage = async ({ data }) => {
  let memory = null;
  try {
    const module = await WebAssembly.compile(data.wasm);
    const instance = await WebAssembly.instantiate(module, {
      wasi_snapshot_preview1: wasi(() => memory, data.input || "", data.args || []),
    });
    memory = instance.exports.memory;
    try {
      instance.exports._start();
      postMessage({ done: 0 });
    } catch (e) {
      if (e instanceof Exit) postMessage({ done: e.code });
      else throw e;
    }
  } catch (e) {
    postMessage({ err: "The program stopped: " + e.message + "\n" });
    postMessage({ done: 1 });
  }
};
