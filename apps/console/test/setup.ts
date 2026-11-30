// jsdom has no layout engine: it lacks ResizeObserver, which the canvas library
// uses to follow the size of its pane. The editor's nodes carry their computed
// sizes, so an observer that never reports is enough for the unit tests; the
// browser tests run against the real one.
class SilentResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

if (!("ResizeObserver" in globalThis)) {
  Object.defineProperty(globalThis, "ResizeObserver", { value: SilentResizeObserver, writable: true });
}
