// Read only installed/configured model metadata. Never create a session or resolve auth.
import {readFileSync} from "node:fs";

const STORE_FLAG = "--models-store=";
const rawArgs = process.argv.slice(2);
const storeArg = rawArgs.find(argument => argument.startsWith(STORE_FLAG));
const [moduleUrl, provider, modelId, packageUrl, modelsPath] = rawArgs.filter(argument => argument !== storeArg);
const storePath = storeArg === undefined ? undefined : storeArg.slice(STORE_FLAG.length);

// Pi's FileModelsStore locks, creates and rewrites the file, so it is not read-only: parse the
// persisted remote catalog directly. Any problem reads as "model missing" (fail closed), and
// nothing from the file is ever printed.
function storedModel() {
  if (!storePath) return undefined;
  let entry;
  try {
    const store = JSON.parse(readFileSync(storePath, "utf8").replace(/^\uFEFF/, ""));
    if (store === null || typeof store !== "object" || Array.isArray(store)) return undefined;
    entry = Object.hasOwn(store, provider) ? store[provider] : undefined;
  } catch {
    return undefined;
  }
  if (entry === null || typeof entry !== "object" || !Array.isArray(entry.models)) return undefined;
  const found = entry.models.filter(candidate => candidate !== null && typeof candidate === "object"
    && candidate.provider === provider && candidate.id === modelId);
  if (found.length !== 1) return undefined;
  const [candidate] = found;
  if (typeof candidate.reasoning !== "boolean"
      || (candidate.thinkingLevelMap !== undefined
          && (candidate.thinkingLevelMap === null || typeof candidate.thinkingLevelMap !== "object"
              || Array.isArray(candidate.thinkingLevelMap)))) {
    throw new Error("Pi persisted model metadata has an unsupported shape");
  }
  return candidate;
}

const sdk = await import(moduleUrl);
if (typeof sdk.getModel !== "function" || typeof sdk.getSupportedThinkingLevels !== "function") {
  throw new Error("Installed Pi model capability contract changed");
}
let model = sdk.getModel(provider, modelId);
if (packageUrl) {
  const {ModelConfig} = await import(new URL("dist/core/model-config.js", packageUrl));
  const {composeModelProvider} = await import(new URL("dist/core/provider-composer.js", packageUrl));
  const {builtinProviders} = await import(new URL("./providers/all.js", moduleUrl));
  const config = await ModelConfig.load(modelsPath);
  if (config.error) throw new Error("Pi configured model metadata is invalid");
  const base = builtinProviders().find(candidate => candidate.id === provider);
  // Composition creates lazy auth callbacks; invoking only getModels never resolves credentials.
  const composed = composeModelProvider(provider, base, config);
  model = composed.getModels().find(candidate => candidate.id === modelId);
}
if (!model) model = storedModel();
if (!model) throw new Error("Exact Pi model missing from installed metadata");
console.log(JSON.stringify({provider, model: modelId, efforts: sdk.getSupportedThinkingLevels(model)}));
