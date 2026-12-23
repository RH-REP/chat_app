// ドロップした物（いくつかのファイル・フォルダ）を集めて、1 つの zip にまとめる部品。手元のページと相手のページが使う。
// zip は「まとめるだけ（圧縮しない形式）」で作る。中身はファイルのまま Blob の部品に並べるので、大きくてもメモリに全部は載せない。
(function () {
  "use strict";

  // ---- ドロップした物を集める（フォルダは中まで開く） ----
  function entriesOf(dt) {
    // webkitGetAsEntry は drop の処理の中で、await より前に呼ばないと空になる
    const out = [];
    for (const it of dt && dt.items ? [...dt.items] : []) {
      if (it.kind !== "file") continue;
      const en = it.webkitGetAsEntry ? it.webkitGetAsEntry() : null;
      if (en) out.push(en);
    }
    return out;
  }
  const fileOf = (en) => new Promise((ok, ng) => en.file(ok, ng));
  async function readAll(dir) {
    const reader = dir.createReader();
    const all = [];
    for (;;) {
      const part = await new Promise((ok, ng) => reader.readEntries(ok, ng));  // 100 件ずつしか返らない
      if (!part.length) return all;
      all.push(...part);
    }
  }
  async function walk(en, prefix, out) {
    if (en.isFile) out.push({ path: prefix + en.name, file: await fileOf(en) });
    else if (en.isDirectory) for (const sub of await readAll(en)) await walk(sub, prefix + en.name + "/", out);
  }
  // 戻り値 { items: [{path, file}], tops: [名前…], hasDir }
  async function collect(dt) {
    const entries = entriesOf(dt);
    if (!entries.length) {
      const files = [...(dt && dt.files || [])];
      return { items: files.map((f) => ({ path: f.name, file: f })), tops: files.map((f) => f.name), hasDir: false };
    }
    const items = [];
    for (const en of entries) await walk(en, "", items);
    return { items, tops: entries.map((e) => e.name + (e.isDirectory ? "/" : "")), hasDir: entries.some((e) => e.isDirectory) };
  }
  function fromFiles(files) {
    return { items: files.map((f) => ({ path: f.name, file: f })), tops: files.map((f) => f.name), hasDir: false };
  }

  // ---- zip を作る ----
  const TABLE = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    TABLE[n] = c >>> 0;
  }
  async function crc32(file, onBytes) {
    let c = 0xffffffff;
    const reader = file.stream().getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      for (let i = 0; i < value.length; i++) c = TABLE[(c ^ value[i]) & 255] ^ (c >>> 8);
      onBytes(value.length);
    }
    return (c ^ 0xffffffff) >>> 0;
  }
  function dos(d) {
    return {
      time: (d.getHours() << 11) | (d.getMinutes() << 5) | (d.getSeconds() >> 1),
      date: ((Math.max(1980, d.getFullYear()) - 1980) << 9) | ((d.getMonth() + 1) << 5) | d.getDate(),
    };
  }
  function header(size) { const b = new ArrayBuffer(size); return [new Uint8Array(b), new DataView(b)]; }

  function zipName(tops) {
    const clean = (s) => s.replace(/\/$/, "");
    if (tops.length === 1) return clean(tops[0]) + ".zip";
    const first = clean(tops[0]);
    const dot = first.lastIndexOf(".");
    return (dot > 0 ? first.slice(0, dot) : first) + "ほか" + (tops.length - 1) + "件.zip";
  }

  // onProgress(済んだバイト, 全部のバイト)
  async function build(picked, onProgress) {
    const items = picked.items;
    const total = items.reduce((a, it) => a + it.file.size, 0);
    if (items.length >= 0xffff || total >= 0xf0000000) throw new Error("大きすぎて zip にまとめられません（1 件ずつ送ってください）");
    const enc = new TextEncoder();
    const used = new Set();
    const uniq = (name) => {
      let cand = name, n = 1;
      const slash = name.lastIndexOf("/"), dot = name.lastIndexOf(".");
      const cut = dot > slash + 1 ? dot : name.length;
      while (used.has(cand)) cand = name.slice(0, cut) + " (" + n++ + ")" + name.slice(cut);
      used.add(cand);
      return cand;
    };
    const parts = [], central = [];
    let offset = 0, done = 0;
    for (const it of items) {
      const name = enc.encode(uniq(it.path));
      const crc = await crc32(it.file, (n) => { done += n; if (onProgress) onProgress(done, total); });
      const t = dos(new Date(it.file.lastModified || Date.now()));
      const [lh, l] = header(30);
      l.setUint32(0, 0x04034b50, true); l.setUint16(4, 20, true); l.setUint16(6, 0x0800, true);  // 名前は UTF-8
      l.setUint16(8, 0, true); l.setUint16(10, t.time, true); l.setUint16(12, t.date, true);
      l.setUint32(14, crc, true); l.setUint32(18, it.file.size, true); l.setUint32(22, it.file.size, true);
      l.setUint16(26, name.length, true); l.setUint16(28, 0, true);
      parts.push(lh, name, it.file);
      const [ch, c] = header(46);
      c.setUint32(0, 0x02014b50, true); c.setUint16(4, 20, true); c.setUint16(6, 20, true); c.setUint16(8, 0x0800, true);
      c.setUint16(10, 0, true); c.setUint16(12, t.time, true); c.setUint16(14, t.date, true);
      c.setUint32(16, crc, true); c.setUint32(20, it.file.size, true); c.setUint32(24, it.file.size, true);
      c.setUint16(28, name.length, true); c.setUint32(42, offset, true);
      central.push(ch, name);
      offset += 30 + name.length + it.file.size;
    }
    const cdSize = central.reduce((a, p) => a + p.length, 0);
    const [eh, e] = header(22);
    e.setUint32(0, 0x06054b50, true); e.setUint16(8, items.length, true); e.setUint16(10, items.length, true);
    e.setUint32(12, cdSize, true); e.setUint32(16, offset, true);
    return new File([...parts, ...central, eh], zipName(picked.tops), { type: "application/zip" });
  }

  // ---- 「zip にまとめるか」の問い（ページの中に出す） ----
  // 答え: "zip"・"each"・"cancel"
  function ask(box, picked) {
    return new Promise((resolve) => {
      const n = picked.tops.length;
      const names = picked.tops.slice(0, 3).join("、") + (n > 3 ? " …" : "");
      box.replaceChildren();
      const text = document.createElement("span");
      text.textContent = (n > 1 ? n + " 件をドロップしました: " : "フォルダをドロップしました: ") + names
        + "。zip にまとめて送りますか？";
      const row = document.createElement("span");
      row.className = "row";
      const mk = (label, value, pri) => {
        const b = document.createElement("button");
        b.type = "button";
        b.textContent = label;
        if (pri) b.className = "pri";
        b.addEventListener("click", () => finish(value));
        row.appendChild(b);
        return b;
      };
      const first = mk("zip にまとめて送る", "zip", true);
      mk(picked.hasDir ? "中のファイルを 1 件ずつ送る" : "1 件ずつ送る", "each");
      mk("やめる", "cancel");
      box.append(text, row);
      box.hidden = false;
      const key = (e) => { if (e.key === "Escape") finish("cancel"); };
      document.addEventListener("keydown", key);
      first.focus();
      function finish(v) {
        document.removeEventListener("keydown", key);
        box.hidden = true;
        box.replaceChildren();
        resolve(v);
      }
    });
  }

  // ドロップ・選んだ物を、問いの答えに合わせて送る File の並びにする。やめたら空。
  async function prepare(box, picked, onProgress) {
    if (!picked.items.length) return [];
    if (picked.tops.length === 1 && !picked.hasDir) return [picked.items[0].file];
    const how = await ask(box, picked);
    if (how === "cancel") return [];
    if (how === "each") return picked.items.map((it) => it.file);
    return [await build(picked, onProgress)];
  }

  window.ChatZip = { collect, fromFiles, build, zipName, prepare };
})();
