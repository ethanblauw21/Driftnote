export interface Opts {
  size?: number;
}

export function clamp(n: number): number {
  return Math.max(0, n);
}

export const twice = (n: number) => clamp(n) * 2;
