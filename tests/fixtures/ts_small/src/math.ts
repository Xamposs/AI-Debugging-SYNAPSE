export function clamp(value: number): number {
  return Math.max(0, value);
}

export class Counter {
  private total = 0;

  add(value: number): number {
    this.total += clamp(value);
    return this.total;
  }
}
