import "@testing-library/jest-dom/vitest";

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver ??= ResizeObserverStub as unknown as typeof ResizeObserver;
// Browsers return a promise here, which an effect must not return as its clean-up.
Element.prototype.scrollIntoView = () => Promise.resolve() as unknown as void;
