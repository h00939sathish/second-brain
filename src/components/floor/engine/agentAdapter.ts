import type { AgentPresence } from '../../../types';
import type { OfficeState } from '../office/engine/officeState.js';

let nextNumericId = 1;
const keyToId = new Map<string, number>();
const idToKey = new Map<number, string>();

/** Stable integer ID for an agent presence key */
export function getOrCreateNumericId(agentKey: string): number {
  let id = keyToId.get(agentKey);
  if (id === undefined) {
    id = nextNumericId++;
    keyToId.set(agentKey, id);
    idToKey.set(id, agentKey);
  }
  return id;
}

/** Get the agentKey for a clicked numeric character ID */
export function getAgentKey(numericId: number): string | null {
  return idToKey.get(numericId) ?? null;
}

/**
 * Synchronize Second Brain AgentPresence[] into OfficeState.
 * Updates character statuses, typing/reading animations, and speech bubbles.
 */
export function syncAgentsToOffice(
  office: OfficeState,
  agents: AgentPresence[],
  displayLimit = 48,
): void {
  const visible = agents.slice(0, displayLimit);
  const currentKeys = new Set<string>();

  visible.forEach((agent, idx) => {
    const key = `${agent.workspace}:${agent.id}`;
    currentKeys.add(key);
    const numId = getOrCreateNumericId(key);

    // 1. Add character if not present
    if (!office.characters.has(numId)) {
      const palette = idx % 6; // cycle through default cast profiles
      office.addAgent(numId, palette, 0, undefined, false, agent.workspace);
    }

    const ch = office.characters.get(numId);
    if (!ch) return;

    // 2. Synchronize status
    switch (agent.status) {
      case 'running':
        office.setAgentActive(numId, true);
        office.setAgentTool(numId, 'write');
        office.clearPermissionBubble(numId);
        office.setHeadless(numId, false);
        break;

      case 'review':
        office.setAgentActive(numId, true);
        office.setAgentTool(numId, 'read');
        office.clearPermissionBubble(numId);
        office.setHeadless(numId, false);
        break;

      case 'blocked':
        office.setAgentActive(numId, false);
        office.showPermissionBubble(numId);
        office.setHeadless(numId, false);
        break;

      case 'idle':
        office.clearPermissionBubble(numId);
        office.setHeadless(numId, false);
        if (ch.isActive) {
          office.restAgent(numId);
        }
        break;

      case 'stale':
        office.clearPermissionBubble(numId);
        office.setHeadless(numId, true);
        if (ch.isActive) {
          office.restAgent(numId);
        }
        break;

      default:
        office.clearPermissionBubble(numId);
        office.setHeadless(numId, false);
        break;
    }
  });

  // 3. Remove characters that are no longer in the visible agent list
  for (const [id] of office.characters) {
    const key = idToKey.get(id);
    if (key && !currentKeys.has(key)) {
      office.removeAgent(id);
    }
  }
}
