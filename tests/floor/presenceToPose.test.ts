import { test } from 'node:test';
import assert from 'node:assert/strict';
import { presenceToPose } from '../../src/components/floor/presenceToPose';
import type { AgentPresence } from '../../src/types';

function agent(status: AgentPresence['status'], over: Partial<AgentPresence> = {}): AgentPresence {
  return {
    id: 'a1',
    name: 'Agy',
    code: 'AG',
    color: '#fff',
    workspace: 'second-brain',
    status,
    currentTask: null,
    tasks: [],
    leases: [],
    unreadCount: 0,
    lastEventAt: '2026-11-14T13:00:00Z',
    sessions: [],
    messages: [],
    ...over,
  } as AgentPresence;
}

test('running -> typing at desk, animated', () => {
  const d = presenceToPose(agent('running'));
  assert.equal(d.pose, 'typing');
  assert.equal(d.region, 'desk');
  assert.equal(d.animationClass, 'pixel-anim-typing');
  assert.equal(d.static, false);
  assert.equal(d.badge, 'RUNNING');
});

test('review -> reading; blocked -> waiting; idle -> lounge', () => {
  assert.equal(presenceToPose(agent('review')).pose, 'reading');
  assert.equal(presenceToPose(agent('blocked')).pose, 'waiting');
  const idle = presenceToPose(agent('idle'));
  assert.equal(idle.pose, 'idle');
  assert.equal(idle.region, 'lounge');
});

test('stale -> static, labelled, not animated', () => {
  const d = presenceToPose(agent('stale'));
  assert.equal(d.pose, 'stale');
  assert.equal(d.static, true);
  assert.equal(d.animationClass, 'pixel-static');
  assert.equal(d.badge, 'STALE');
});

test('ariaLabel carries name, code, status and current task', () => {
  const d = presenceToPose(
    agent('running', {
      currentTask: { id: 't1', title: 'Fix bug', status: 'running', updatedAt: '' },
    })
  );
  assert.match(d.ariaLabel, /Agy/);
  assert.match(d.ariaLabel, /AG/);
  assert.match(d.ariaLabel, /running/);
  assert.match(d.ariaLabel, /Fix bug/);
});
