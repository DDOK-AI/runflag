import { maybeSetOtelProviders } from "@google/adk";
import { RunFlagSpanProcessor, type ProcessorOptions } from "./otel.js";

export type GoogleAdkOptions = Omit<ProcessorOptions, "framework" | "scopes">;

/** ADK's instrumentation scope (`GEN_AI_SYSTEM_VALUE`). */
export const ADK_SCOPE = "gcp.vertex.agent";

/** A processor that forwards only ADK spans. Add it to a provider the app already owns. */
export function createProcessor(options: GoogleAdkOptions) {
  return new RunFlagSpanProcessor({ ...options, framework: "googleadk", scopes: [ADK_SCOPE] });
}

let active: { processor: RunFlagSpanProcessor; options: GoogleAdkOptions } | undefined;

function providerRegistered() {
  // @opentelemetry/api 1.x keeps its globals under this symbol.
  const api = (globalThis as Record<symbol, { trace?: unknown } | undefined>)[Symbol.for("opentelemetry.js.api.1")];
  return !!api?.trace;
}

/**
 * Register once at startup, before creating runners. Uses ADK's own
 * `maybeSetOtelProviders()` to install a global tracer provider with this processor.
 * When the app already registered a provider, add `createProcessor()` to it instead.
 */
export function registerGlobal(options: GoogleAdkOptions) {
  if (active) {
    const c = active.options;
    if (c.client === options.client && c.sessionId === options.sessionId && c.userId === options.userId &&
        c.harness === options.harness && c.captureContent === options.captureContent) return active.processor;
    throw new Error("Global tracing is already configured for this process.");
  }
  if (providerRegistered()) {
    throw new Error("An OpenTelemetry tracer provider is already registered. " +
      "Add createProcessor() from runflag/google-adk to that provider.");
  }
  const processor = createProcessor(options);
  // Structural OTel processor. ADK's types name the SDK class.
  maybeSetOtelProviders([{ spanProcessors: [processor as never] }]);
  active = { processor, options: { ...options } };
  return processor;
}
