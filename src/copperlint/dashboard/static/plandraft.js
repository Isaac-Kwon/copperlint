// The Plan tab's draft: edits held in the window until Save. Each step is dry-run by the daemon with the steps
// before it, so the draft always shows what Save would write. No DOM here.
import { planTouched, planTreeDiff } from "./pure.js";

export const DRAFT_MAX_OPS = 200;
export const DRAFT_ASK_SAVE = 180;

const opsOf = (steps) => steps.flatMap((s) => s.ops);

/** The message of each step's first failing op, or null when the error is not about single ops. */
function stepErrors(steps, error) {
  const results = error?.details?.results;
  if (!results?.some((r) => !r.ok)) return null;
  let at = 0;
  return steps.map((step) => {
    const bad = results.slice(at, at + step.ops.length).find((r) => !r.ok);
    at += step.ops.length;
    return bad ? bad.error?.message ?? error.message : null;
  });
}

/** Per step errors of a failed dry run; a plan that is gone concerns every step. */
function failures(steps, error) {
  const errors = error?.code === "no_plan" ? steps.map(() => error.message) : stepErrors(steps, error);
  if (!errors?.some(Boolean)) throw error;
  return errors;
}

const opError = (e) => e?.details?.results?.find((r) => !r.ok)?.error?.message ?? e?.message ?? String(e);

/**
 * `send(body)` posts to the plan route, `readTree()` reads the stored tree {head, rows}, `store` {load(), save(d)}
 * keeps the draft, `resolve(items)` asks the person about the steps a plan change concerns and gives
 * {drop: Set of step indexes} (null: keep all), `onChange()` follows every change. Calls run one at a time, in order.
 */
export function createPlanDraft({ send, readTree, store = { load: () => null, save() {} }, resolve = async () => null, onChange = () => {} }) {
  let base = null;
  let d = null; // {base_doc_hash, base_plan_hash, base, steps, undone, tree, after_plan_hash}
  let loaded = false;
  let chain = Promise.resolve();
  const queue = (fn) => {
    const p = chain.then(fn);
    chain = p.catch(() => {});
    return p;
  };
  const changed = () => {
    store.save(d);
    onChange();
  };
  const body = (hash, ops, extra = {}) => ({ ops, expected_doc_hash: hash, auto_seed: true, check: true, view: "tree", ...extra });
  const dry = (hash, ops) => send(body(hash, ops, { dry_run: true }));
  const startOn = (tree) => ({
    base_doc_hash: tree.head.doc_hash, base_plan_hash: tree.head.plan_hash, base: tree, steps: [], undone: [], tree,
    after_plan_hash: tree.head.plan_hash,
  });

  /** Dry-run every step; those that no longer apply are held back (Save waits for them). */
  async function replay() {
    for (const s of d.steps) {
      delete s.held;
      delete s.error;
    }
    for (;;) {
      const steps = d.steps.filter((s) => !s.held);
      if (!steps.length) {
        d.tree = d.base;
        d.after_plan_hash = d.base_plan_hash;
        return;
      }
      try {
        const out = await dry(d.base_doc_hash, opsOf(steps));
        d.tree = out.tree;
        d.after_plan_hash = out.plan_hash_after;
        return;
      } catch (e) {
        const errors = failures(steps, e);
        steps.forEach((s, i) => {
          if (errors[i]) Object.assign(s, { held: true, error: errors[i] });
        });
      }
    }
  }

  /** The stored plan is `fresh` now: try the draft on it and ask about what that concerns. */
  async function rebase(fresh) {
    base = fresh;
    if (!d.steps.length) {
      d = { ...startOn(fresh), undone: d.undone };
      return;
    }
    const differs = planTreeDiff(d.base.rows, fresh.rows);
    let errors = [];
    try {
      await dry(fresh.head.doc_hash, opsOf(d.steps));
    } catch (e) {
      errors = failures(d.steps, e);
    }
    const items = d.steps
      .map((s, index) => ({ index, label: s.label, ops: s.ops, error: errors[index] ?? null, changed: s.touched.some((id) => differs.has(id)) }))
      .filter((x) => x.error || x.changed);
    const drop = (items.length ? await resolve(items) : null)?.drop ?? new Set();
    Object.assign(d, {
      base: fresh, base_doc_hash: fresh.head.doc_hash, base_plan_hash: fresh.head.plan_hash, tree: fresh,
      after_plan_hash: fresh.head.plan_hash, steps: d.steps.filter((_, i) => !drop.has(i)),
    });
    await replay();
  }

  async function refreshNow() {
    const fresh = await readTree();
    if (!loaded) {
      d = store.load();
      loaded = true;
    }
    if (!d) base = fresh;
    else if (fresh.head.doc_hash !== d.base_doc_hash) await rebase(fresh);
    else {
      base = d.base = fresh;
      await replay(); // holds and locks may have changed what the rows show
    }
    changed();
  }

  /** Move a step between the two lists and dry-run what is left; a failed request changes nothing. */
  async function shift(from, to) {
    if (!d?.[from].length) return { skipped: true };
    const before = { ...d, steps: [...d.steps], undone: [...d.undone] };
    d[to].push(d[from].pop());
    try {
      await replay();
    } catch (e) {
      d = before;
      return { error: opError(e), code: e?.code };
    }
    changed();
    return {};
  }

  async function add(build) {
    for (let attempt = 0; ; attempt++) {
      const view = d?.tree ?? base;
      if (!view?.head.plan_hash) return { skipped: true };
      const made = build(view.rows);
      if (!made?.ops.length) return { skipped: true };
      const next = d ?? startOn(base);
      if (opsOf(next.steps).length + made.ops.length > DRAFT_MAX_OPS) return { error: "full", code: "draft_full" };
      let out;
      try {
        out = await dry(next.base_doc_hash, [...opsOf(next.steps.filter((s) => !s.held)), ...made.ops]);
      } catch (e) {
        if (e?.code !== "stale_plan" || attempt > 0) return { error: opError(e), code: e?.code };
        await refreshNow();
        continue;
      }
      d = next;
      d.steps.push({ label: made.label, ops: made.ops, touched: planTouched(made.ops, view.rows, out.tree.rows) });
      d.undone = [];
      d.tree = out.tree;
      d.after_plan_hash = out.plan_hash_after;
      changed();
      return {};
    }
  }

  async function write() {
    if (!d?.steps.length) return { skipped: true };
    if (d.steps.some((s) => s.held)) return { error: "held", code: "draft_held" };
    const ops = opsOf(d.steps);
    let out;
    try {
      out = await send(body(d.base_doc_hash, ops));
    } catch (e) {
      if (e?.code !== "stale_plan") return { error: opError(e), code: e?.code };
      await refreshNow();
      return { stale: true };
    }
    base = out.tree;
    d = null;
    changed();
    return { n: ops.length };
  }

  return {
    view: () => d?.tree ?? base,
    steps: () => d?.steps ?? [],
    opCount: () => opsOf(d?.steps ?? []).length,
    dirty: () => !!d?.steps.length,
    /** Edits exist, also those kept from before a reload and not read yet. */
    stored: () => !!(loaded ? d : store.load())?.steps.length,
    held: () => (d?.steps ?? []).filter((s) => s.held),
    canUndo: () => !!d?.steps.length,
    canRedo: () => !!d?.undone.length,
    /** Who reviewed the plan when saving the draft drops that review, else null. */
    reviewLost() {
      const review = d?.base.head.review;
      return review?.state === "reviewed" && d.after_plan_hash !== d.base_plan_hash ? review.by ?? "?" : null;
    },
    refresh: () => queue(refreshNow),
    /** `build(rows)` gives {label, ops} on the tree as it is when the gesture's turn comes. */
    gesture: (build) => queue(() => add(build)),
    undo: () => queue(() => shift("steps", "undone")),
    redo: () => queue(() => shift("undone", "steps")),
    /** Take out steps by index (held ones a person gives up). */
    drop: (indexes) => queue(async () => {
      if (!d) return {};
      const before = { ...d, steps: [...d.steps] };
      d.steps = d.steps.filter((_, i) => !indexes.has(i));
      try {
        await replay();
      } catch (e) {
        d = before;
        return { error: opError(e), code: e?.code };
      }
      changed();
      return {};
    }),
    save: () => queue(write),
    discard: () => queue(async () => {
      d = null;
      changed();
    }),
    /** A plan just written by a start: it is the stored one and there is no draft. */
    setBase: (tree) => queue(async () => {
      base = tree;
      d = null;
      loaded = true;
      changed();
    }),
  };
}
