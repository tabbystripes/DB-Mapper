// Parse module declarations only. Never link or evaluate repository code.
const { SourceTextModule } = require("node:vm");
const fs = require("node:fs");
const sources = JSON.parse(fs.readFileSync(0, "utf8"));
const result = {};
for (const [version, source] of Object.entries(sources)) {
  try {
    const module = new SourceTextModule(source);
    result[version] = module.moduleRequests
      ? module.moduleRequests.map(request => request.specifier)
      : module.dependencySpecifiers;
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
    result[version] = null;
  }
}
process.stdout.write(JSON.stringify(result));
