import type { CallGroup, DemoState, PressTarget, Step, TypedField } from './useDemoPlayer.ts';

/** Small helpers that turn the demo state into attributes and class names for the skins. */
export function demoView(st: DemoState) {
  const cx = (...c: (string | false | null | undefined)[]) => c.filter(Boolean).join(' ') || undefined;
  return {
    /** data-step / data-hide attributes ([data-step][data-hide] is display:none). */
    step: (s: Step) => ({ 'data-step': s, 'data-hide': st.hidden.has(s) ? '' : undefined }),
    scene: (name: DemoState['scene']) => ({ 'data-scene': name, 'data-off': st.scene === name ? undefined : '' }),
    text: (f: TypedField, full: string) => st.typed[f] ?? full,
    typing: (f: TypedField, base?: string) => cx(base, st.focus === f && 'focus', st.caret === f && 'caret'),
    press: (t: PressTarget, base: string) => cx(base, st.pressed === t && 'press'),
    /** Class for the i-th call in a group: spinning until it has finished. */
    call: (g: CallGroup, i: number, base: string) => {
      const done = st.callsDone[g];
      return cx(base, done !== undefined && i >= done && 'run');
    },
  };
}

export type DemoView = ReturnType<typeof demoView>;
