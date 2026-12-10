import { useCallback, useEffect, useRef, useState } from 'react';

/**
 * The hero demo's timeline: Connect → Ask → Approve, replayed as state changes. The initial state is the
 * finished conversation, so pre-rendered HTML (and visitors who prefer reduced motion) see the end result.
 */

export type Step = 'add' | 'consent' | 'connected' | 'ask' | 'calls1' | 'answer' | 'approve' | 'calls2' | 'done';
export type TypedField = 'name' | 'url' | 'ask';
export type CallGroup = 'calls1' | 'calls2';
export type PressTarget = 'add' | 'allow' | 'approve';

export interface DemoState {
  scene: 'connect' | 'chat';
  hidden: ReadonlySet<Step>;
  /** Text typed so far; a field without an entry shows its full text. */
  typed: Partial<Record<TypedField, string>>;
  caret: TypedField | null;
  focus: TypedField | null;
  /** Calls finished so far per group; a group without an entry shows every call finished. */
  callsDone: Partial<Record<CallGroup, number>>;
  pressed: PressTarget | null;
  /** Progress indicator: current stage (0..2) and its percentage; null = finished, nothing highlighted yet. */
  progress: { stage: number; pct: number } | null;
}

export interface DemoScript {
  name: string;
  url: string;
  ask: string;
  /** Tool calls shown in each group: reads (Meta, Google Ads, one more platform) and changes. */
  calls: Record<CallGroup, number>;
}

export const FINISHED: DemoState = {
  scene: 'chat',
  hidden: new Set(),
  typed: {},
  caret: null,
  focus: null,
  callsDone: {},
  pressed: null,
  progress: null,
};

const ALL_STEPS: Step[] = ['add', 'consent', 'connected', 'ask', 'calls1', 'answer', 'approve', 'calls2', 'done'];

const START: DemoState = {
  scene: 'connect',
  hidden: new Set(ALL_STEPS.filter((s) => s !== 'add')),
  typed: { name: '', url: '' },
  caret: null,
  focus: null,
  callsDone: {},
  pressed: null,
  progress: { stage: 0, pct: 0 },
};

class Stopped extends Error {}

export const prefersReducedMotion = () =>
  typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;

export function useDemoPlayer() {
  const [state, setState] = useState<DemoState>(FINISHED);
  const run = useRef(0);
  const visible = useRef(false);

  useEffect(
    () => () => {
      run.current++; // stop any timeline when unmounting
    },
    [],
  );

  const play = useCallback(async (script: DemoScript): Promise<void> => {
    if (prefersReducedMotion()) return;
    const id = ++run.current;
    const wait = (ms: number) =>
      new Promise<void>((resolve, reject) =>
        window.setTimeout(() => (id === run.current ? resolve() : reject(new Stopped())), ms),
      );
    const patch = (p: Partial<DemoState> | ((s: DemoState) => Partial<DemoState>)) =>
      setState((s) => ({ ...s, ...(typeof p === 'function' ? p(s) : p) }));
    const show = (...steps: Step[]) => patch((s) => ({ hidden: new Set([...s.hidden].filter((x) => !steps.includes(x))) }));
    const hide = (...steps: Step[]) => patch((s) => ({ hidden: new Set([...s.hidden, ...steps]) }));
    const progress = (stage: number, pct: number) => patch({ progress: { stage, pct } });
    const press = async (target: PressTarget) => {
      patch({ pressed: target });
      await wait(450);
    };
    const type = async (field: TypedField, text: string, speed: number) => {
      patch((s) => ({ caret: field, typed: { ...s.typed, [field]: '' } }));
      for (let i = 1; i <= text.length; i++) {
        await wait(speed);
        patch((s) => ({ typed: { ...s.typed, [field]: text.slice(0, i) } }));
      }
      patch((s) => {
        const typed = { ...s.typed };
        delete typed[field];
        return { caret: null, typed };
      });
    };
    const calls = async (group: CallGroup) => {
      show(group);
      patch((s) => ({ callsDone: { ...s.callsDone, [group]: 0 } }));
      for (let i = 1; i <= script.calls[group]; i++) {
        await wait(700);
        patch((s) => ({ callsDone: { ...s.callsDone, [group]: i } }));
      }
    };

    setState(START);
    try {
      await wait(600);
      patch({ focus: 'name' });
      await type('name', script.name, 45);
      patch({ focus: 'url' });
      progress(0, 25);
      await type('url', script.url, 28);
      patch({ focus: null });
      progress(0, 50);
      await wait(400);
      await press('add');
      show('consent');
      progress(0, 70);
      await wait(1300);
      await press('allow');
      hide('consent', 'add');
      show('connected');
      progress(0, 100);
      await wait(1600);
      patch({ scene: 'chat' });
      progress(1, 0);
      await wait(500);
      show('ask');
      await type('ask', script.ask, 22);
      progress(1, 30);
      await wait(400);
      await calls('calls1');
      progress(1, 70);
      await wait(300);
      show('answer');
      progress(1, 100);
      await wait(1400);
      show('approve');
      progress(2, 30);
      await wait(1600);
      await press('approve');
      hide('approve');
      await calls('calls2');
      progress(2, 80);
      await wait(300);
      show('done');
      progress(2, 100);
      await wait(5000);
      if (visible.current) return play(script);
      run.current++;
    } catch (e) {
      if (!(e instanceof Stopped)) throw e; // replaced by a newer run
    }
  }, []);

  return { state, play, visible };
}
