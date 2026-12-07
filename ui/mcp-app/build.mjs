import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const templatePath = resolve(here, "src", "template.html");
const outPath = resolve(here, "..", "..", "src", "aiorch", "mcp", "assets", "status_app.html");

const result = await build({
  entryPoints: [resolve(here, "src", "app.ts")],
  bundle: true,
  format: "iife",
  minify: true,
  write: false,
  target: ["es2022"],
});

const jsBundle = result.outputFiles[0]?.text ?? "";
const safeJs = jsBundle.replace(/<\/script/gi, "<\\/script");
const template = readFileSync(templatePath, "utf8");
if (!template.includes("/*__APP_JS__*/")) {
  throw new Error("template.html is missing /*__APP_JS__*/ placeholder");
}

const html = template.replace("/*__APP_JS__*/", () => safeJs);
mkdirSync(dirname(outPath), { recursive: true });
writeFileSync(outPath, html, "utf8");
console.log(`Built ${outPath} (${Buffer.byteLength(html, "utf8")} bytes)`);
