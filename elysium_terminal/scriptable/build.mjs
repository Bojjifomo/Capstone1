// Builds the two Scriptable files from src/: the shared core goes into each one, so a phone
// only ever needs to paste one file per script. `node build.mjs --check` fails when a built
// file is out of date (CI).
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const core = readFileSync(join(here, "src/core.js"), "utf8").trimEnd();
const OUT = { "src/pool.js": "Elysium Pool.js", "src/portfolio.js": "Elysium Portfolio.js" };
const check = process.argv.includes("--check");
let stale = 0;
for (const [src, out] of Object.entries(OUT)) {
  const body = readFileSync(join(here, src), "utf8");
  if (!body.includes("/*@@CORE@@*/")) throw new Error(src + ": no /*@@CORE@@*/ marker");
  const built = body.replace("/*@@CORE@@*/", () => core);
  if (check) {
    let cur = "";
    try { cur = readFileSync(join(here, out), "utf8"); } catch (e) { }
    if (cur !== built) { console.error(out + " is out of date: run node elysium_terminal/scriptable/build.mjs"); stale++; }
  } else {
    writeFileSync(join(here, out), built);
    console.log("built " + out + " (" + Math.round(built.length / 1024) + " KB)");
  }
}
if (stale) process.exit(1);
