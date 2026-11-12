import { useState } from 'react';

export function useCount(start: number) {
  const [n, setN] = useState(start);
  return [n, () => setN(n + 1)] as const;
}
