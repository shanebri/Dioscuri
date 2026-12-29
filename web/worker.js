// Runs the repository's Python (converter and both chip models) off the main thread.
// Everything is served beside this file, so the page needs no other host.
let py = null;
const queue = [];

function handle({ id, request }) {
  try {
    postMessage({ id, ...JSON.parse(py(JSON.stringify(request))) });
  } catch (e) {
    const last = String(e.message || e).trim().split("\n").pop();
    postMessage({ id, ok: false, error: "The converter hit an error it did not expect: " + last });
  }
}

onmessage = (e) => (py ? handle(e.data) : queue.push(e.data));

const CRC = Uint32Array.from({ length: 256 }, (_, n) => { for (let k = 0; k < 8; k++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1; return n; });
const crc32 = (data) => { let c = -1; for (const b of data) c = CRC[(c ^ b) & 255] ^ (c >>> 8); return ~c >>> 0; };

// Pyodide wants the standard library as one zip. Pack the plain .py files, uncompressed.
function pack(files) {
  const text = new TextEncoder(), parts = [], central = [];
  let offset = 0, listed = 0;
  for (const [name, source] of Object.entries(files)) {
    const path = text.encode(name), data = text.encode(source);
    const fields = (at, signature) => {
      const v = new DataView(new ArrayBuffer(at ? 46 : 30)), s = at ? 6 : 4;
      v.setUint32(0, signature, true); if (at) v.setUint16(4, 20, true);
      v.setUint16(s, 20, true); v.setUint16(s + 8, 0x21, true); // version, then date 1980-01-01
      v.setUint32(s + 10, crc32(data), true); v.setUint32(s + 14, data.length, true); v.setUint32(s + 18, data.length, true);
      v.setUint16(s + 22, path.length, true); if (at) v.setUint32(42, offset, true);
      return new Uint8Array(v.buffer);
    };
    central.push(fields(true, 0x02014b50), path); listed += 46 + path.length;
    parts.push(fields(false, 0x04034b50), path, data); offset += 30 + path.length + data.length;
  }
  const end = new DataView(new ArrayBuffer(22)), n = Object.keys(files).length;
  end.setUint32(0, 0x06054b50, true); end.setUint16(8, n, true); end.setUint16(10, n, true);
  end.setUint32(12, listed, true); end.setUint32(16, offset, true);
  return new Blob([...parts, ...central, end.buffer]);
}

async function get(name) {
  const r = await fetch(name);
  if (!r.ok) throw new Error(`${name} answered ${r.status}`);
  return r.json();
}

(async () => {
  try {
    postMessage({ stage: "Loading Python" });
    importScripts("pyodide.js");
    const [library, modules] = await Promise.all([get("stdlib.json"), get("python.json")]);
    const pyodide = await loadPyodide({ indexURL: new URL("./", location.href).href, stdLibURL: URL.createObjectURL(pack(library)) });
    pyodide.FS.mkdirTree("/app/tools");
    for (const [name, text] of Object.entries(modules)) pyodide.FS.writeFile("/app/tools/" + name, text);
    pyodide.runPython("import sys; sys.path.insert(0, '/app')");
    py = pyodide.pyimport("tools.pio_race").race_json;
    postMessage({ stage: "ready" });
    queue.splice(0).forEach(handle);
  } catch (e) {
    postMessage({ stage: "failed", error: String(e.message || e) });
  }
})();
