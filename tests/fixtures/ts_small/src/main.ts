import { Counter } from "./math";

export const run = (values: number[]): number => {
  const counter = new Counter();
  let last = 0;
  for (const value of values) {
    last = counter.add(value);
  }
  return last;
};
