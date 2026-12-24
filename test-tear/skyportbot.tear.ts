import { assert, choice, expect, host, test, type Choice } from '@anomaly/tear/mbt';

const REQUEST_TIMEOUT_MS = 10_000;
const CLOSE_TIMEOUT_MS = 2_000;

let cachedPythonPath: string | null = null;
function resolvePython(): string {
  if (process.env.SKYPORT_TEAR_PYTHON) return process.env.SKYPORT_TEAR_PYTHON;
  if (cachedPythonPath) return cachedPythonPath;
  const res = Bun.spawnSync(['bash', `${import.meta.dir}/python-path.sh`], {
    stdout: 'pipe',
    stderr: 'inherit',
  });
  if (res.exitCode !== 0) {
    throw new Error(`python-path.sh exited with ${res.exitCode}`);
  }
  const path = new TextDecoder().decode(res.stdout).trim();
  if (!path) throw new Error('python-path.sh returned empty path');
  cachedPythonPath = path;
  return path;
}

async function within<T>(operation: Promise<T>, ms: number): Promise<T> {
  operation.catch(() => {});
  const { promise, reject } = Promise.withResolvers<never>();
  const timer = setTimeout(() => reject(new Error(`Bridge deadline exceeded (${ms} ms)`)), ms);
  try {
    return await Promise.race([operation, promise]);
  } finally {
    clearTimeout(timer);
  }
}

function asRecord(value: unknown, label: string): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new Error(`Expected object for ${label}`);
  }
  return value as Record<string, unknown>;
}

function asBool(value: unknown, label: string): boolean {
  if (typeof value !== 'boolean') throw new Error(`Expected boolean for ${label}`);
  return value;
}

function asNum(value: unknown, label: string): number {
  if (typeof value !== 'number') throw new Error(`Expected number for ${label}`);
  return value;
}

function asStringArray(value: unknown, label: string): string[] {
  if (!Array.isArray(value) || !value.every((v) => typeof v === 'string')) {
    throw new Error(`Expected string[] for ${label}`);
  }
  return value;
}

class JsonlBridge<TAction, TOut> {
  readonly proc;
  readonly reader;
  readonly decode: (raw: unknown) => TOut;
  buffered = '';
  last: TOut | undefined;

  constructor(
    suite: 'layout' | 'feedback',
    plant: boolean,
    decode: (raw: unknown) => TOut,
    dataDir?: string,
  ) {
    const py = resolvePython();
    const args = [
      py,
      `${import.meta.dir}/bridge.py`,
      '--suite',
      suite,
      ...(plant ? ['--plant'] : []),
      ...(dataDir ? ['--data-dir', dataDir] : []),
    ];
    this.decode = decode;
    this.proc = Bun.spawn(args, { stdin: 'pipe', stdout: 'pipe', stderr: 'inherit' });
    this.reader = this.proc.stdout.pipeThrough(new TextDecoderStream()).getReader();
  }

  async send(actions: readonly TAction[]): Promise<TOut> {
    return within(this.exchange(actions), REQUEST_TIMEOUT_MS);
  }

  private async exchange(actions: readonly TAction[]): Promise<TOut> {
    this.proc.stdin.write(JSON.stringify(actions) + '\n');
    while (!this.buffered.includes('\n')) {
      const chunk = await this.reader.read();
      if (chunk.done) throw new Error('Python bridge exited before reply');
      this.buffered += chunk.value;
    }
    const nl = this.buffered.indexOf('\n');
    const line = this.buffered.slice(0, nl);
    this.buffered = this.buffered.slice(nl + 1);
    this.last = this.decode(JSON.parse(line));
    return this.last;
  }

  async close(): Promise<void> {
    try {
      this.proc.stdin.end();
      const code = await within(this.proc.exited, CLOSE_TIMEOUT_MS);
      if (code !== 0) throw new Error(`Python bridge exit ${code}`);
    } catch (err) {
      this.proc.kill('SIGTERM');
      try {
        await within(this.proc.exited, CLOSE_TIMEOUT_MS);
      } catch {
        this.proc.kill('SIGKILL');
        await within(this.proc.exited, CLOSE_TIMEOUT_MS);
      }
      throw err;
    } finally {
      await this.reader.cancel();
      this.reader.releaseLock();
    }
  }
}

type Variant = 'staff-setup' | 'sync-general' | 'move-and-forum' | 'clear-overwrite' | 'helper-and-restrict';

type LayoutAction =
  | { op: 'applyPlan'; variant: Variant }
  | { op: 'partialApply'; variant: Variant; failIndex: number }
  | { op: 'drift'; kind: 'topic' | 'slowmode' | 'overwrite' | 'roleColor' };

interface LayoutSnapshot {
  noDeletions: boolean;
  roleCount: number;
  categoryCount: number;
  channelCount: number;
  errors: string[];
  remainingActions: number;
  everyoneLast: boolean;
  recovered: boolean;
  planApplied: boolean;
  untouchedPreserved: boolean;
}

function decodeLayoutWire(raw: unknown): { snapshot: LayoutSnapshot } {
  const root = asRecord(raw, 'layout wire');
  const s = asRecord(root.snapshot, 'layout snapshot');
  return {
    snapshot: {
      noDeletions: asBool(s.noDeletions, 'noDeletions'),
      roleCount: asNum(s.roleCount, 'roleCount'),
      categoryCount: asNum(s.categoryCount, 'categoryCount'),
      channelCount: asNum(s.channelCount, 'channelCount'),
      errors: asStringArray(s.errors, 'errors'),
      remainingActions: asNum(s.remainingActions, 'remainingActions'),
      everyoneLast: asBool(s.everyoneLast, 'everyoneLast'),
      recovered: asBool(s.recovered, 'recovered'),
      planApplied: asBool(s.planApplied, 'planApplied'),
      untouchedPreserved: asBool(s.untouchedPreserved, 'untouchedPreserved'),
    },
  };
}

const layoutHost = host<
  JsonlBridge<LayoutAction | { op: 'status' }, { snapshot: LayoutSnapshot }>,
  LayoutAction,
  LayoutSnapshot,
  LayoutSnapshot
>({
  async open(ctx) {
    const bridge = new JsonlBridge<LayoutAction | { op: 'status' }, { snapshot: LayoutSnapshot }>(
      'layout',
      ctx.bug === 'drift-after-apply',
      decodeLayoutWire,
    );
    try {
      await bridge.send([{ op: 'status' }]);
      return bridge;
    } catch (err) {
      await bridge.close().catch(() => {});
      throw err;
    }
  },
  async act(bridge, action) {
    return (await bridge.send([action])).snapshot;
  },
  observe(bridge) {
    if (!bridge.last) throw new Error('Layout bridge not initialized');
    return bridge.last.snapshot;
  },
  close: (bridge) => bridge.close(),
});

const VARIANTS: readonly Variant[] = [
  'staff-setup',
  'sync-general',
  'move-and-forum',
  'clear-overwrite',
  'helper-and-restrict',
];

export const layoutSuite = test<LayoutAction, undefined, { guild: typeof layoutHost }>({
  id: 'skyportbot-plan-apply-convergence',
  bug: 'drift-after-apply',
  maxSteps: 14,
  hosts: { guild: layoutHost },
  choices(): Choice<LayoutAction>[] {
    const out: Choice<LayoutAction>[] = [];
    for (const variant of VARIANTS) {
      out.push(choice<LayoutAction>({ op: 'applyPlan', variant }));
      out.push(choice<LayoutAction>({ op: 'partialApply', variant, failIndex: 0 }));
      out.push(choice<LayoutAction>({ op: 'partialApply', variant, failIndex: 2 }));
    }
    for (const kind of ['topic', 'slowmode', 'overwrite', 'roleColor'] as const) {
      out.push(choice<LayoutAction>({ op: 'drift', kind }));
    }
    return out;
  },
  act(w, action) {
    w.hosts.guild.send(action);
  },
  check(w) {
    const snap = w.snapshots.guild;
    expect(snap.errors, 'plan-diff-has-no-errors').toEqual([]);
    assert(snap.noDeletions, 'plan-never-deletes-roles-categories-or-channels');
    assert(snap.everyoneLast, 'everyone-role-edit-runs-last');
    assert(snap.recovered, 'partial-apply-failure-recovers-cleanly');
    assert(snap.planApplied, 'guild-state-matches-requested-plan-independently');
    assert(snap.untouchedPreserved, 'unmentioned-guild-entities-preserved');
    expect(snap.remainingActions, 're-diff-after-apply-converges-to-zero').toEqual(0);
  },
});

type FeedbackAction =
  | {
      op: 'addItem';
      itemId: string;
      messageId: number;
      minute: number;
      writer: 'a' | 'b';
      note: string;
      kind: string | null;
      oversized?: boolean;
    }
  | { op: 'setGithub'; itemId: string; issue: number; writer: 'a' | 'b' }
  | { op: 'addDraft'; userId: number; messageId: number; minute: number }
  | { op: 'popDraft'; userId: number }
  | { op: 'reload' };

type FeedbackReply =
  | { kind: 'addItem'; ok: boolean; duplicateRejected: boolean; existed: boolean }
  | { kind: 'setGithub'; ok: boolean }
  | { kind: 'addDraft'; ok: boolean }
  | { kind: 'popDraft'; ok: boolean; popCount: number; expectedPopCount: number }
  | { kind: 'reload'; ok: boolean }
  | { kind: 'status'; ok: boolean };

interface FeedbackSnapshot {
  idsMatch: boolean;
  githubMatch: boolean;
  pendingMatch: boolean;
  findMatch: boolean;
  bodySafe: boolean;
  draftSorted: boolean;
  draftMatch: boolean;
  itemCount: number;
}

interface FeedbackWire {
  replies: FeedbackReply[];
  snapshot: FeedbackSnapshot;
}

function decodeFeedbackReply(raw: unknown): FeedbackReply {
  const r = asRecord(raw, 'feedback reply');
  const kind = r.kind;
  if (kind === 'addItem') {
    return {
      kind,
      ok: asBool(r.ok, 'addItem.ok'),
      duplicateRejected: asBool(r.duplicateRejected, 'addItem.duplicateRejected'),
      existed: asBool(r.existed, 'addItem.existed'),
    };
  }
  if (kind === 'popDraft') {
    return {
      kind,
      ok: asBool(r.ok, 'popDraft.ok'),
      popCount: asNum(r.popCount, 'popDraft.popCount'),
      expectedPopCount: asNum(r.expectedPopCount, 'popDraft.expectedPopCount'),
    };
  }
  if (kind === 'setGithub' || kind === 'addDraft' || kind === 'reload' || kind === 'status') {
    return { kind, ok: asBool(r.ok, `${kind}.ok`) };
  }
  throw new Error(`Unknown feedback reply kind: ${String(kind)}`);
}

function decodeFeedbackWire(raw: unknown): FeedbackWire {
  const root = asRecord(raw, 'feedback wire');
  if (!Array.isArray(root.replies)) throw new Error('Expected feedback replies array');
  const s = asRecord(root.snapshot, 'feedback snapshot');
  return {
    replies: root.replies.map(decodeFeedbackReply),
    snapshot: {
      idsMatch: asBool(s.idsMatch, 'idsMatch'),
      githubMatch: asBool(s.githubMatch, 'githubMatch'),
      pendingMatch: asBool(s.pendingMatch, 'pendingMatch'),
      findMatch: asBool(s.findMatch, 'findMatch'),
      bodySafe: asBool(s.bodySafe, 'bodySafe'),
      draftSorted: asBool(s.draftSorted, 'draftSorted'),
      draftMatch: asBool(s.draftMatch, 'draftMatch'),
      itemCount: asNum(s.itemCount, 'itemCount'),
    },
  };
}

const feedbackHost = host<
  JsonlBridge<FeedbackAction | { op: 'status' }, FeedbackWire>,
  FeedbackAction,
  FeedbackReply,
  FeedbackSnapshot
>({
  async open(ctx) {
    const bridge = new JsonlBridge<FeedbackAction | { op: 'status' }, FeedbackWire>(
      'feedback',
      ctx.bug === 'lost-feedback-write',
      decodeFeedbackWire,
      ctx.dataDir,
    );
    try {
      await bridge.send([{ op: 'status' }]);
      return bridge;
    } catch (err) {
      await bridge.close().catch(() => {});
      throw err;
    }
  },
  async act(bridge, action) {
    const out = await bridge.send([action]);
    const first = out.replies[0];
    if (!first) throw new Error('Feedback bridge returned empty replies');
    return first;
  },
  async round(bridge, actions) {
    const out = await bridge.send(actions);
    return out.replies;
  },
  observe(bridge) {
    if (!bridge.last) throw new Error('Feedback bridge not initialized');
    return bridge.last.snapshot;
  },
  close: (bridge) => bridge.close(),
});

export const feedbackSuite = test<FeedbackAction, undefined, { store: typeof feedbackHost }>({
  id: 'skyportbot-feedback-store',
  bug: 'lost-feedback-write',
  maxSteps: 16,
  concurrency: 2,
  hosts: { store: feedbackHost },
  choices(): Choice<FeedbackAction>[] {
    return [
      choice<FeedbackAction>({ op: 'addItem', itemId: 'fb-1', messageId: 101, minute: 5, writer: 'a', note: 'first', kind: 'bug' }),
      choice<FeedbackAction>({ op: 'addItem', itemId: 'fb-2', messageId: 102, minute: 2, writer: 'b', note: '', kind: 'suggestion' }),
      choice<FeedbackAction>({ op: 'addItem', itemId: 'fb-3', messageId: 103, minute: 9, writer: 'a', note: 'ping @everyone', kind: null, oversized: true }),
      choice<FeedbackAction>({ op: 'addItem', itemId: 'fb-4', messageId: 104, minute: 1, writer: 'b', note: 'issue #123', kind: 'bug' }),
      choice<FeedbackAction>({ op: 'setGithub', itemId: 'fb-1', issue: 11, writer: 'b' }),
      choice<FeedbackAction>({ op: 'setGithub', itemId: 'fb-2', issue: 12, writer: 'a' }),
      choice<FeedbackAction>({ op: 'setGithub', itemId: 'fb-3', issue: 13, writer: 'b' }),
      choice<FeedbackAction>({ op: 'setGithub', itemId: 'fb-missing', issue: 99, writer: 'a' }),
      choice<FeedbackAction>({ op: 'addDraft', userId: 1, messageId: 201, minute: 10 }),
      choice<FeedbackAction>({ op: 'addDraft', userId: 1, messageId: 202, minute: 3 }),
      choice<FeedbackAction>({ op: 'addDraft', userId: 2, messageId: 203, minute: 7 }),
      choice<FeedbackAction>({ op: 'popDraft', userId: 1 }),
      choice<FeedbackAction>({ op: 'popDraft', userId: 2 }),
      choice<FeedbackAction>({ op: 'reload' }),
    ];
  },
  act(w, action) {
    w.hosts.store.send(action);
  },
  reply(_w, _sent, rawReply) {
    const reply = decodeFeedbackReply(rawReply);
    if (reply.kind === 'addItem') {
      expect(reply.duplicateRejected, 'duplicate-rejection-matches-model').toEqual(reply.existed);
      expect(reply.ok, 'add-item-ok-matches-model').toEqual(!reply.existed);
    } else if (reply.kind === 'popDraft') {
      expect(reply.popCount, 'popped-draft-count-matches-model').toEqual(reply.expectedPopCount);
    }
  },
  check(w) {
    const snap = w.snapshots.store;
    assert(snap.idsMatch, 'disk-item-ids-match-model');
    assert(snap.githubMatch, 'github-issue-links-match-model');
    assert(snap.pendingMatch, 'pending-github-matches-model');
    assert(snap.findMatch, 'find-message-index-matches-model');
    assert(snap.bodySafe, 'issue-body-neutralises-mentions-and-respects-limit');
    assert(snap.draftSorted, 'draft-messages-stay-chronologically-sorted');
    assert(snap.draftMatch, 'draft-store-disk-matches-model');
  },
});
