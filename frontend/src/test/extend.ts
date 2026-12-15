import { network } from "virtual:msw";
import { test as testBase } from "vitest";

network.configure({ onUnhandledFrame: "error" });

export const test = testBase.extend(
  "network",
  { auto: true },
  // eslint-disable-next-line no-empty-pattern -- Vitest accepts only a destructured first parameter
  async ({}, { onCleanup }) => {
    await network.enable();
    onCleanup(() => network.resetHandlers());
    return network;
  },
);
