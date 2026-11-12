import { useCount } from '../hooks/useCount.js';
import type { ReactNode } from 'react';

export function Button(props: { label: ReactNode }) {
  const [count, inc] = useCount(0);
  return <button onClick={() => inc()}>{props.label} {count}</button>;
}
