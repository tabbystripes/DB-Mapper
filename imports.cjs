// Parse immutable source strings only. Do not load a mapped project's modules,
// compiler options, plugins or package metadata.
const { SourceTextModule } = require("node:vm");
const fs = require("node:fs");
const sources = JSON.parse(fs.readFileSync(0, "utf8"));
let ts;

function script(source, ext) {
  // Keep standalone ESM support when the optional parser isn't installed.
  if ((ext === "mjs" || ext === "js") && !source.includes("require")) {
    const module = new SourceTextModule(source);
    return module.moduleRequests
      ? module.moduleRequests.map(request => request.specifier)
      : module.dependencySpecifiers;
  }
  try { ts ??= require("typescript"); }
  catch (error) {
    if (error.code !== "MODULE_NOT_FOUND") throw error;
    if (ext !== "mjs" && ext !== "js") return null;
    return new SourceTextModule(source).dependencySpecifiers;
  }

  const file = ts.createSourceFile("file." + ext, source, ts.ScriptTarget.Latest);
  if (file.parseDiagnostics.length) return null;
  const refs = [], requires = [];
  let shadowed = false;
  function visit(node) {
    if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
      if (node.moduleSpecifier && ts.isStringLiteral(node.moduleSpecifier)) refs.push(node.moduleSpecifier.text);
    } else if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)) {
      const value = node.moduleReference.expression;
      if (ts.isStringLiteral(value)) refs.push(value.text);
    } else if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) &&
               node.expression.text === "require" && !node.questionDotToken &&
               node.arguments.length === 1 && ts.isStringLiteral(node.arguments[0])) {
      requires.push(node.arguments[0].text);
    }
    // Ignore ambiguous calls when a declaration binds require in this file.
    if (node.name && ts.isIdentifier(node.name) && node.name.text === "require") shadowed = true;
    ts.forEachChild(node, visit);
  }
  visit(file);
  return shadowed ? refs : refs.concat(requires);
}

function requests(source, ext) {
  if (ext !== "vue") return script(source, ext);
  const refs = [];
  // Only inline, top-level script blocks. Templates and styles have no JS edges.
  const blocks = source.replace(/<!--[\s\S]*?-->/g, "").matchAll(/^<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gim);
  for (const [, attrs, text] of blocks) {
    const lang = attrs.match(/\blang\s*=\s*["']([\w-]+)["']/i)?.[1] ?? "js";
    if (/\bsrc\s*=/.test(attrs) || !["js", "ts", "jsx", "tsx"].includes(lang)) return null;
    const items = script(text, lang);
    if (!items) return null;
    refs.push(...items);
  }
  return refs;
}

const result = sources.map(([ext, source]) => {
  try { return requests(source, ext); }
  catch (error) {
    if (error instanceof SyntaxError || error instanceof RangeError) return null;
    throw error;
  }
});
process.stdout.write(JSON.stringify(result));
