import { test } from 'node:test';
import assert from 'node:assert/strict';
import { officeLayout } from '../../src/components/floor/officeLayout';
import type { AgentPresence } from '../../src/types';

function agents(n: number, status: AgentPresence['status'] = 'running'): AgentPresence[] {
  return Array.from({ length: n }, (_, i) => ({
    id: `a${i}`,
    name: `A${i}`,
    code: `A${i}`,
    color: '#fff',
    workspace: 'second-brain',
    status,
    currentTask: null,
    tasks: [],
    leases: [],
    unreadCount: 0,
    lastEventAt: '',
    sessions: [],
    messages: [],
  } as AgentPresence));
}

test('deterministic: identical input yields identical layout', () => {
  const a = agents(5);
  assert.deepEqual(officeLayout(a, 48), officeLayout(a, 48));
});

test('pagination: limit 48 of 50 -> 48 slots, overflow 2', () => {
  const l = officeLayout(agents(50), 48);
  assert.equal(l.slots.length, 48);
  assert.equal(l.overflow, 2);
});

test('idle agents assigned to lounge, running to desk', () => {
  const l = officeLayout([...agents(1, 'running'), ...agents(1, 'idle')], 48);
  const regions = l.slots.map((s) => s.region).sort();
  assert.deepEqual(regions, ['desk', 'lounge']);
});

test('agentKey is workspace:id and index is ordinal within region', () => {
  const l = officeLayout(agents(3, 'running'), 48);
  assert.ok(l.slots.every((s) => s.agentKey.startsWith('second-brain:')));
  assert.deepEqual(
    l.slots.map((s) => s.index),
    [0, 1, 2]
  );
});
