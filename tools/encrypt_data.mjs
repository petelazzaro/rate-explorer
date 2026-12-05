// Encrypt the explorer's data file for publishing.
//
//   node tools/encrypt_data.mjs [--version v03] [--out path]   (default out: data_<version>.enc here)
//
// Reads data_<version>.json.gz (local only, git-ignored) and writes data_<version>.enc, the only data file that is
// ever published. The password is read from the RATE_EXPLORER_PASSWORD environment variable, or typed at a hidden
// prompt (twice). It is never written to any file.
//
// Format of data_<version>.enc (all integers big-endian):
//   bytes 0-3    "REX1"
//   bytes 4-7    PBKDF2 iteration count (uint32)
//   bytes 8-23   random salt (16 bytes)
//   bytes 24-35  random AES-GCM IV (12 bytes)
//   bytes 36-    AES-256-GCM ciphertext of the gzipped JSON, with the 16-byte tag at the end;
//                bytes 0-35 are bound to it as additional authenticated data.
// Key = PBKDF2-HMAC-SHA256(password, salt, iterations) -> 256-bit AES-GCM key. The page derives the same key with
// WebCrypto; a wrong password fails the GCM tag check and the page says "Incorrect password".
import fs from "node:fs";
import path from "node:path";
import readline from "node:readline";
import { webcrypto as crypto } from "node:crypto";
import { fileURLToPath } from "node:url";

const ITERATIONS = 1_000_000;
const MAGIC = "REX1";
const here = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const arg = (k, d) => { const i = process.argv.indexOf(k); return i > 0 ? process.argv[i + 1] : d; };
const version = arg("--version", "v03");
const src = path.join(here, `data_${version}.json.gz`);
const out = path.resolve(arg("--out", path.join(here, `data_${version}.enc`)));   // --out: e.g. a test copy of the site

function askHidden(question) {
  return new Promise((resolve) => {
    const rl = readline.createInterface({ input: process.stdin, output: process.stdout, terminal: true });
    rl._writeToOutput = (s) => { if (s.startsWith(question)) process.stdout.write(question); };
    rl.question(question, (a) => { rl.close(); process.stdout.write("\n"); resolve(a); });
  });
}

async function deriveKey(password, salt, iterations) {
  const base = await crypto.subtle.importKey("raw", new TextEncoder().encode(password.normalize("NFC")), "PBKDF2", false, ["deriveKey"]);
  return crypto.subtle.deriveKey({ name: "PBKDF2", hash: "SHA-256", salt, iterations }, base,
    { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
}

async function main() {
  if (!fs.existsSync(src)) { console.error(`Not found: ${src}\nRun: python build_data.py --version ${version}`); process.exit(2); }
  let pw = process.env.RATE_EXPLORER_PASSWORD;
  if (pw) console.log("Using the password from RATE_EXPLORER_PASSWORD.");
  else {
    if (!process.stdin.isTTY) { console.error("No terminal to type a password in; set RATE_EXPLORER_PASSWORD instead."); process.exit(2); }
    console.log("Type the password, press Enter, then type it again. Nothing shows while you type. At least 12 characters.");
    for (let attempt = 1; ; attempt++) {
      const a = await askHidden("Password: ");
      if (a.length < 12) console.error(`  That was ${a.length} characters; use at least 12. Try again.`);
      else if (a !== await askHidden("Same password again: ")) console.error("  The two entries were different. Try again.");
      else { pw = a; break; }
      if (attempt === 3) { console.error("Three tries used. Nothing written; run the command again when ready."); process.exit(1); }
    }
  }
  if (!pw || pw.length < 12) { console.error("Use a password of at least 12 characters. Nothing written."); process.exit(1); }

  const plain = fs.readFileSync(src);
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const head = new Uint8Array(36);
  head.set(new TextEncoder().encode(MAGIC), 0);
  new DataView(head.buffer).setUint32(4, ITERATIONS);
  head.set(salt, 8); head.set(iv, 24);
  const t0 = performance.now();
  const key = await deriveKey(pw, salt, ITERATIONS);
  const ct = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv, additionalData: head }, key, plain));
  const file = Buffer.concat([head, ct]);

  // round trip: decrypt what was written with a freshly derived key, and check a wrong password fails
  const key2 = await deriveKey(pw, salt, ITERATIONS);
  const back = Buffer.from(await crypto.subtle.decrypt({ name: "AES-GCM", iv, additionalData: head }, key2, ct));
  if (!back.equals(plain)) { console.error("Round trip failed. Nothing written."); process.exit(1); }
  let wrongFails = false;
  try { await crypto.subtle.decrypt({ name: "AES-GCM", iv, additionalData: head }, await deriveKey(pw + "x", salt, ITERATIONS), ct); }
  catch { wrongFails = true; }
  if (!wrongFails) { console.error("A wrong password decrypted the file. Nothing written."); process.exit(1); }

  fs.writeFileSync(out, file);
  console.log(`Wrote ${path.basename(out)}: ${file.length.toLocaleString("en-US")} bytes (AES-256-GCM, PBKDF2-SHA256 x ${ITERATIONS.toLocaleString("en-US")}, `
    + `random salt and IV). Round trip OK; a wrong password is rejected. ${(performance.now() - t0).toFixed(0)} ms.`);
}
main().catch((e) => { console.error(e); process.exit(1); });
