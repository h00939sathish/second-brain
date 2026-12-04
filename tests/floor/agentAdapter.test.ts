import test from 'node:test';
import assert from 'node:assert/strict';
import {
  getOrCreateNumericId,
  getAgentKey,
  syncAgentsToOffice,
} from '../../src/components/floor/engine/agentAdapter.ts';
import { OfficeState } from '../../src/components/floor/office/engine/officeState.ts';
import type { AgentPresence } from '../../src/types.ts';

const agentDefaults: Omit<AgentPresence, 'workspace' | 'id' | 'name' | 'status'> = {
  code: '',
  color: '#C9A86A',
  currentTask: null,
  tasks: [],
  leases: [],
  unreadCount: 0,
  lastEventAt: '',
  sessions: [],
  messages: [],
};

test('agentAdapter: stable ID mapping', () => {
  const id1 = getOrCreateNumericId('workspace1:agy');
  const id2 = getOrCreateNumericId('workspace1:codex');
  const id1Again = getOrCreateNumericId('workspace1:agy');

  assert.equal(id1, id1Again);
  assert.notEqual(id1, id2);
  assert.equal(getAgentKey(id1), 'workspace1:agy');
  assert.equal(getAgentKey(id2), 'workspace1:codex');
  assert.equal(getAgentKey(999999), null);
});

test('agentAdapter: syncAgentsToOffice updates office characters and statuses', () => {
  const office = new OfficeState();

  const agents: AgentPresence[] = [
    {
      ...agentDefaults,
      workspace: 'second-brain',
      id: 'agy',
      name: 'Antigravity',
      status: 'running',
      currentTask: { id: 't-1', title: 'Code review', status: 'running', updatedAt: '2026-11-05T00:00:00Z' },
    },
    {
      ...agentDefaults,
      workspace: 'second-brain',
      id: 'codex',
      name: 'Codex',
      status: 'review',
      currentTask: { id: 't-2', title: 'Spec review', status: 'review', updatedAt: '2026-11-05T00:00:00Z' },
    },
    {
      ...agentDefaults,
      workspace: 'second-brain',
      id: 'claude',
      name: 'Claude',
      status: 'blocked',
    },
    {
      ...agentDefaults,
      workspace: 'second-brain',
      id: 'idle-agent',
      name: 'Lounge Sleeper',
      status: 'idle',
    },
  ];

  syncAgentsToOffice(office, agents);

  const agyId = getOrCreateNumericId('second-brain:agy');
  const codexId = getOrCreateNumericId('second-brain:codex');
  const claudeId = getOrCreateNumericId('second-brain:claude');
  const idleId = getOrCreateNumericId('second-brain:idle-agent');

  const agyCh = office.characters.get(agyId);
  const codexCh = office.characters.get(codexId);
  const claudeCh = office.characters.get(claudeId);
  const idleCh = office.characters.get(idleId);

  assert.ok(agyCh, 'agy should exist in office');
  assert.equal(agyCh.isActive, true);
  assert.equal(agyCh.currentTool, 'write');

  assert.ok(codexCh, 'codex should exist in office');
  assert.equal(codexCh.isActive, true);
  assert.equal(codexCh.currentTool, 'read');

  assert.ok(claudeCh, 'claude should exist in office');
  assert.equal(claudeCh.bubbleType, 'permission');

  assert.ok(idleCh, 'idle agent should exist in office');

  // Test removing an agent
  syncAgentsToOffice(office, [agents[0]]);
  assert.ok(office.characters.has(agyId));
  const removedCodex = office.characters.get(codexId);
  assert.ok(removedCodex);
  assert.equal(removedCodex.matrixEffect, 'despawn');
  assert.equal(removedCodex.seatId, null);

  // Advance time to complete the matrix despawn effect
  office.update(0.35);
  assert.ok(!office.characters.has(codexId));
});
